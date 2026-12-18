"""jwxt_ics.ics（RFC5545 生成器）单元测试。

覆盖：事件数与顺序、日期/起止时间、UID 稳定唯一、独立解析器回读字段、
TEXT 转义边界、UTF-8 安全 75 octets 折叠、空 LOCATION 省略、VALARM 开关、
CRLF-only、首末行、文件写入，以及 samples/ 示例文件的合法性。

注意：DSH 沙箱下系统临时目录（%TEMP%）不可写，测试统一用项目内
``.data/test-tmp/`` 作为临时目录。
"""

from __future__ import annotations

import re
import shutil
import unittest
import uuid
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from jwxt_ics.ics import (
    MAX_REMINDER_MINUTES,
    PRODID,
    TIMEZONE_NAME,
    IcsError,
    IcsEvent,
    build_calendar,
    events_from_timetable,
    write_ics,
)
from jwxt_ics.timetable import CourseSlot, WeekTimetable

CRLF = "\r\n"
PROJECT_ROOT = Path(__file__).resolve().parent.parent
SAMPLES_DIR = PROJECT_ROOT / "samples"
TEST_TMP_ROOT = PROJECT_ROOT / ".data" / "test-tmp"
UTC = timezone.utc
TZ_CST = timezone(timedelta(hours=8), "Asia/Shanghai")
MONDAY_11 = date(2026, 11, 2)
MONDAY_12 = date(2026, 11, 9)
UID_RE = re.compile(r"^[0-9a-f]{20}@jwxt-ics\.syucu$")
DTSTAMP_RE = re.compile(r"^\d{8}T\d{6}Z$")
DTLOCAL_RE = re.compile(r"^\d{8}T\d{6}$")


# ---------------------------------------------------------------------------
# 最小独立 ICS 解析器（刻意不复用被测模块内部函数，作为交叉校验）
# ---------------------------------------------------------------------------


def _physical_lines(text: str) -> list[str]:
    """按 CRLF 切出物理行；要求文本以 CRLF 结尾。"""
    if not text.endswith(CRLF):
        raise AssertionError("ICS 文本未以 CRLF 结尾")
    return text[: -len(CRLF)].split(CRLF)


def _unfold(text: str) -> list[str]:
    """解折叠：CRLF + 单个空格开头的续行拼回上一逻辑行。"""
    logical: list[str] = []
    for line in _physical_lines(text):
        if line.startswith(" ") and logical:
            logical[-1] += line[1:]
        else:
            logical.append(line)
    return logical


def _split_property(line: str) -> tuple[str, dict[str, str], str]:
    """拆分 ``NAME;PARAM=VALUE:值`` 形式的一行（值可含冒号）。"""
    head, sep, value = line.partition(":")
    if not sep:
        raise AssertionError(f"属性行缺少冒号：{line!r}")
    chunks = head.split(";")
    name = chunks[0].upper()
    params: dict[str, str] = {}
    for chunk in chunks[1:]:
        key, _, val = chunk.partition("=")
        params[key.upper()] = val
    return name, params, value


def _parse_ics(text: str) -> dict:
    """把 ICS 文本解析为组件树：``{"name", "props", "children"}``。"""
    root: dict = {"name": "ROOT", "props": {}, "children": []}
    stack: list[dict] = [root]
    for line in _unfold(text):
        if line.startswith("BEGIN:"):
            comp: dict = {"name": line[len("BEGIN:"):], "props": {}, "children": []}
            stack[-1]["children"].append(comp)
            stack.append(comp)
        elif line.startswith("END:"):
            expected = line[len("END:"):]
            comp = stack.pop()
            if comp["name"] != expected:
                raise AssertionError(f"BEGIN/END 不配对：{comp['name']} / {expected}")
        else:
            name, params, value = _split_property(line)
            stack[-1]["props"][name] = {"params": params, "value": value, "line": line}
    if len(stack) != 1:
        raise AssertionError(f"存在 {len(stack) - 1} 个未闭合组件")
    children = root["children"]
    if not children or children[0]["name"] != "VCALENDAR":
        raise AssertionError("顶层组件不是 VCALENDAR")
    return children[0]


def _children(comp: dict, name: str) -> list[dict]:
    """取直接子组件（按名称）。"""
    return [child for child in comp["children"] if child["name"] == name]


def _prop(comp: dict, name: str) -> dict | None:
    """取属性（返回 ``{"params", "value", "line"}``）。"""
    return comp["props"].get(name.upper())


def _value(comp: dict, name: str) -> str:
    """取属性原始值，不存在则断言失败。"""
    prop = _prop(comp, name)
    if prop is None:
        raise AssertionError(f"缺少属性 {name}")
    return prop["value"]


def _unescape_text(value: str) -> str:
    """RFC5545 TEXT 反转义（``\\\\`` / ``\\;`` / ``\\,`` / ``\\n``）。"""
    out: list[str] = []
    index = 0
    mapping = {"n": "\n", "N": "\n", "\\": "\\", ";": ";", ",": ","}
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value):
            nxt = value[index + 1]
            out.append(mapping.get(nxt, nxt))
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


# ---------------------------------------------------------------------------
# 测试数据构造
# ---------------------------------------------------------------------------


def _slot(
    name: str,
    location: str,
    day: int,
    periods: tuple[int, ...],
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    week_no: int = 11,
    attr: str = "",
    credit: str = "",
    groups: str = "",
) -> CourseSlot:
    return CourseSlot(
        name=name,
        location=location,
        day=day,
        periods=periods,
        start=time(start[0], start[1]),
        end=time(end[0], end[1]),
        week_no=week_no,
        attr=attr,
        credit=credit,
        groups=groups,
    )


def _sample_slots(week_no: int = 11) -> list[CourseSlot]:
    return [
        _slot(
            "机电认知实训",
            "机电工程实训中心-五轴加工中心实训区",
            1,
            (1, 2, 3, 4, 5, 6, 7, 8),
            (8, 30),
            (16, 20),
            week_no=week_no,
            attr="必修",
            credit="1",
        ),
        _slot(
            "大学英语1(3)（分组08-C）",
            "业精楼C309",
            4,
            (3, 4),
            (10, 25),
            (12, 0),
            week_no=week_no,
            attr="必修",
            credit="2",
            groups="08-C",
        ),
        _slot(
            "物理实验I",
            "科技楼308",
            5,
            (1, 2),
            (8, 30),
            (10, 5),
            week_no=week_no,
            attr="必修",
            credit="1",
        ),
    ]


def _timetable(
    slots: list[CourseSlot] | None = None,
    *,
    week_no: int = 11,
    monday: date = MONDAY_11,
) -> WeekTimetable:
    return WeekTimetable(
        week_no=week_no,
        total_weeks=20,
        monday=monday,
        courses=list(_sample_slots() if slots is None else slots),
    )


def _simple_event(
    *,
    summary: str = "高等数学A(1)",
    location: str = "业精楼B405",
    description: str = "第11周 星期一 第1-2节",
    uid: str = "abcdef0123456789abcd@jwxt-ics.syucu",
    start: datetime | None = None,
    end: datetime | None = None,
    reminder_minutes: int = 0,
) -> IcsEvent:
    return IcsEvent(
        summary=summary,
        location=location,
        description=description,
        uid=uid,
        dtstart=start or datetime(2026, 11, 2, 8, 30, tzinfo=TZ_CST),
        dtend=end or datetime(2026, 11, 2, 10, 5, tzinfo=TZ_CST),
        reminder_minutes=reminder_minutes,
    )


def _make_temp_dir() -> Path:
    directory = TEST_TMP_ROOT / f"ics-{uuid.uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


class _IcsAssertMixin(unittest.TestCase):
    """ICS 通用断言。"""

    def assert_crlf_only(self, text: str) -> None:
        """全文只允许 CRLF 作为换行符，且以 CRLF 结尾。"""
        self.assertTrue(text.endswith(CRLF), "ICS 未以 CRLF 结尾")
        rest = text.replace(CRLF, "")
        self.assertNotIn("\n", rest, "存在裸 LF 行尾")
        self.assertNotIn("\r", rest, "存在裸 CR 行尾")

    def assert_folded(self, text: str) -> None:
        """每个物理行 ≤75 octets，续行以单个空格开头。"""
        lines = _physical_lines(text)
        for index, line in enumerate(lines):
            octets = len(line.encode("utf-8"))
            self.assertLessEqual(octets, 75, f"第 {index + 1} 行 {octets} octets 超长：{line!r}")
            if index > 0 and line.startswith(" "):
                self.assertNotEqual(line, " ", "续行只有空格，内容丢失")

    def assert_first_last(self, text: str) -> None:
        """首行 BEGIN:VCALENDAR，末行 END:VCALENDAR。"""
        lines = _physical_lines(text)
        self.assertEqual(lines[0], "BEGIN:VCALENDAR")
        self.assertEqual(lines[-1], "END:VCALENDAR")


# ---------------------------------------------------------------------------
# events_from_timetable
# ---------------------------------------------------------------------------


class EventsFromTimetableTest(_IcsAssertMixin):
    """课表 → 事件转换。"""

    def test_event_count_and_order(self) -> None:
        events = events_from_timetable(_timetable())
        self.assertEqual(len(events), 3)
        self.assertEqual(
            [event.summary for event in events],
            ["机电认知实训", "大学英语1(3)（分组08-C）", "物理实验I"],
        )

    def test_dates_and_times(self) -> None:
        events = events_from_timetable(_timetable())
        first = events[0]
        self.assertEqual(first.dtstart.date(), date(2026, 11, 2))
        self.assertEqual((first.dtstart.hour, first.dtstart.minute), (8, 30))
        self.assertEqual((first.dtend.hour, first.dtend.minute), (16, 20))
        self.assertEqual(first.dtend - first.dtstart, timedelta(hours=7, minutes=50))
        # day=4 → 2026-11-05（周四）；day=5 → 2026-11-06（周五）
        self.assertEqual(events[1].dtstart.date(), date(2026, 11, 5))
        self.assertEqual((events[1].dtstart.hour, events[1].dtstart.minute), (10, 25))
        self.assertEqual(events[2].dtstart.date(), date(2026, 11, 6))
        for event in events:
            self.assertIsNotNone(event.dtstart.tzinfo)
            self.assertEqual(event.dtstart.utcoffset(), timedelta(hours=8))
            self.assertEqual(event.dtend.utcoffset(), timedelta(hours=8))

    def test_description_contains_periods_credit_attr_groups(self) -> None:
        events = events_from_timetable(_timetable())
        text = events[0].description
        self.assertIn("第11周", text)
        self.assertIn("星期一", text)
        self.assertIn("第1-8节", text)
        self.assertIn("学分：1", text)
        self.assertIn("属性：必修", text)
        second = events[1].description
        self.assertIn("第3-4节", second)
        self.assertIn("分组：08-C", second)

    def test_non_contiguous_and_single_periods(self) -> None:
        slots = [
            _slot("跳跃节次课", "A101", 2, (1, 2, 5), (8, 30), (11, 55)),
            _slot("单节课", "B202", 3, (9,), (18, 30), (19, 15)),
        ]
        events = events_from_timetable(_timetable(slots))
        self.assertIn("第1,2,5节", events[0].description)
        self.assertIn("第9节", events[1].description)

    def test_uid_unique_stable_and_formatted(self) -> None:
        events = events_from_timetable(_timetable())
        uids = [event.uid for event in events]
        self.assertEqual(len(set(uids)), len(uids))
        for uid in uids:
            self.assertRegex(uid, UID_RE)
        again = events_from_timetable(_timetable())
        self.assertEqual(uids, [event.uid for event in again])

    def test_uid_differs_across_weeks(self) -> None:
        week11 = events_from_timetable(_timetable(week_no=11, monday=MONDAY_11))
        week12 = events_from_timetable(_timetable(week_no=12, monday=MONDAY_12))
        self.assertEqual(set(e.uid for e in week11) & set(e.uid for e in week12), set())

    def test_reminder_written_to_events(self) -> None:
        events = events_from_timetable(_timetable(), reminder_minutes=15)
        self.assertTrue(all(event.reminder_minutes == 15 for event in events))
        default = events_from_timetable(_timetable())
        self.assertTrue(all(event.reminder_minutes == 0 for event in default))

    def test_empty_timetable(self) -> None:
        self.assertEqual(events_from_timetable(_timetable(slots=[])), [])

    def test_invalid_reminder(self) -> None:
        with self.assertRaises(IcsError):
            events_from_timetable(_timetable(), reminder_minutes=-1)
        with self.assertRaises(IcsError):
            events_from_timetable(_timetable(), reminder_minutes="15")  # type: ignore[arg-type]

    def test_invalid_day_and_time_raise(self) -> None:
        bad_day = _slot("坏星期", "", 0, (1,), (8, 30), (10, 5))
        with self.assertRaises(IcsError):
            events_from_timetable(_timetable([bad_day]))
        bad_time = _slot("坏时间", "", 1, (1,), (10, 5), (8, 30))
        with self.assertRaises(IcsError):
            events_from_timetable(_timetable([bad_time]))


# ---------------------------------------------------------------------------
# build_calendar 结构
# ---------------------------------------------------------------------------


class CalendarStructureTest(_IcsAssertMixin):
    """VCALENDAR / VEVENT 必备字段与行格式。"""

    def setUp(self) -> None:
        self.events = events_from_timetable(_timetable())
        self.text = build_calendar(self.events, "课表 第11周 (2026-11-02~11-08)")
        self.calendar = _parse_ics(self.text)

    def test_first_last_and_crlf_only(self) -> None:
        self.assert_first_last(self.text)
        self.assert_crlf_only(self.text)

    def test_folded_line_lengths(self) -> None:
        self.assert_folded(self.text)

    def test_calendar_required_properties(self) -> None:
        self.assertEqual(self.calendar["name"], "VCALENDAR")
        self.assertEqual(_value(self.calendar, "VERSION"), "2.0")
        self.assertEqual(_value(self.calendar, "PRODID"), PRODID)
        self.assertEqual(_value(self.calendar, "CALSCALE"), "GREGORIAN")
        self.assertEqual(_value(self.calendar, "X-WR-TIMEZONE"), TIMEZONE_NAME)
        self.assertEqual(
            _unescape_text(_value(self.calendar, "X-WR-CALNAME")),
            "课表 第11周 (2026-11-02~11-08)",
        )

    def test_fixed_vtimezone(self) -> None:
        timezones = _children(self.calendar, "VTIMEZONE")
        self.assertEqual(len(timezones), 1)
        vtz = timezones[0]
        self.assertEqual(_value(vtz, "TZID"), "Asia/Shanghai")
        standards = _children(vtz, "STANDARD")
        self.assertEqual(len(standards), 1)
        self.assertEqual(_value(standards[0], "TZOFFSETFROM"), "+0800")
        self.assertEqual(_value(standards[0], "TZOFFSETTO"), "+0800")
        self.assertEqual(_value(standards[0], "DTSTART"), "19700101T000000")
        self.assertEqual(_children(vtz, "DAYLIGHT"), [])

    def test_event_count(self) -> None:
        self.assertEqual(len(_children(self.calendar, "VEVENT")), 3)

    def test_event_required_properties(self) -> None:
        now = datetime.now(timezone.utc)
        for event in _children(self.calendar, "VEVENT"):
            self.assertRegex(_value(event, "UID"), UID_RE)
            dtstamp = _value(event, "DTSTAMP")
            self.assertRegex(dtstamp, DTSTAMP_RE)
            stamp = datetime.strptime(dtstamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
            self.assertLess(abs((now - stamp).total_seconds()), 120)
            for name in ("DTSTART", "DTEND"):
                prop = _prop(event, name)
                assert prop is not None
                self.assertEqual(prop["params"], {"TZID": "Asia/Shanghai"})
                self.assertRegex(prop["value"], DTLOCAL_RE)
            self.assertIn("SUMMARY", event["props"])
            self.assertIn("DESCRIPTION", event["props"])
            self.assertEqual(_value(event, "STATUS"), "CONFIRMED")
            self.assertEqual(_value(event, "TRANSP"), "OPAQUE")

    def test_event_field_roundtrip(self) -> None:
        vevents = _children(self.calendar, "VEVENT")
        first = vevents[0]
        self.assertEqual(_unescape_text(_value(first, "SUMMARY")), "机电认知实训")
        self.assertEqual(
            _unescape_text(_value(first, "LOCATION")),
            "机电工程实训中心-五轴加工中心实训区",
        )
        start = datetime.strptime(_value(first, "DTSTART"), "%Y%m%dT%H%M%S")
        end = datetime.strptime(_value(first, "DTEND"), "%Y%m%dT%H%M%S")
        self.assertEqual(start, datetime(2026, 11, 2, 8, 30))
        self.assertEqual(end, datetime(2026, 11, 2, 16, 20))
        description = _unescape_text(_value(first, "DESCRIPTION"))
        self.assertIn("星期一", description)
        self.assertIn("\n", description)

    def test_event_order_matches_input(self) -> None:
        summaries = [
            _unescape_text(_value(event, "SUMMARY"))
            for event in _children(self.calendar, "VEVENT")
        ]
        self.assertEqual(summaries, [event.summary for event in self.events])

    def test_empty_calendar_is_still_valid(self) -> None:
        text = build_calendar([], "空课表")
        self.assert_first_last(text)
        calendar = _parse_ics(text)
        self.assertEqual(_children(calendar, "VEVENT"), [])
        self.assertEqual(len(_children(calendar, "VTIMEZONE")), 1)

    def test_empty_calendar_name_fallback(self) -> None:
        calendar = _parse_ics(build_calendar([], "   "))
        self.assertTrue(_unescape_text(_value(calendar, "X-WR-CALNAME")))

    def test_naive_datetime_raises(self) -> None:
        event = IcsEvent(
            summary="无时区",
            location="",
            description="",
            uid="naiveuid@jwxt-ics.syucu",
            dtstart=datetime(2026, 11, 2, 8, 30),
            dtend=datetime(2026, 11, 2, 10, 5),
        )
        with self.assertRaises(IcsError):
            build_calendar([event], "坏日历")

    def test_utc_datetime_converted_to_shanghai(self) -> None:
        event = _simple_event(
            uid="utcuid@jwxt-ics.syucu",
            start=datetime(2026, 11, 2, 0, 30, tzinfo=UTC),
            end=datetime(2026, 11, 2, 2, 5, tzinfo=UTC),
        )
        vevent = _children(_parse_ics(build_calendar([event], "UTC 输入")), "VEVENT")[0]
        self.assertEqual(_value(vevent, "DTSTART"), "20261102T083000")
        self.assertEqual(_value(vevent, "DTEND"), "20261102T100500")

    def test_duplicate_uid_raises(self) -> None:
        event = _simple_event()
        with self.assertRaises(IcsError):
            build_calendar([event, event], "重复 UID")

    def test_empty_uid_raises(self) -> None:
        event = _simple_event(uid="   ")
        with self.assertRaises(IcsError):
            build_calendar([event], "空 UID")

    def test_end_before_start_raises(self) -> None:
        event = _simple_event(
            start=datetime(2026, 11, 2, 10, 5, tzinfo=TZ_CST),
            end=datetime(2026, 11, 2, 8, 30, tzinfo=TZ_CST),
        )
        with self.assertRaises(IcsError):
            build_calendar([event], "时间倒挂")

    def test_location_empty_omitted(self) -> None:
        event = _simple_event(location="")
        vevent = _children(_parse_ics(build_calendar([event], "无地点")), "VEVENT")[0]
        self.assertIsNone(_prop(vevent, "LOCATION"))
        # 空白地点也不输出 LOCATION
        blank = _simple_event(location="   ", uid="blank@jwxt-ics.syucu")
        vevent = _children(_parse_ics(build_calendar([blank], "空白地点")), "VEVENT")[0]
        self.assertIsNone(_prop(vevent, "LOCATION"))

    def test_location_present_when_nonempty(self) -> None:
        vevent = _children(_parse_ics(self.text), "VEVENT")[0]
        self.assertIsNotNone(_prop(vevent, "LOCATION"))


# ---------------------------------------------------------------------------
# TEXT 转义与折叠边界
# ---------------------------------------------------------------------------


class EscapingAndFoldingTest(_IcsAssertMixin):
    """转义边界与 UTF-8 折叠。"""

    def _single_event(self, **kwargs: object) -> dict:
        event = _simple_event(**kwargs)  # type: ignore[arg-type]
        text = build_calendar([event], "转义测试")
        self.assert_crlf_only(text)
        self.assert_folded(text)
        return _children(_parse_ics(text), "VEVENT")[0]

    def test_summary_escaping_roundtrip(self) -> None:
        summary = "课程,名称;测试\\路径\n第二行"
        vevent = self._single_event(summary=summary)
        raw = _value(vevent, "SUMMARY")
        self.assertIn("\\,", raw)
        self.assertIn("\\;", raw)
        self.assertIn("\\\\", raw)
        self.assertIn("\\n", raw)
        self.assertEqual(_unescape_text(raw), summary)

    def test_description_escaping_roundtrip(self) -> None:
        description = "第11周 星期一 第1-2节\n学分：2 属性：必修\n备,注;斜杠\\结束"
        vevent = self._single_event(description=description)
        self.assertEqual(_unescape_text(_value(vevent, "DESCRIPTION")), description)

    def test_location_escaping_roundtrip(self) -> None:
        location = "业精楼,C309;东\\侧"
        vevent = self._single_event(location=location)
        self.assertEqual(_unescape_text(_value(vevent, "LOCATION")), location)

    def test_calendar_name_escaping_roundtrip(self) -> None:
        name = "课表,第11周;测试\\名称"
        calendar = _parse_ics(build_calendar([], name))
        self.assertEqual(_unescape_text(_value(calendar, "X-WR-CALNAME")), name)

    def test_long_chinese_summary_folds_utf8_safely(self) -> None:
        summary = "超长中文课程名称测试" * 40  # 400 字符 ≈ 1200 octets
        text = build_calendar([_simple_event(summary=summary)], "长名称")
        self.assert_folded(text)
        lines = _physical_lines(text)
        self.assertTrue(any(line.startswith(" ") for line in lines), "超长内容应产生续行")
        vevent = _children(_parse_ics(text), "VEVENT")[0]
        self.assertEqual(_unescape_text(_value(vevent, "SUMMARY")), summary)

    def test_long_ascii_summary_folds(self) -> None:
        summary = "A" * 200
        vevent = self._single_event(summary=summary)
        self.assertEqual(_unescape_text(_value(vevent, "SUMMARY")), summary)

    def test_long_description_with_newlines_folds(self) -> None:
        description = "\n".join(f"第{index}行：" + "描述内容" * 10 for index in range(1, 8))
        event = _simple_event(description=description)
        text = build_calendar([event], "长描述")
        self.assert_folded(text)
        vevent = _children(_parse_ics(text), "VEVENT")[0]
        self.assertEqual(_unescape_text(_value(vevent, "DESCRIPTION")), description)

    def test_long_utf8_line_never_split_mid_character(self) -> None:
        summary = "汉字混合ASCII" * 30
        text = build_calendar([_simple_event(summary=summary)], "折叠")
        for line in _physical_lines(text):
            # 每个物理行都必须能完整解码（split 后本身是 str，这里验证编码回环）
            self.assertEqual(line.encode("utf-8").decode("utf-8"), line)
            self.assertLessEqual(len(line.encode("utf-8")), 75)
        vevent = _children(_parse_ics(text), "VEVENT")[0]
        self.assertEqual(_unescape_text(_value(vevent, "SUMMARY")), summary)

    def test_fold_boundary_at_75_octets(self) -> None:
        # "SUMMARY:" 占 8 octets：67 个 ASCII 字符恰好 75 octets，不折叠
        text = build_calendar([_simple_event(summary="A" * 67)], "边界75")
        summary_lines = [line for line in _physical_lines(text) if line.startswith("SUMMARY:")]
        self.assertEqual(len(summary_lines), 1)
        self.assertEqual(len(summary_lines[0].encode("utf-8")), 75)
        # 68 个字符 → 76 octets，必须折成两个物理行
        text = build_calendar(
            [_simple_event(summary="A" * 68, uid="boundary@jwxt-ics.syucu")],
            "边界76",
        )
        physical = _physical_lines(text)
        index = physical.index("SUMMARY:" + "A" * 67)
        self.assertTrue(physical[index + 1].startswith(" "))
        self.assertEqual(
            physical[index] + physical[index + 1][1:],
            "SUMMARY:" + "A" * 68,
        )

    def test_crlf_in_text_normalized(self) -> None:
        description = "第一行\r\n第二行\r第三行"
        vevent = self._single_event(description=description)
        self.assertEqual(
            _unescape_text(_value(vevent, "DESCRIPTION")),
            "第一行\n第二行\n第三行",
        )


# ---------------------------------------------------------------------------
# VALARM
# ---------------------------------------------------------------------------


class ValarmTest(_IcsAssertMixin):
    """提醒（VALARM）开关与内容。"""

    def test_no_valarm_by_default(self) -> None:
        text = build_calendar(events_from_timetable(_timetable()), "默认无提醒")
        for event in _children(_parse_ics(text), "VEVENT"):
            self.assertEqual(_children(event, "VALARM"), [])

    def test_valarm_when_reminder_positive(self) -> None:
        events = events_from_timetable(_timetable(), reminder_minutes=15)
        text = build_calendar(events, "提前15分钟提醒")
        self.assert_folded(text)
        vevents = _children(_parse_ics(text), "VEVENT")
        self.assertEqual(len(vevents), 3)
        for event in vevents:
            alarms = _children(event, "VALARM")
            self.assertEqual(len(alarms), 1)
            alarm = alarms[0]
            self.assertEqual(_value(alarm, "ACTION"), "DISPLAY")
            self.assertEqual(_value(alarm, "TRIGGER"), "-PT15M")
            self.assertTrue(_unescape_text(_value(alarm, "DESCRIPTION")))

    def test_build_calendar_override(self) -> None:
        events = events_from_timetable(_timetable())  # 事件本身不带提醒
        text = build_calendar(events, "覆盖提醒", reminder_minutes=30)
        for event in _children(_parse_ics(text), "VEVENT"):
            alarms = _children(event, "VALARM")
            self.assertEqual(len(alarms), 1)
            self.assertEqual(_value(alarms[0], "TRIGGER"), "-PT30M")
        # 覆盖为 0 时即使事件带提醒也不输出
        text = build_calendar(events, "关闭提醒", reminder_minutes=0)
        for event in _children(_parse_ics(text), "VEVENT"):
            self.assertEqual(_children(event, "VALARM"), [])

    def test_negative_reminder_raises(self) -> None:
        with self.assertRaises(IcsError):
            build_calendar([_simple_event()], "负提醒", reminder_minutes=-5)

    def test_custom_reminder_minutes(self) -> None:
        events = events_from_timetable(_timetable(), reminder_minutes=45)
        text = build_calendar(events, "提前45分钟提醒")
        for event in _children(_parse_ics(text), "VEVENT"):
            alarms = _children(event, "VALARM")
            self.assertEqual(len(alarms), 1)
            self.assertEqual(_value(alarms[0], "TRIGGER"), "-PT45M")

    def test_reminder_over_max_raises(self) -> None:
        with self.assertRaises(IcsError):
            build_calendar(
                [_simple_event()],
                "提醒过大",
                reminder_minutes=MAX_REMINDER_MINUTES + 1,
            )


# ---------------------------------------------------------------------------
# write_ics
# ---------------------------------------------------------------------------


class WriteIcsTest(_IcsAssertMixin):
    """文件写入（UTF-8 / CRLF / 父目录 / 错误路径）。"""

    def setUp(self) -> None:
        self.tmp_dir = _make_temp_dir()
        self.addCleanup(shutil.rmtree, self.tmp_dir, True)
        self.events = events_from_timetable(_timetable(), reminder_minutes=10)

    def test_write_bytes_are_utf8_crlf(self) -> None:
        target = write_ics(self.tmp_dir / "week11.ics", self.events, "课表 第11周")
        self.assertIsInstance(target, Path)
        self.assertTrue(target.exists())
        raw = target.read_bytes()
        self.assertTrue(raw.startswith("BEGIN:VCALENDAR".encode("utf-8")))
        self.assertTrue(raw.endswith(CRLF.encode("utf-8")))
        text = raw.decode("utf-8")
        self.assert_crlf_only(text)
        self.assert_folded(text)
        self.assertEqual(len(_children(_parse_ics(text), "VEVENT")), 3)

    def test_write_creates_parent_dirs(self) -> None:
        target = write_ics(self.tmp_dir / "nested" / "deep" / "kebiao.ics", self.events, "嵌套")
        self.assertTrue(target.exists())

    def test_write_content_matches_build_calendar(self) -> None:
        target = write_ics(self.tmp_dir / "same.ics", self.events, "一致性")
        written = target.read_bytes().decode("utf-8")
        expected = build_calendar(self.events, "一致性")

        def scrub(text: str) -> str:
            return re.sub(r"DTSTAMP:\d{8}T\d{6}Z", "DTSTAMP:X", text)

        self.assertEqual(scrub(written), scrub(expected))

    def test_write_unwritable_path_raises_ics_error(self) -> None:
        with self.assertRaises(IcsError):
            write_ics(self.tmp_dir, self.events, "目录当文件")


# ---------------------------------------------------------------------------
# samples/ 示例文件
# ---------------------------------------------------------------------------


class SampleFilesTest(_IcsAssertMixin):
    """samples/ 下两个示例 ICS 必须存在、合法、UID 唯一。"""

    def _load(self, name: str) -> tuple[str, dict]:
        path = SAMPLES_DIR / name
        self.assertTrue(path.exists(), f"示例文件缺失：{path}")
        text = path.read_bytes().decode("utf-8")
        self.assert_crlf_only(text)
        self.assert_folded(text)
        self.assert_first_last(text)
        return text, _parse_ics(text)

    def test_week11_sample(self) -> None:
        text, calendar = self._load("week11_sample.ics")
        vevents = _children(calendar, "VEVENT")
        self.assertGreaterEqual(len(vevents), 3)
        self.assertLessEqual(len(vevents), 4)
        uids = [_value(event, "UID") for event in vevents]
        self.assertEqual(len(set(uids)), len(uids))
        monday = date(2026, 11, 2)
        for event in vevents:
            start = datetime.strptime(_value(event, "DTSTART"), "%Y%m%dT%H%M%S").date()
            self.assertEqual((start - monday).days // 7, 0)
        self.assertIn("第11周", _unescape_text(_value(calendar, "X-WR-CALNAME")))

    def test_multiweek_sample(self) -> None:
        text, calendar = self._load("multiweek_sample.ics")
        vevents = _children(calendar, "VEVENT")
        self.assertGreaterEqual(len(vevents), 6)
        uids = [_value(event, "UID") for event in vevents]
        self.assertEqual(len(set(uids)), len(uids))
        mondays = set()
        for event in vevents:
            day = datetime.strptime(_value(event, "DTSTART"), "%Y%m%dT%H%M%S").date()
            mondays.add(day - timedelta(days=day.weekday()))
        self.assertGreaterEqual(len(mondays), 2, "多周示例应覆盖至少 2 个教学周")
        self.assertIn("第11-13周", _unescape_text(_value(calendar, "X-WR-CALNAME")))
        # 多周示例演示提醒功能
        self.assertTrue(any(_children(event, "VALARM") for event in vevents))


if __name__ == "__main__":
    unittest.main()
