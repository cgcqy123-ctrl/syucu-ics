"""ICS（RFC5545）日历生成器。

把课表数据转换为可导入手机/电脑日历的 ``.ics`` 文件，要点：

- 全程 CRLF（``\\r\\n``）行尾；每个物理行 ≤ 75 octets，UTF-8 安全折叠，
  续行以单个空格开头；
- TEXT 值按 RFC5545 转义：反斜杠、分号、逗号、换行（换行 → ``\\n``）；
- VCALENDAR 固定包含 ``Asia/Shanghai``（+0800，无夏令时）的 VTIMEZONE；
- 每个 ``CourseSlot`` 生成一个 VEVENT，UID 由课程关键字段 SHA1 派生，
  同一周重复生成时稳定、跨周/跨课程唯一；
- ``reminder_minutes > 0`` 时给每个 VEVENT 追加 VALARM（ACTION:DISPLAY）。

模块只依赖标准库，不联网，可喂构造的 ``WeekTimetable`` 单独测试。
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path

from .timetable import CourseSlot, WeekTimetable

try:  # zoneinfo 需要系统 tzdata；Windows 缺 tzdata 时用固定 +08:00 兜底
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    _SHANGHAI: tzinfo = ZoneInfo("Asia/Shanghai")
except ZoneInfoNotFoundError:  # pragma: no cover - 仅在无 tzdata 的 Windows 触发
    _SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")

__all__ = [
    "IcsError",
    "IcsEvent",
    "events_from_timetable",
    "build_calendar",
    "write_ics",
    "TIMEZONE_NAME",
    "PRODID",
    "DEFAULT_REMINDER_MINUTES",
    "MAX_REMINDER_MINUTES",
]

TIMEZONE_NAME: str = "Asia/Shanghai"
"""所有 DTSTART/DTEND 使用的时区名（固定 +0800，无夏令时）。"""

PRODID: str = "-//syucu-jwxt-ics//CN"
"""VCALENDAR 的 PRODID。"""

UID_SUFFIX: str = "@jwxt-ics.syucu"
"""UID 固定后缀（便于识别本工具生成的事件）。"""

DEFAULT_CALENDAR_NAME: str = "课表"
"""日历名为空时的兜底名称。"""

VALARM_DESCRIPTION: str = "课程提醒"
"""VALARM 的 DISPLAY 描述。"""

DEFAULT_REMINDER_MINUTES: int = 15
"""应用默认的课前提醒分钟数（网页与命令行导出均使用）。"""

MAX_REMINDER_MINUTES: int = 10080
"""提醒分钟数上限（7 天），超过视为非法。"""

_MAX_LINE_OCTETS: int = 75
"""RFC5545 单行上限（不含 CRLF；续行含行首空格）。"""

_CRLF: str = "\r\n"


class IcsError(Exception):
    """ICS 生成/写入失败（数据非法或文件不可写）。"""


@dataclass(frozen=True)
class IcsEvent:
    """一条待写入 ICS 的日历事件。

    ``dtstart`` / ``dtend`` 必须是带时区信息的 ``datetime``（通常是
    ``Asia/Shanghai`` 本地时间）；``reminder_minutes`` 大于 0 时该事件会带
    VALARM，0 表示不提醒（``build_calendar`` 可就地覆盖）。
    """

    summary: str
    location: str
    description: str
    uid: str
    dtstart: datetime
    dtend: datetime
    reminder_minutes: int = 0
    alarm_description: str = ""


def events_from_timetable(tt: WeekTimetable, *, reminder_minutes: int = 0) -> list[IcsEvent]:
    """把一周课表转换为一组 ICS 事件（按 ``tt.courses`` 顺序）。

    日期按 ``tt.monday + (day - 1)`` 计算，起止时间取 ``CourseSlot.start/end``
    合并后的完整跨度。``reminder_minutes`` 会写入每个事件（>0 时生成 VALARM）。
    """
    _validate_reminder(reminder_minutes)
    events: list[IcsEvent] = []
    for slot in tt.courses:
        if not 1 <= slot.day <= 7:
            raise IcsError(f"课程「{slot.name}」的星期取值非法：{slot.day}（应为 1-7）")
        if slot.end < slot.start:
            raise IcsError(
                f"课程「{slot.name}」结束时间早于开始时间：{slot.start}-{slot.end}"
            )
        day_date: date = tt.monday + timedelta(days=slot.day - 1)
        start = datetime.combine(day_date, slot.start, tzinfo=_SHANGHAI)
        end = datetime.combine(day_date, slot.end, tzinfo=_SHANGHAI)
        events.append(
            IcsEvent(
                summary=slot.name,
                location=slot.location,
                description=_build_description(tt, slot),
                uid=_make_uid(tt.week_no, slot, day_date),
                dtstart=start,
                dtend=end,
                reminder_minutes=reminder_minutes,
            )
        )
    return events


def build_calendar(
    events: list[IcsEvent],
    calendar_name: str,
    *,
    reminder_minutes: int | None = None,
) -> str:
    """生成完整的 VCALENDAR 文本（CRLF 行尾、已折叠、已转义）。

    ``calendar_name`` 写入 ``X-WR-CALNAME``（空则用「课表」）。
    ``reminder_minutes`` 为 ``None`` 时使用每个事件自带的提醒分钟数；
    传入整数时统一覆盖（0 表示所有事件都不加 VALARM）。
    """
    name = (calendar_name or "").strip() or DEFAULT_CALENDAR_NAME
    if reminder_minutes is not None:
        _validate_reminder(reminder_minutes)
    dtstamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")

    lines: list[str] = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{PRODID}",
        "CALSCALE:GREGORIAN",
        f"X-WR-TIMEZONE:{TIMEZONE_NAME}",
        f"X-WR-CALNAME:{_escape_text(name)}",
    ]
    lines.extend(_timezone_lines())
    seen: set[str] = set()
    for event in events:
        uid = (event.uid or "").strip()
        if not uid:
            raise IcsError("事件 UID 不能为空")
        if uid in seen:
            raise IcsError(f"事件 UID 重复：{uid}")
        seen.add(uid)
        reminder = reminder_minutes if reminder_minutes is not None else event.reminder_minutes
        lines.extend(_event_lines(event, dtstamp=dtstamp, reminder_minutes=reminder))
    lines.append("END:VCALENDAR")
    return "".join(_fold_line(line) + _CRLF for line in lines)


def write_ics(
    path: str | Path,
    events: list[IcsEvent],
    calendar_name: str,
    *,
    reminder_minutes: int | None = None,
) -> Path:
    """生成 ICS 并写入 ``path``（UTF-8、CRLF、父目录自动创建），返回该路径。

    用二进制写入避免 Windows 文本模式把行尾改成 ``\\r\\r\\n``。
    """
    target = Path(path)
    content = build_calendar(events, calendar_name, reminder_minutes=reminder_minutes)
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content.encode("utf-8"))
    except OSError as exc:
        raise IcsError(f"写入 ICS 文件失败：{target}（{exc}）") from exc
    return target


def _build_description(tt: WeekTimetable, slot: CourseSlot) -> str:
    """拼装 DESCRIPTION 多行文本（未转义，换行由 build_calendar 统一转义）。"""
    lines: list[str] = [f"第{tt.week_no}周 {tt.day_label(slot.day)} {_format_periods(slot.periods)}"]
    meta: list[str] = []
    if slot.credit:
        meta.append(f"学分：{slot.credit}")
    if slot.attr:
        meta.append(f"属性：{slot.attr}")
    if meta:
        lines.append(" ".join(meta))
    if slot.groups:
        lines.append(f"分组：{slot.groups}")
    return "\n".join(lines)


def _format_periods(periods: tuple[int, ...]) -> str:
    """把节次元组格式化为「第1-8节」或「第1,3,5节」。"""
    ordered = tuple(sorted(set(periods)))
    if not ordered:
        return "节次未知"
    if ordered == tuple(range(ordered[0], ordered[-1] + 1)):
        if len(ordered) == 1:
            return f"第{ordered[0]}节"
        return f"第{ordered[0]}-{ordered[-1]}节"
    return "第" + ",".join(str(period) for period in ordered) + "节"


def _make_uid(week_no: int, slot: CourseSlot, day_date: date) -> str:
    """基于课程关键字段生成稳定唯一 UID：``sha1(...)[:20] + @jwxt-ics.syucu``。"""
    periods = ",".join(str(period) for period in slot.periods)
    raw = (
        f"{week_no}|{slot.day}|{slot.name}|{slot.location}|{periods}|"
        f"{day_date.isoformat()}"
    )
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    return f"{digest}{UID_SUFFIX}"


def _escape_text(value: str) -> str:
    """按 RFC5545 转义 TEXT 值：``\\``、``;``、``,``，换行统一为字面 ``\\n``。"""
    text = (value or "").replace("\\", "\\\\")
    text = text.replace("\r\n", "\\n").replace("\r", "\\n").replace("\n", "\\n")
    text = text.replace(";", "\\;").replace(",", "\\,")
    return text


def _format_local(value: datetime, field: str) -> str:
    """把带时区的 datetime 转成 UTC+8 墙上时间 ``YYYYMMDDTHHMMSS``（配合 TZID 使用）。"""
    if not isinstance(value, datetime):
        raise IcsError(f"{field} 必须是 datetime 类型")
    if value.tzinfo is None or value.utcoffset() is None:
        raise IcsError(f"{field} 必须带时区信息（如 Asia/Shanghai）")
    return value.astimezone(_SHANGHAI).strftime("%Y%m%dT%H%M%S")


def _validate_reminder(minutes: int) -> None:
    """校验提醒分钟数为非负整数。"""
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise IcsError("提醒分钟数必须是整数")
    if minutes < 0:
        raise IcsError("提醒分钟数不能为负数")
    if minutes > MAX_REMINDER_MINUTES:
        raise IcsError(f"提醒分钟数不能超过 {MAX_REMINDER_MINUTES}（7 天）")


def _fold_line(line: str) -> str:
    """把一条逻辑行折叠为若干物理行（返回用 CRLF+空格 连接的字符串）。

    UTF-8 安全：只在字符边界处切分；首行 ≤75 octets，续行
    「单空格 + ≤74 octets」合计 ≤75 octets。
    """
    encoded = line.encode("utf-8")
    if len(encoded) <= _MAX_LINE_OCTETS:
        return line
    chunks: list[str] = []
    start = 0
    limit = _MAX_LINE_OCTETS
    while start < len(encoded):
        end = min(start + limit, len(encoded))
        # 回退到 UTF-8 字符边界，避免切断多字节字符
        while end < len(encoded) and (encoded[end] & 0xC0) == 0x80:
            end -= 1
        chunks.append(encoded[start:end].decode("utf-8"))
        start = end
        limit = _MAX_LINE_OCTETS - 1  # 续行行首空格占 1 octet
    return (_CRLF + " ").join(chunks)


def _timezone_lines() -> list[str]:
    """固定的 Asia/Shanghai VTIMEZONE 定义（+0800，无夏令时）。"""
    return [
        "BEGIN:VTIMEZONE",
        f"TZID:{TIMEZONE_NAME}",
        f"X-LIC-LOCATION:{TIMEZONE_NAME}",
        "BEGIN:STANDARD",
        "DTSTART:19700101T000000",
        "TZOFFSETFROM:+0800",
        "TZOFFSETTO:+0800",
        "TZNAME:CST",
        "END:STANDARD",
        "END:VTIMEZONE",
    ]


def _event_lines(event: IcsEvent, *, dtstamp: str, reminder_minutes: int) -> list[str]:
    """生成单个 VEVENT 的所有逻辑行（含可选 VALARM）。"""
    _validate_reminder(reminder_minutes)
    start = _format_local(event.dtstart, "DTSTART")
    end = _format_local(event.dtend, "DTEND")
    if event.dtend < event.dtstart:
        raise IcsError(f"事件「{event.summary}」结束时间早于开始时间")
    lines: list[str] = [
        "BEGIN:VEVENT",
        f"UID:{_escape_text(event.uid)}",
        f"DTSTAMP:{dtstamp}",
        f"DTSTART;TZID={TIMEZONE_NAME}:{start}",
        f"DTEND;TZID={TIMEZONE_NAME}:{end}",
        f"SUMMARY:{_escape_text(event.summary)}",
    ]
    location = (event.location or "").strip()
    if location:
        lines.append(f"LOCATION:{_escape_text(location)}")
    lines.extend(
        [
            f"DESCRIPTION:{_escape_text(event.description)}",
            "STATUS:CONFIRMED",
            "TRANSP:OPAQUE",
        ]
    )
    if reminder_minutes > 0:
        lines.extend(
            [
                "BEGIN:VALARM",
                "ACTION:DISPLAY",
                f"TRIGGER:-PT{reminder_minutes}M",
                f"DESCRIPTION:{_escape_text(event.alarm_description or VALARM_DESCRIPTION)}",
                "END:VALARM",
            ]
        )
    lines.append("END:VEVENT")
    return lines
