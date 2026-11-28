"""课表数据模型与 HTML 解析（data-pipeline 负责实现）。

本模块只做纯数据解析，不发起任何网络请求：``parse_loadkb`` 接收
``main_index_loadkb.jsp`` 返回的 HTML 片段，输出结构化的 :class:`WeekTimetable`。

HTML 结构见 SPEC §5.1，解析规则见 SPEC §5.2：

* ``table#tab1`` 的 ``thead`` 给出 7 天列；
* 每个 ``tbody`` 行首 ``td`` 形如 ``一<br/>(01,02小节)<br/>08:30-10:05``；
* 每个课程单元格是一个或多个 ``<p title="...">``，``title`` 是转义过的 HTML，
  按 ``<br/>`` 切开后是 ``key：value`` 字段；
* 同一门跨多节课的课会在多个节次行重复出现，需要合并去重（SPEC §5.3）。
"""

from __future__ import annotations

import html as _html
import re
from dataclasses import dataclass, field
from datetime import date, time, timedelta

import lxml.html

DAY_LABELS: tuple[str, ...] = (
    "",
    "星期一",
    "星期二",
    "星期三",
    "星期四",
    "星期五",
    "星期六",
    "星期日",
)

#: 中文星期（含“天”）到 1–7 的映射。
_CN_DAY_NUM: dict[str, int] = {
    "一": 1,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "日": 7,
    "天": 7,
}

#: 周次信息正则：``第11周</span>/20周``（兼容中间空白）。
_WEEK_RE = re.compile(r"第\s*(\d+)\s*周\s*</span>\s*/\s*(\d+)\s*周")

#: 节次区间正则：``(01,02小节)`` / ``(01小节)``。
_PERIOD_LABEL_RE = re.compile(r"[（(]([^()（）]*?)小节[)）]")

#: 时间区间正则：``08:30-10:05``。
_TIME_RANGE_RE = re.compile(
    r"(\d{1,2})\s*[:：]\s*(\d{2})\s*[-–—~～]\s*(\d{1,2})\s*[:：]\s*(\d{2})"
)

#: 只取 1–2 位整数（节次编号）。
_INT_RE = re.compile(r"\d{1,2}")

#: ``上课时间`` 字段里的星期与周次。
_WEEKDAY_RE = re.compile(r"星期([一二三四五六日天])")
_TITLE_WEEK_RE = re.compile(r"第\s*(\d+)\s*周")

#: ``title`` 字段分隔符（转义后的 ``<br/>``）。
_BR_SPLIT_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)

#: ``key：value`` 字段（兼容半角冒号）。key 不允许包含冒号。
_FIELD_RE = re.compile(r"^([^：:]+)[：:](.*)$", re.DOTALL)

#: 表头/单元格里的星期文本（``星期一``，也兼容 ``周一``）。
_TH_DAY_RE = re.compile(r"(?:星期|周)([一二三四五六日天])")

#: 默认节次时间（真实系统 6 行 × 2 节；仅作异常时的兜底映射）。
DEFAULT_PERIOD_TIMES: dict[int, tuple[time, time]] = {
    1: (time(8, 30), time(10, 5)),
    2: (time(8, 30), time(10, 5)),
    3: (time(10, 25), time(12, 0)),
    4: (time(10, 25), time(12, 0)),
    5: (time(13, 0), time(14, 35)),
    6: (time(13, 0), time(14, 35)),
    7: (time(14, 45), time(16, 20)),
    8: (time(14, 45), time(16, 20)),
    9: (time(16, 40), time(18, 20)),
    10: (time(16, 40), time(18, 20)),
    11: (time(18, 30), time(20, 10)),
    12: (time(18, 30), time(20, 10)),
}


class ParseError(Exception):
    """HTML 不是可识别的课表页面 / 结构异常。"""


class NotInSemesterError(ParseError):
    """目标日期不在教学周历内。"""


@dataclass(frozen=True)
class CourseSlot:
    """合并后的一门课（某个星期的完整节次跨度）。"""

    name: str
    location: str
    day: int
    periods: tuple[int, ...]
    start: time
    end: time
    week_no: int
    attr: str = ""
    credit: str = ""
    groups: str = ""


@dataclass(frozen=True)
class CellNote:
    """无法识别为课程的单元格（考试、调课说明等）。"""

    day: int
    periods: tuple[int, ...]
    text: str


@dataclass
class WeekTimetable:
    """某一教学周的全部课程与备注。"""

    week_no: int
    total_weeks: int
    monday: date
    courses: list[CourseSlot] = field(default_factory=list)
    notes: list[CellNote] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def sunday(self) -> date:
        """该周周日。"""
        return self.monday + timedelta(days=6)

    def day_label(self, day: int) -> str:
        """1 → ``星期一`` … 7 → ``星期日``；非法值返回空字符串。"""
        return DAY_LABELS[day] if 1 <= day <= 7 else ""


def monday_of(value: date) -> date:
    """返回 ``value`` 所在周的周一（周一为一周开始）。"""
    return value - timedelta(days=value.weekday())


def extract_week_info(html_text: str) -> tuple[int, int] | None:
    """从页面文本中提取 ``(当前周, 总周数)``，找不到返回 ``None``。

    兼容主页 HTML 与课表片段里的两种形式::

        <span class="main_text main_color">第11周</span>/20周
        $("#li_showWeek").html("<span ...>第11周</span>/20周");
    """
    match = _WEEK_RE.search(html_text or "")
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def parse_loadkb(html: str, monday: date) -> WeekTimetable:
    """解析本周课表 HTML 片段（纯函数，不联网）。

    :param html: ``main_index_loadkb.jsp`` 返回的 HTML。
    :param monday: 目标周周一（内部会再做一次归一化，传入其它日期也安全）。
    :raises ParseError: 不是课表页面（缺少 ``table#tab1``）。
    :raises NotInSemesterError: 页面没有 ``第N周/总周数``，即当前日期不在教学周历内。
    """
    if not isinstance(html, str) or not html.strip():
        raise ParseError("课表页面为空，无法解析")

    table = _find_timetable(html)
    if table is None:
        raise ParseError("页面中没有找到课表表格（table#tab1），可能不是课表页面或登录已失效")

    week_info = extract_week_info(html)
    if week_info is None:
        raise NotInSemesterError("当前日期不在教学周历内")
    week_no, total_weeks = week_info

    timetable = WeekTimetable(
        week_no=week_no,
        total_weeks=total_weeks,
        monday=monday_of(monday),
    )

    day_by_column = _parse_header(table, timetable.warnings)
    period_times = _parse_period_times(table)

    occurrences: list[_Occurrence] = []
    for row_index, row in enumerate(_tbody_rows(table), start=1):
        cells = _expand_cells(row)
        if not cells:
            timetable.warnings.append(f"课表第 {row_index} 行为空行，已跳过")
            continue

        row_periods, row_times = _parse_row_label(cells[0][0].text_content())
        if not row_periods:
            timetable.warnings.append(
                f"课表第 {row_index} 行的节次/时间无法识别，已跳过该行"
            )
            continue
        if row_times is None:
            timetable.warnings.append(
                f"课表第 {row_index} 行未识别到上课时间，已使用默认节次时间"
            )

        for cell, column, colspan in cells[1:]:
            day = day_by_column.get(column)
            if day is None:
                continue
            if colspan > 1:
                timetable.warnings.append(
                    f"课表第 {row_index} 行存在跨列单元格，已按第 {column} 列（{DAY_LABELS[day]}）处理"
                )
            _parse_cell(
                cell=cell,
                day=day,
                row_periods=row_periods,
                period_times=period_times,
                occurrences=occurrences,
                notes=timetable.notes,
                warnings=timetable.warnings,
            )

    timetable.courses = _merge_occurrences(occurrences, week_no)
    return timetable


# ---------------------------------------------------------------------------
# 内部辅助
# ---------------------------------------------------------------------------


@dataclass
class _Occurrence:
    """某个 ``<p>`` 里的一门课（尚未合并）。"""

    name: str
    location: str
    day: int
    periods: tuple[int, ...]
    start: time
    end: time
    attr: str
    credit: str
    groups: str


def _find_timetable(html: str) -> lxml.html.HtmlElement | None:
    """定位 ``table#tab1``；HTML 损坏时抛 :class:`ParseError`。"""
    try:
        tree = lxml.html.fromstring(html)
    except (lxml.etree.ParserError, ValueError) as exc:  # type: ignore[attr-defined]
        raise ParseError(f"课表页面解析失败：{exc}") from exc
    except Exception as exc:  # pragma: no cover - lxml 极少抛其它异常
        raise ParseError(f"课表页面解析失败：{exc}") from exc
    tables = tree.xpath('//table[@id="tab1"]')
    return tables[0] if tables else None


def _tbody_rows(table: lxml.html.HtmlElement) -> list[lxml.html.HtmlElement]:
    """返回 ``tbody`` 下的所有 ``tr``（无 tbody 时退回全部 tr）。"""
    rows = table.xpath("./tbody/tr")
    if rows:
        return rows
    return [tr for tr in table.xpath(".//tr") if tr.xpath("./td")]


def _expand_cells(row: lxml.html.HtmlElement) -> list[tuple[lxml.html.HtmlElement, int, int]]:
    """展开一行里的 ``td``，返回 ``(元素, 起始列, colspan)``。"""
    result: list[tuple[lxml.html.HtmlElement, int, int]] = []
    column = 0
    for cell in row.xpath("./td|./th"):
        try:
            span = max(1, int(cell.get("colspan") or 1))
        except ValueError:
            span = 1
        result.append((cell, column, span))
        column += span
    return result


def _parse_header(
    table: lxml.html.HtmlElement, warnings: list[str]
) -> dict[int, int]:
    """解析表头，返回 ``列号 -> day(1..7)`` 映射（不假设顺序）。"""
    headers = table.xpath("./thead/tr/th")
    if not headers:
        headers = table.xpath(".//tr[1]/th")
    day_by_column: dict[int, int] = {}
    column = 0
    for th in headers:
        try:
            span = max(1, int(th.get("colspan") or 1))
        except ValueError:
            span = 1
        text = _normalize_text(th.text_content())
        match = _TH_DAY_RE.search(text)
        if match:
            day = _CN_DAY_NUM[match.group(1)]
            day_by_column[column] = day
        elif column == 0 and ("节次" in text or "周" in text):
            pass  # 行首「周/节次」列，不是星期
        elif text:
            warnings.append(f"表头第 {column + 1} 列「{text}」无法识别为星期，已忽略")
        column += span
    return day_by_column


def _parse_period_times(table: lxml.html.HtmlElement) -> dict[int, tuple[time, time]]:
    """建立 ``节次 -> (开始, 结束)`` 映射，先用默认表，再用真实行首覆盖。"""
    period_times: dict[int, tuple[time, time]] = dict(DEFAULT_PERIOD_TIMES)
    for row in _tbody_rows(table):
        cells = _expand_cells(row)
        if not cells:
            continue
        periods, times = _parse_row_label(cells[0][0].text_content())
        if not periods or times is None:
            continue
        for period in periods:
            period_times[period] = times
    return period_times


def _parse_row_label(text: str) -> tuple[tuple[int, ...], tuple[time, time] | None]:
    """解析行首单元格，返回 ``(节次元组, (开始, 结束) 或 None)``。"""
    normalized = _normalize_text(text)
    periods: tuple[int, ...] = ()
    label_match = _PERIOD_LABEL_RE.search(normalized)
    if label_match:
        periods = tuple(sorted({int(item) for item in _INT_RE.findall(label_match.group(1))}))
    time_match = _TIME_RANGE_RE.search(normalized)
    if time_match:
        start = time(int(time_match.group(1)), int(time_match.group(2)))
        end = time(int(time_match.group(3)), int(time_match.group(4)))
        return periods, (start, end)
    return periods, None


def _parse_cell(
    *,
    cell: lxml.html.HtmlElement,
    day: int,
    row_periods: tuple[int, ...],
    period_times: dict[int, tuple[time, time]],
    occurrences: list[_Occurrence],
    notes: list[CellNote],
    warnings: list[str],
) -> None:
    """解析一个课程单元格：收集 ``<p>`` 课程，或记录 :class:`CellNote`。"""
    paragraphs = cell.xpath(".//p")
    parsed_any = False
    for paragraph in paragraphs:
        parsed = _parse_paragraph(paragraph)
        if parsed is None:
            continue
        name, location, time_text, attr, credit, groups = parsed
        periods = _extract_periods(time_text) or row_periods
        if not periods:
            warnings.append(f"{DAY_LABELS[day]}「{name}」缺少节次信息，已跳过")
            continue

        title_day = _extract_weekday(time_text)
        if title_day is not None and title_day != day:
            warnings.append(
                f"{DAY_LABELS[day]}「{name}」的上课时间标注为{DAY_LABELS[title_day]}，"
                f"与表头不一致，已按表头（{DAY_LABELS[day]}）处理"
            )

        span_start, span_end = _span_times(periods, period_times)
        occurrences.append(
            _Occurrence(
                name=name,
                location=location,
                day=day,
                periods=periods,
                start=span_start,
                end=span_end,
                attr=attr,
                credit=credit,
                groups=groups,
            )
        )
        parsed_any = True

    if parsed_any:
        return

    # 非标准单元格：没有可解析的课程，但有可见文本（考试/调课/“***”等）。
    text = _normalize_text(cell.text_content())
    if text:
        notes.append(CellNote(day=day, periods=row_periods, text=text))
    elif paragraphs:
        for paragraph in paragraphs:
            paragraph_text = _normalize_text(paragraph.text_content())
            if paragraph_text:
                notes.append(CellNote(day=day, periods=row_periods, text=paragraph_text))


def _parse_paragraph(
    paragraph: lxml.html.HtmlElement,
) -> tuple[str, str, str, str, str, str] | None:
    """解析 ``<p title=...>``，返回
    ``(name, location, time_text, attr, credit, groups)``；解析不出课程返回 ``None``。
    """
    fields = _parse_title_fields(paragraph.get("title") or "")
    visible_name, visible_location = _split_visible_text(paragraph.text_content())

    name = (fields.get("课程名称") or "").strip() or visible_name
    if not name:
        return None
    location = (fields.get("上课地点") or "").strip() or visible_location
    time_text = (fields.get("上课时间") or "").strip()
    attr = (fields.get("课程属性") or "").strip()
    credit = (fields.get("课程学分") or "").strip()
    groups = (fields.get("分组名") or "").strip()
    return name, location, time_text, attr, credit, groups


def _parse_title_fields(title: str) -> dict[str, str]:
    """把转义 HTML 的 ``title`` 解析为字段字典。

    例如 ``课程学分：1&lt;br/&gt;课程属性：必修&lt;br/&gt;...`` 先
    ``html.unescape`` 再按 ``<br/>`` 切分，最后按 ``key：value`` 拆分。
    """
    if not title:
        return {}
    unescaped = _html.unescape(title)
    fields: dict[str, str] = {}
    for part in _BR_SPLIT_RE.split(unescaped):
        part = part.strip()
        if not part:
            continue
        match = _FIELD_RE.match(part)
        if not match:
            continue
        key = match.group(1).strip()
        value = match.group(2).strip()
        if key:
            fields[key] = value
    return fields


def _split_visible_text(text: str) -> tuple[str, str]:
    """从 ``<p>`` 可见文本兜底拆出 ``(课程名, 地点)``。

    可见文本形如 ``机电认知实训..机电工程实训中心-五轴加工中心实训区``
    （截断课程名 + ``..`` + 地点；``</br>`` 被 lxml 丢弃后无分隔符）。
    """
    normalized = _normalize_text(text)
    if not normalized:
        return "", ""
    if ".." in normalized:
        name, _, location = normalized.partition("..")
        return name.strip(), location.strip()
    return normalized, ""


def _extract_periods(time_text: str) -> tuple[int, ...]:
    """从 ``上课时间`` 文本的 ``[...]`` 中提取完整节次。"""
    match = re.search(r"\[([^\]]*)\]", time_text or "")
    if not match:
        return ()
    return tuple(sorted({int(item) for item in _INT_RE.findall(match.group(1))}))


def _extract_weekday(time_text: str) -> int | None:
    """从 ``上课时间`` 文本提取星期编号（``星期一`` → 1）。"""
    match = _WEEKDAY_RE.search(time_text or "")
    if not match:
        return None
    return _CN_DAY_NUM[match.group(1)]


def _span_times(
    periods: tuple[int, ...], period_times: dict[int, tuple[time, time]]
) -> tuple[time, time]:
    """按节次映射计算一段课程的 ``(开始, 结束)``。"""
    known = [period for period in periods if period in period_times]
    if not known:
        return time(0, 0), time(0, 0)
    first = min(known)
    last = max(known)
    return period_times[first][0], period_times[last][1]


def _merge_occurrences(
    occurrences: list[_Occurrence], week_no: int
) -> list[CourseSlot]:
    """合并去重：同一门课在多个节次行重复出现时合成一条。"""
    merged: dict[tuple[str, str, int, str, str], _Occurrence] = {}
    for item in occurrences:
        key = (item.name, item.location, item.day, item.attr, item.credit)
        current = merged.get(key)
        if current is None:
            merged[key] = _Occurrence(
                name=item.name,
                location=item.location,
                day=item.day,
                periods=item.periods,
                start=item.start,
                end=item.end,
                attr=item.attr,
                credit=item.credit,
                groups=item.groups,
            )
            continue
        merged[key] = _Occurrence(
            name=current.name,
            location=current.location,
            day=current.day,
            periods=tuple(sorted(set(current.periods) | set(item.periods))),
            start=min(current.start, item.start),
            end=max(current.end, item.end),
            attr=current.attr,
            credit=current.credit,
            groups=current.groups or item.groups,
        )

    slots = [
        CourseSlot(
            name=item.name,
            location=item.location,
            day=item.day,
            periods=item.periods,
            start=item.start,
            end=item.end,
            week_no=week_no,
            attr=item.attr,
            credit=item.credit,
            groups=item.groups,
        )
        for item in merged.values()
    ]
    slots.sort(key=lambda slot: (slot.day, min(slot.periods) if slot.periods else 99, slot.name))
    return slots


def _normalize_text(text: str) -> str:
    """压缩空白（把换行/制表符/连续空格压成单个空格）。"""
    return re.sub(r"\s+", " ", text or "").strip()


__all__ = [
    "DAY_LABELS",
    "CellNote",
    "CourseSlot",
    "DEFAULT_PERIOD_TIMES",
    "NotInSemesterError",
    "ParseError",
    "WeekTimetable",
    "extract_week_info",
    "monday_of",
    "parse_loadkb",
]
