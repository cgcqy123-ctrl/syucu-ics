"""考试安排解析与 ICS 事件生成。

正方教务系统「考试安排查询」页面（``/jsxsd/xsks/xsksap_query``）提交到
``/jsxsd/xsks/xsksap_list``，返回 ``table#dataList`` 表格。本模块只做纯数据
处理：解析查询页的学期选项与考试列表，并把考试转换为 :class:`IcsEvent`。
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone, tzinfo

import lxml.html

from .ics import MAX_REMINDER_MINUTES, IcsError, IcsEvent, UID_SUFFIX
from .timetable import ParseError

try:  # 与 ics.py 一致：Windows 缺少 tzdata 时用固定 +08:00 兜底
    from zoneinfo import ZoneInfo

    _SHANGHAI: tzinfo = ZoneInfo("Asia/Shanghai")
except Exception:  # pragma: no cover - 仅在无 tzdata 的 Windows 触发
    _SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")

__all__ = [
    "EXAM_TYPE_NAMES",
    "ExamParseError",
    "ExamQueryOptions",
    "ExamSchedule",
    "ExamSlot",
    "events_from_exams",
    "parse_exam_list",
    "parse_exam_query",
]

#: 考试类型下拉框的值到中文名（``xqlb``）。
EXAM_TYPE_NAMES: dict[str, str] = {"1": "期初", "2": "期中", "3": "期末"}

#: 表头文本到内部字段名的映射（兼容同义表头）。
_HEADER_FIELDS: dict[str, str] = {
    "课程编号": "course_code",
    "课程代码": "course_code",
    "课程名称": "name",
    "授课教师": "teacher",
    "任课教师": "teacher",
    "考试时间": "exam_time",
    "考场": "location",
    "校区": "campus",
    "考场校区": "exam_campus",
    "考试场次": "session",
    "座位号": "seat_no",
    "准考证号": "ticket_no",
    "备注": "note",
}

_DATE_RE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
_TIME_RE = re.compile(r"(\d{1,2})\s*[:：]\s*(\d{2})(?:\s*[:：]\s*\d{2})?")


class ExamParseError(ParseError):
    """考试查询/考试安排页面无法解析。"""


@dataclass(frozen=True)
class ExamSlot:
    """一场考试（合并/解析后的一条考试记录）。"""

    name: str
    exam_date: date
    start: time
    end: time
    location: str = ""
    course_code: str = ""
    teacher: str = ""
    session: str = ""
    seat_no: str = ""
    ticket_no: str = ""
    note: str = ""
    campus: str = ""
    exam_campus: str = ""


@dataclass
class ExamQueryOptions:
    """考试查询页面上的下拉选项与隐藏字段。"""

    semesters: list[tuple[str, str]] = field(default_factory=list)
    selected_semester: str = ""
    exam_types: list[tuple[str, str]] = field(default_factory=list)
    hidden: dict[str, str] = field(default_factory=dict)


@dataclass
class ExamSchedule:
    """某个学年学期的考试安排。"""

    semester: str = ""
    semester_name: str = ""
    exam_type: str = ""
    exam_type_name: str = ""
    exams: list[ExamSlot] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def parse_exam_query(html: str) -> ExamQueryOptions:
    """解析考试查询页的学年学期选项、考试类型与隐藏字段。

    :raises ExamParseError: 页面为空或找不到 ``select#xnxqid``。
    """
    if not isinstance(html, str) or not html.strip():
        raise ExamParseError("考试查询页面为空，无法解析")
    try:
        tree = lxml.html.fromstring(html)
    except Exception as exc:
        raise ExamParseError(f"考试查询页面解析失败：{exc}") from exc

    selects = tree.xpath('//select[@id="xnxqid" or @name="xnxqid"]')
    if not selects:
        raise ExamParseError("页面中没有找到学年学期下拉框（#xnxqid）")

    options = ExamQueryOptions()
    for option in selects[0].xpath("./option"):
        value = (option.get("value") or "").strip()
        if not value:
            continue
        options.semesters.append((value, _clean_text(option.text_content())))
        if "selected" in option.attrib:
            options.selected_semester = value
    if not options.selected_semester and options.semesters:
        options.selected_semester = options.semesters[0][0]

    type_selects = tree.xpath('//select[@id="xqlb" or @name="xqlb"]')
    if type_selects:
        for option in type_selects[0].xpath("./option"):
            value = (option.get("value") or "").strip()
            if value:
                options.exam_types.append((value, _clean_text(option.text_content())))

    for name in ("sxxnxq", "dqxnxq", "ckbz"):
        nodes = tree.xpath(f'//input[@name="{name}"]')
        if nodes:
            options.hidden[name] = (nodes[0].get("value") or "").strip()
    return options


def parse_exam_list(
    html: str,
    *,
    semester: str = "",
    semester_name: str = "",
    exam_type: str = "",
    exam_type_name: str = "",
) -> ExamSchedule:
    """解析 ``table#dataList`` 考试安排表格（纯函数，不联网）。

    :raises ExamParseError: 页面为空、缺少 ``#dataList`` 或缺少必要表头。
    """
    if not isinstance(html, str) or not html.strip():
        raise ExamParseError("考试安排页面为空，无法解析")
    try:
        tree = lxml.html.fromstring(html)
    except Exception as exc:
        raise ExamParseError(f"考试安排页面解析失败：{exc}") from exc

    tables = tree.xpath('//table[@id="dataList"]')
    if not tables:
        raise ExamParseError("页面中没有找到考试安排表格（table#dataList）")
    table = tables[0]

    rows = table.xpath("./tr")
    if not rows:
        rows = table.xpath("./tbody/tr | ./thead/tr")

    field_by_column: dict[int, str] = {}
    header_index = -1
    for row_index, row in enumerate(rows):
        headers = row.xpath("./th")
        if not headers:
            continue
        header_index = row_index
        column = 0
        for cell in row.xpath("./th | ./td"):
            try:
                span = max(1, int(cell.get("colspan") or 1))
            except ValueError:
                span = 1
            label = _clean_text(cell.text_content()).replace(" ", "")
            field_name = _HEADER_FIELDS.get(label)
            if field_name:
                field_by_column[column] = field_name
            column += span
        break

    if header_index < 0:
        raise ExamParseError("考试安排表格缺少表头")
    mapped_fields = set(field_by_column.values())
    if "name" not in mapped_fields or "exam_time" not in mapped_fields:
        raise ExamParseError("考试安排表格缺少必要表头（课程名称 / 考试时间）")

    schedule = ExamSchedule(
        semester=semester,
        semester_name=semester_name,
        exam_type=exam_type,
        exam_type_name=exam_type_name,
    )
    seen: set[tuple[object, ...]] = set()
    for row in rows[header_index + 1 :]:
        if row.xpath("./th"):
            continue
        cells = row.xpath("./td")
        if not cells:
            continue
        row_text = _clean_text(row.text_content())
        if not row_text:
            continue
        if len(cells) == 1 and (
            cells[0].get("colspan") or "未查询到数据" in row_text or "没有" in row_text
        ):
            continue

        values: dict[str, str] = {}
        column = 0
        for cell in cells:
            try:
                span = max(1, int(cell.get("colspan") or 1))
            except ValueError:
                span = 1
            field_name = field_by_column.get(column)
            if field_name and field_name not in values:
                values[field_name] = _clean_text(cell.text_content())
            column += span

        name = values.get("name", "")
        if not name:
            schedule.warnings.append(f"考试安排存在缺少课程名称的行，已跳过：{row_text[:40]}")
            continue
        parsed_time = _parse_exam_time(values.get("exam_time", ""))
        if parsed_time is None:
            raw_time = values.get("exam_time", "")
            schedule.warnings.append(f"「{name}」的考试时间无法识别（{raw_time or '空'}），已跳过")
            continue
        exam_date, start, end = parsed_time
        exam = ExamSlot(
            name=name,
            exam_date=exam_date,
            start=start,
            end=end,
            location=values.get("location", ""),
            course_code=values.get("course_code", ""),
            teacher=values.get("teacher", ""),
            session=values.get("session", ""),
            seat_no=values.get("seat_no", ""),
            ticket_no=values.get("ticket_no", ""),
            note=values.get("note", ""),
            campus=values.get("campus", ""),
            exam_campus=values.get("exam_campus", ""),
        )
        key = (
            exam.course_code,
            exam.name,
            exam.teacher,
            exam.exam_date,
            exam.start,
            exam.end,
            exam.location,
            exam.session,
            exam.seat_no,
        )
        if key in seen:
            schedule.warnings.append(f"重复的考试安排已忽略：{exam.name}（{exam.exam_date}）")
            continue
        seen.add(key)
        schedule.exams.append(exam)
    return schedule


def events_from_exams(
    schedule: ExamSchedule, *, reminder_minutes: int = 0
) -> list[IcsEvent]:
    """把考试安排转换成 ICS 事件（按考试开始时间排序）。

    ``reminder_minutes > 0`` 时每个事件带 VALARM。
    """
    _validate_reminder(reminder_minutes)
    events: list[IcsEvent] = []
    ordered = sorted(schedule.exams, key=lambda exam: (exam.exam_date, exam.start, exam.name))
    for exam in ordered:
        if exam.end < exam.start:
            raise IcsError(
                f"考试「{exam.name}」结束时间早于开始时间：{exam.start}-{exam.end}"
            )
        start = datetime.combine(exam.exam_date, exam.start, tzinfo=_SHANGHAI)
        end = datetime.combine(exam.exam_date, exam.end, tzinfo=_SHANGHAI)
        events.append(
            IcsEvent(
                summary=f"【考试】{exam.name}",
                location=exam.location,
                description=_exam_description(schedule, exam),
                uid=_make_exam_uid(schedule, exam),
                dtstart=start,
                dtend=end,
                reminder_minutes=reminder_minutes,
                alarm_description="考试提醒",
            )
        )
    return events


def _exam_description(schedule: ExamSchedule, exam: ExamSlot) -> str:
    """拼装考试事件的 DESCRIPTION 文本。"""
    lines: list[str] = []
    header = " ".join(
        part for part in (schedule.semester_name or schedule.semester, schedule.exam_type_name) if part
    )
    if header:
        lines.append(header)
    if exam.course_code:
        lines.append(f"课程编号：{exam.course_code}")
    if exam.teacher:
        lines.append(f"授课教师：{exam.teacher}")
    if exam.session:
        lines.append(f"考试场次：{exam.session}")
    if exam.seat_no:
        lines.append(f"座位号：{exam.seat_no}")
    if exam.ticket_no:
        lines.append(f"准考证号：{exam.ticket_no}")
    if exam.note:
        lines.append(f"备注：{exam.note}")
    return "\n".join(lines)


def _make_exam_uid(schedule: ExamSchedule, exam: ExamSlot) -> str:
    """根据学期与考试关键字段生成稳定唯一 UID。"""
    raw = "|".join(
        [
            "exam",
            schedule.semester,
            exam.course_code,
            exam.name,
            exam.exam_date.isoformat(),
            exam.start.strftime("%H:%M"),
            exam.end.strftime("%H:%M"),
            exam.location,
            exam.session,
            exam.seat_no,
        ]
    )
    digest = hashlib.sha1(raw.encode("utf-8")).hexdigest()[:20]
    return f"{digest}{UID_SUFFIX}"


def _parse_exam_time(text: str) -> tuple[date, time, time] | None:
    """解析 ``YYYY-MM-DD HH:MM~HH:MM`` 形式的考试时间。"""
    normalized = _clean_text(text)
    if not normalized:
        return None
    date_match = _DATE_RE.search(normalized)
    if not date_match:
        return None
    try:
        exam_date = date(
            int(date_match.group(1)),
            int(date_match.group(2)),
            int(date_match.group(3)),
        )
    except ValueError:
        return None
    times = _TIME_RE.findall(normalized[date_match.end() :])
    if len(times) < 2:
        return None
    start = time(int(times[0][0]), int(times[0][1]))
    end = time(int(times[1][0]), int(times[1][1]))
    if end < start:
        return None
    return exam_date, start, end


def _validate_reminder(minutes: int) -> None:
    """校验提醒分钟数为非负整数。"""
    if isinstance(minutes, bool) or not isinstance(minutes, int):
        raise IcsError("提醒分钟数必须是整数")
    if minutes < 0:
        raise IcsError("提醒分钟数不能为负数")
    if minutes > MAX_REMINDER_MINUTES:
        raise IcsError(f"提醒分钟数不能超过 {MAX_REMINDER_MINUTES}（7 天）")


def _clean_text(value: str) -> str:
    """压缩空白并去掉不换行空格。"""
    return re.sub(r"\s+", " ", (value or "").replace("\xa0", " ")).strip()

