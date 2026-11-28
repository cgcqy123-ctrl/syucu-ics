"""timetable.py 课表解析单元测试。

全部离线运行：主体基于 ``fixtures/`` 下的真实响应样本，另补充少量构造 HTML
覆盖 SPEC §5.2 的边界情况（非标准单元格、表头乱序、缺周次、单节次等）。
"""

from __future__ import annotations

import html as _html
import re
import unittest
from datetime import date, time
from pathlib import Path

from jwxt_ics.timetable import (
    DAY_LABELS,
    CellNote,
    CourseSlot,
    NotInSemesterError,
    ParseError,
    WeekTimetable,
    extract_week_info,
    monday_of,
    parse_loadkb,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"

WEEK_SCRIPT = (
    '<script>$("#li_showWeek").html('
    '"<span class=\\"main_text main_color\\">第3周</span>/18周");</script>'
)

_HEADER = (
    "<thead><tr><th>周/节次</th>"
    + "".join(f"<th>{label}</th>" for label in DAY_LABELS[1:])
    + "</tr></thead>"
)


def _read_fixture(name: str) -> str:
    """读取 fixtures 下的真实 HTML 样本。"""
    return (FIXTURES / name).read_text(encoding="utf-8")


def _build_page(rows_html: str, *, week_line: str = WEEK_SCRIPT, header_html: str = _HEADER) -> str:
    """拼一个最小课表页面（真实结构：脚本周次 + table#tab1）。"""
    return (
        f"{week_line}"
        f'<table id="tab1" class="table kb_table">{header_html}'
        f"<tbody>{rows_html}</tbody></table>"
    )


def _row(label: str, cells: list[str]) -> str:
    """构造一个 tbody 行：行首节次 td + 7 天 td。"""
    tds = "".join(f"<td>{cell}</td>" for cell in cells)
    return f"<tr><td>{label}</td>{tds}</tr>"


def _empty_cells() -> list[str]:
    """7 个空单元格。"""
    return [""] * 7


def _course_p(
    *,
    name: str,
    location: str = "业精楼A101",
    week: int = 3,
    weekday: str = "星期一",
    periods: str = "[01-02]",
    credit: str = "2",
    attr: str = "必修",
    groups: str | None = None,
    visible: str | None = None,
    include_time: bool = True,
) -> str:
    """构造一个真实结构的 ``<p title="...">`` 课程单元格。"""
    lines = [
        f"课程学分：{credit}",
        f"课程属性：{attr}",
        f"课程名称：{name}",
    ]
    if include_time:
        lines.append(f"上课时间：第{week}周 {weekday} {periods}节")
    lines.append(f"上课地点：{location}")
    if groups:
        lines.append(f"分组名：{groups}")
    title = _html.escape("<br/>".join(lines), quote=True)
    if visible is None:
        visible = f"{name}..</br>{location}"
    return f'<p title="{title}">{visible}</p>'


SIMPLE_LABEL = "一<br/>(01,02小节)<br/>08:30-10:05"


class MondayOfTest(unittest.TestCase):
    """周一边界：周一为一周开始（SPEC §3.2）。"""

    def test_monday_itself_unchanged(self) -> None:
        self.assertEqual(monday_of(date(2026, 11, 2)), date(2026, 11, 2))

    def test_midweek(self) -> None:
        self.assertEqual(monday_of(date(2026, 11, 4)), date(2026, 11, 2))

    def test_sunday_belongs_to_previous_monday(self) -> None:
        self.assertEqual(monday_of(date(2026, 11, 1)), date(2026, 10, 26))

    def test_week11_window(self) -> None:
        monday = monday_of(date(2026, 11, 2))
        self.assertEqual((monday, monday.replace(day=8)), (date(2026, 11, 2), date(2026, 11, 8)))


class Week11FixtureTest(unittest.TestCase):
    """SPEC §5.3：week11 真实样本的期望值。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tt = parse_loadkb(_read_fixture("loadkb_week11_2026-11-02.html"), date(2026, 11, 2))

    def test_week_meta(self) -> None:
        self.assertEqual(self.tt.week_no, 11)
        self.assertEqual(self.tt.total_weeks, 20)
        self.assertEqual(self.tt.monday, date(2026, 11, 2))
        self.assertEqual(self.tt.sunday, date(2026, 11, 8))
        self.assertEqual(self.tt.day_label(1), "星期一")
        self.assertEqual(self.tt.day_label(7), "星期日")

    def test_course_count_is_14(self) -> None:
        # 17 个 <p> 中「机电认知实训」重复 4 次，合并后为 14 门课。
        self.assertEqual(len(self.tt.courses), 14)

    def test_merged_multi_row_course(self) -> None:
        merged = [course for course in self.tt.courses if course.name == "机电认知实训"]
        self.assertEqual(len(merged), 1, "跨 4 个节次行重复出现的课应合并为 1 条")
        course = merged[0]
        self.assertIsInstance(course, CourseSlot)
        self.assertEqual(course.day, 1)
        self.assertEqual(course.periods, (1, 2, 3, 4, 5, 6, 7, 8))
        self.assertEqual(course.start, time(8, 30))
        self.assertEqual(course.end, time(16, 20))
        self.assertEqual(course.location, "机电工程实训中心-五轴加工中心实训区")
        self.assertEqual(course.attr, "必修")
        self.assertEqual(course.credit, "1")
        self.assertEqual(course.groups, "")
        self.assertEqual(course.week_no, 11)

    def test_single_course_fields(self) -> None:
        english = [
            course
            for course in self.tt.courses
            if course.name == "大学英语1(3)（分组08-C）" and course.day == 4
        ]
        self.assertEqual(len(english), 1)
        self.assertEqual(english[0].location, "业精楼C309")
        self.assertEqual(english[0].periods, (1, 2))
        self.assertEqual(english[0].groups, "分组08-C")
        self.assertEqual(english[0].start, time(8, 30))
        self.assertEqual(english[0].end, time(10, 5))

    def test_friday_physics_time(self) -> None:
        physics = [course for course in self.tt.courses if course.name == "物理实验I"]
        self.assertEqual(len(physics), 1)
        self.assertEqual(physics[0].day, 5)
        self.assertEqual(physics[0].location, "科技楼310")
        self.assertEqual(physics[0].start, time(8, 30))
        self.assertEqual(physics[0].end, time(10, 5))

    def test_courses_sorted(self) -> None:
        keys = [(course.day, min(course.periods)) for course in self.tt.courses]
        self.assertEqual(keys, sorted(keys))

    def test_no_duplicate_course(self) -> None:
        keys = [(course.day, course.name, course.location) for course in self.tt.courses]
        self.assertEqual(len(keys), len(set(keys)))

    def test_periods_in_range(self) -> None:
        for course in self.tt.courses:
            self.assertTrue(1 <= course.day <= 7)
            self.assertTrue(course.periods)
            self.assertTrue(all(1 <= period <= 12 for period in course.periods))
            self.assertLessEqual(course.start, course.end)

    def test_no_notes_or_warnings(self) -> None:
        self.assertEqual(self.tt.notes, [])
        self.assertEqual(self.tt.warnings, [])


class Week10FixtureTest(unittest.TestCase):
    """SPEC §5.3：week10 真实样本（20 个 <p>，合并后 ≥14 门课）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.raw = _read_fixture("loadkb_week10_2026-10-26.html")
        cls.tt = parse_loadkb(cls.raw, date(2026, 10, 26))

    def test_week_meta(self) -> None:
        self.assertEqual(self.tt.week_no, 10)
        self.assertEqual(self.tt.total_weeks, 20)

    def test_paragraph_count_in_fixture(self) -> None:
        self.assertEqual(len(re.findall(r"<p\s", self.raw)), 20)

    def test_course_count(self) -> None:
        self.assertGreaterEqual(len(self.tt.courses), 14)
        # 20 个 <p> 中「机电认知实训」重复 4 次 → 17 门课。
        self.assertEqual(len(self.tt.courses), 17)

    def test_merged_course(self) -> None:
        merged = [course for course in self.tt.courses if course.name == "机电认知实训"]
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0].day, 1)
        self.assertEqual(merged[0].periods, (1, 2, 3, 4, 5, 6, 7, 8))
        self.assertEqual(merged[0].start, time(8, 30))
        self.assertEqual(merged[0].end, time(16, 20))
        self.assertEqual(merged[0].location, "业精楼1-3B实验室")
        self.assertEqual(merged[0].week_no, 10)

    def test_no_notes(self) -> None:
        self.assertEqual(self.tt.notes, [])


class Week17FixtureTest(unittest.TestCase):
    """``loadkb_week17_2026-12-21.html``：只有一个 <p>（物理实验）。

    注意：该 fixture 文件名写 week17，但页面 JS 实际返回 ``第18周``、
    课程「上课时间」也写 ``第18周``（2026-12-21 确实是第 11 周后的第 7 周，
    即第 18 周）。解析器按页面真实数据返回 week_no=18；已在任务报告中
    向 Lead 指出 SPEC §5.3 表格里 ``week_no=17`` 的口径问题。
    """

    @classmethod
    def setUpClass(cls) -> None:
        cls.tt = parse_loadkb(_read_fixture("loadkb_week17_2026-12-21.html"), date(2026, 12, 21))

    def test_week_meta(self) -> None:
        self.assertEqual(self.tt.week_no, 18)
        self.assertEqual(self.tt.total_weeks, 20)

    def test_single_physics_course(self) -> None:
        self.assertEqual(len(self.tt.courses), 1)
        course = self.tt.courses[0]
        self.assertEqual(course.name, "物理实验I")
        self.assertEqual(course.location, "科技楼308")
        self.assertEqual(course.day, 4)
        self.assertEqual(course.periods, (1, 2))
        self.assertEqual(course.start, time(8, 30))
        self.assertEqual(course.end, time(10, 5))


class FixtureErrorTest(unittest.TestCase):
    """非教学周 / 登录页 fixture 的错误类型。"""

    def test_out_of_semester_fixture(self) -> None:
        html = _read_fixture("loadkb_out_of_semester_2027-01-15.html")
        with self.assertRaises(NotInSemesterError) as ctx:
            parse_loadkb(html, date(2027, 1, 11))
        self.assertEqual(str(ctx.exception), "当前日期不在教学周历内")
        self.assertIsInstance(ctx.exception, ParseError)

    def test_login_page_fixture_raises_parse_error(self) -> None:
        html = _read_fixture("loadkb_login_page_invalid.html")
        with self.assertRaises(ParseError) as ctx:
            parse_loadkb(html, date(2026, 11, 2))
        self.assertNotIsInstance(
            ctx.exception, NotInSemesterError, "登录页应判 ParseError，而不是非教学周"
        )

    def test_empty_html(self) -> None:
        with self.assertRaises(ParseError):
            parse_loadkb("", date(2026, 11, 2))

    def test_no_tab1_but_has_week_info(self) -> None:
        # 先判 tab1（ParseError 优先），不能误判为 NotInSemesterError。
        html = '<script>第3周</span>/18周</script><table id="other"></table>'
        with self.assertRaises(ParseError) as ctx:
            parse_loadkb(html, date(2026, 11, 2))
        self.assertNotIsInstance(ctx.exception, NotInSemesterError)


class SyntheticHtmlTest(unittest.TestCase):
    """构造 HTML 覆盖 SPEC §5.2 的边界情况。"""

    def test_nonstandard_cell_becomes_note(self) -> None:
        cells = _empty_cells()
        cells[0] = "考试"
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, cells)), date(2026, 11, 2))
        self.assertEqual(tt.courses, [])
        self.assertEqual(len(tt.notes), 1)
        note = tt.notes[0]
        self.assertIsInstance(note, CellNote)
        self.assertEqual(note.day, 1)
        self.assertEqual(note.periods, (1, 2))
        self.assertEqual(note.text, "考试")

    def test_weekday_mismatch_uses_header_day_and_warns(self) -> None:
        cells = _empty_cells()
        # 单元格在「星期一」列，但 title 的上课时间写星期二 → 以表头为准。
        cells[0] = _course_p(name="跨天测试课", weekday="星期二")
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, cells)), date(2026, 11, 2))
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.courses[0].day, 1)
        self.assertTrue(any("星期二" in warning and "不一致" in warning for warning in tt.warnings))

    def test_single_period_row(self) -> None:
        cells = _empty_cells()
        cells[0] = _course_p(name="单节课", periods="[01]")
        label = "一<br/>(01小节)<br/>08:30-10:05"
        tt = parse_loadkb(_build_page(_row(label, cells)), date(2026, 11, 2))
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.courses[0].periods, (1,))
        self.assertEqual(tt.courses[0].start, time(8, 30))
        self.assertEqual(tt.courses[0].end, time(10, 5))

    def test_multiple_paragraphs_in_one_cell(self) -> None:
        cells = _empty_cells()
        cells[0] = _course_p(name="课程甲") + _course_p(name="课程乙", location="业精楼B202")
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, cells)), date(2026, 11, 2))
        names = {course.name for course in tt.courses}
        self.assertEqual(names, {"课程甲", "课程乙"})
        self.assertTrue(all(course.day == 1 for course in tt.courses))

    def test_title_html_entities_are_unescaped(self) -> None:
        cells = _empty_cells()
        cells[0] = _course_p(name="算法&设计", location="求真楼<A>101")
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, cells)), date(2026, 11, 2))
        self.assertEqual(tt.courses[0].name, "算法&设计")
        self.assertEqual(tt.courses[0].location, "求真楼<A>101")

    def test_visible_text_fallback_without_title(self) -> None:
        cells = _empty_cells()
        cells[0] = "<p>数据库原理..</br>业精楼A101</p>"
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, cells)), date(2026, 11, 2))
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.courses[0].name, "数据库原理")
        self.assertEqual(tt.courses[0].location, "业精楼A101")
        self.assertEqual(tt.courses[0].periods, (1, 2))

    def test_header_day_mapping_not_assumed(self) -> None:
        # 表头把星期二放在第一数据列、星期一放第二列：day 必须按表头文本映射。
        header = (
            "<thead><tr><th>周/节次</th>"
            + "".join(
                f"<th>{label}</th>"
                for label in ("星期二", "星期一", "星期三", "星期四", "星期五", "星期六", "星期日")
            )
            + "</tr></thead>"
        )
        cells = _empty_cells()
        cells[0] = _course_p(name="表头映射课", weekday="星期一")
        tt = parse_loadkb(
            _build_page(_row(SIMPLE_LABEL, cells), header_html=header), date(2026, 11, 2)
        )
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.courses[0].day, 2)
        self.assertTrue(any("不一致" in warning for warning in tt.warnings))

    def test_row_without_time_uses_default_period_times(self) -> None:
        cells = _empty_cells()
        cells[0] = _course_p(name="缺时间行课")
        tt = parse_loadkb(_build_page(_row("一<br/>(01,02小节)", cells)), date(2026, 11, 2))
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.courses[0].start, time(8, 30))
        self.assertEqual(tt.courses[0].end, time(10, 5))
        self.assertTrue(any("默认节次时间" in warning for warning in tt.warnings))

    def test_course_without_time_text_uses_row_periods(self) -> None:
        cells = _empty_cells()
        cells[0] = _course_p(name="无上课时间字段的课", include_time=False)
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, cells)), date(2026, 11, 2))
        self.assertEqual(len(tt.courses), 1)
        self.assertEqual(tt.courses[0].periods, (1, 2))
        self.assertEqual(tt.courses[0].start, time(8, 30))
        self.assertEqual(tt.courses[0].end, time(10, 5))

    def test_empty_cell_creates_no_note(self) -> None:
        tt = parse_loadkb(_build_page(_row(SIMPLE_LABEL, _empty_cells())), date(2026, 11, 2))
        self.assertEqual(tt.courses, [])
        self.assertEqual(tt.notes, [])

    def test_missing_week_info_raises_not_in_semester(self) -> None:
        html = '<table id="tab1"><tbody></tbody></table>'
        with self.assertRaises(NotInSemesterError):
            parse_loadkb(html, date(2026, 11, 2))

    def test_monday_parameter_normalized(self) -> None:
        tt = parse_loadkb(
            _build_page(_row(SIMPLE_LABEL, _empty_cells())), date(2026, 11, 4)
        )
        self.assertEqual(tt.monday, date(2026, 11, 2))

    def test_week_meta_from_script(self) -> None:
        tt = parse_loadkb(_build_page(""), date(2026, 11, 2))
        self.assertEqual((tt.week_no, tt.total_weeks), (3, 18))
        self.assertIsInstance(tt, WeekTimetable)


class WeekRegexTest(unittest.TestCase):
    """周次提取对主页 HTML / 课表 JS 两种写法都成立。"""

    def test_plain_html(self) -> None:
        self.assertEqual(
            extract_week_info('<span class="main_text main_color">第11周</span>/20周'),
            (11, 20),
        )

    def test_js_escaped(self) -> None:
        raw = '$("#li_showWeek").html("<span class=\\"main_text main_color\\">第12周</span>/20周");'
        self.assertEqual(extract_week_info(raw), (12, 20))

    def test_tolerates_spaces(self) -> None:
        self.assertEqual(extract_week_info("第 5 周</span> / 16 周"), (5, 16))

    def test_missing_returns_none(self) -> None:
        self.assertIsNone(extract_week_info("当前日期不在教学周历内"))


if __name__ == "__main__":
    unittest.main()
