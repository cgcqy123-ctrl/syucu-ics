"""exam.py 单元测试：考试查询页解析、考试列表解析与 ICS 事件生成。"""

from __future__ import annotations

import unittest
from datetime import date, datetime, time

from jwxt_ics.exam import (
    ExamParseError,
    ExamSchedule,
    ExamSlot,
    events_from_exams,
    parse_exam_list,
    parse_exam_query,
)
from jwxt_ics.ics import build_calendar

QUERY_HTML = """
<html><body>
<form id="ksapQueryForm">
  <input type="hidden" id="sxxnxq" name="sxxnxq" value="2026-2027-1"/>
  <input type="hidden" id="dqxnxq" name="dqxnxq" value="2026-2027-1"/>
  <input type="hidden" id="ckbz" name="ckbz" value="1"/>
  <select id="xnxqid" name="xnxqid">
    <option value="2026-2027-2">2027年春季学期</option>
    <option selected value="2026-2027-1">2026年秋季学期</option>
    <option value="2025-2026-2">2026年春季学期</option>
  </select>
  <select id="xqlb" name="xqlb">
    <option value="">---请选择---</option>
    <option value="1">期初</option>
    <option value="2">期中</option>
    <option value="3">期末</option>
  </select>
</form>
</body></html>
"""

LIST_HTML = """
<html><body>
<table id="dataList">
  <tr>
    <th>序号</th><th>校区</th><th>考场校区</th><th>考试场次</th>
    <th>课程编号</th><th>课程名称</th><th>授课教师</th><th>考试时间</th>
    <th>考场</th><th>座位号</th><th>准考证号</th><th>备注</th><th>操作</th>
  </tr>
  <tr>
    <td>1</td><td>主校区</td><td>主校区</td><td>第一场</td>
    <td>10302001</td><td>工程热力学</td><td>沈琳</td>
    <td>2026-12-17 17:00~18:30</td><td>业精楼B406</td>
    <td>07</td><td>2026001</td><td>闭卷</td><td><a href="#">备注</a></td>
  </tr>
  <tr>
    <td>2</td><td>主校区</td><td>主校区</td><td>25级大学外语考试</td>
    <td>10901003</td><td>大学英语1(3)</td><td>王郁文</td>
    <td>2027-01-06 09:30~11:30</td><td>思成楼402</td>
    <td></td><td></td><td></td><td><a href="#">备注</a></td>
  </tr>
  <tr>
    <td>3</td><td>主校区</td><td>主校区</td><td>待定</td>
    <td>99999999</td><td>时间待定课程</td><td>某教师</td>
    <td>时间另行通知</td><td>待定</td>
    <td></td><td></td><td></td><td><a href="#">备注</a></td>
  </tr>
</table>
</body></html>
"""

EMPTY_HTML = """
<html><body><table id="dataList">
  <tr><th>序号</th><th>课程名称</th><th>考试时间</th></tr>
  <tr><td colspan="3">未查询到数据</td></tr>
</table></body></html>
"""


def make_schedule() -> ExamSchedule:
    return ExamSchedule(
        semester="2026-2027-1",
        semester_name="2026年秋季学期",
        exam_type="3",
        exam_type_name="期末",
        exams=[
            ExamSlot(
                name="工程热力学",
                exam_date=date(2026, 12, 17),
                start=time(17, 0),
                end=time(18, 30),
                location="业精楼B406",
                course_code="10302001",
                teacher="沈琳",
                session="第一场",
                seat_no="07",
                ticket_no="2026001",
                note="闭卷",
            ),
            ExamSlot(
                name="大学英语1(3)",
                exam_date=date(2027, 1, 6),
                start=time(9, 30),
                end=time(11, 30),
                location="思成楼402",
                course_code="10901003",
                teacher="王郁文",
            ),
        ],
    )


class ExamQueryTest(unittest.TestCase):
    def test_parse_query_options(self) -> None:
        options = parse_exam_query(QUERY_HTML)
        self.assertEqual(options.selected_semester, "2026-2027-1")
        self.assertEqual(
            options.semesters,
            [
                ("2026-2027-2", "2027年春季学期"),
                ("2026-2027-1", "2026年秋季学期"),
                ("2025-2026-2", "2026年春季学期"),
            ],
        )
        self.assertEqual(
            options.exam_types,
            [("1", "期初"), ("2", "期中"), ("3", "期末")],
        )
        self.assertEqual(
            options.hidden,
            {"sxxnxq": "2026-2027-1", "dqxnxq": "2026-2027-1", "ckbz": "1"},
        )

    def test_missing_select_raises(self) -> None:
        with self.assertRaises(ExamParseError):
            parse_exam_query("<html><body>no form</body></html>")

    def test_empty_html_raises(self) -> None:
        with self.assertRaises(ExamParseError):
            parse_exam_query("   ")


class ExamListTest(unittest.TestCase):
    def test_parse_list(self) -> None:
        schedule = parse_exam_list(
            LIST_HTML,
            semester="2026-2027-1",
            semester_name="2026年秋季学期",
            exam_type="3",
            exam_type_name="期末",
        )
        self.assertEqual(schedule.semester, "2026-2027-1")
        self.assertEqual(schedule.semester_name, "2026年秋季学期")
        self.assertEqual(schedule.exam_type_name, "期末")
        self.assertEqual(len(schedule.exams), 2)
        self.assertEqual(len(schedule.warnings), 1)
        first = schedule.exams[0]
        self.assertEqual(first.name, "工程热力学")
        self.assertEqual(first.course_code, "10302001")
        self.assertEqual(first.teacher, "沈琳")
        self.assertEqual(first.session, "第一场")
        self.assertEqual(first.location, "业精楼B406")
        self.assertEqual(first.campus, "主校区")
        self.assertEqual(first.exam_campus, "主校区")
        self.assertEqual(first.seat_no, "07")
        self.assertEqual(first.ticket_no, "2026001")
        self.assertEqual(first.note, "闭卷")
        self.assertEqual(first.exam_date, date(2026, 12, 17))
        self.assertEqual(first.start, time(17, 0))
        self.assertEqual(first.end, time(18, 30))
        second = schedule.exams[1]
        self.assertEqual(second.name, "大学英语1(3)")
        self.assertEqual(second.exam_date, date(2027, 1, 6))
        self.assertEqual(second.start, time(9, 30))
        self.assertEqual(second.end, time(11, 30))
        self.assertIn("时间待定课程", schedule.warnings[0])

    def test_empty_list(self) -> None:
        schedule = parse_exam_list(EMPTY_HTML)
        self.assertEqual(schedule.exams, [])
        self.assertEqual(schedule.warnings, [])

    def test_duplicate_rows_are_ignored(self) -> None:
        first_row = LIST_HTML[LIST_HTML.index("  <tr>", LIST_HTML.index("</th>") + 5) :]
        first_row = first_row[: first_row.index("  </tr>") + len("  </tr>")]
        duplicate_html = LIST_HTML.replace("</table>", first_row + "\n</table>")
        schedule = parse_exam_list(duplicate_html)
        self.assertEqual(len(schedule.exams), 2)
        self.assertTrue(any("重复的考试安排" in item for item in schedule.warnings))

    def test_missing_table_raises(self) -> None:
        with self.assertRaises(ExamParseError):
            parse_exam_list("<html><body>没有表格</body></html>")

    def test_missing_headers_raises(self) -> None:
        with self.assertRaises(ExamParseError):
            parse_exam_list('<table id="dataList"><tr><th>序号</th></tr></table>')


class ExamEventsTest(unittest.TestCase):
    def test_events_from_exams(self) -> None:
        schedule = make_schedule()
        events = events_from_exams(schedule, reminder_minutes=15)
        self.assertEqual(len(events), 2)
        first = events[0]
        self.assertEqual(first.summary, "【考试】工程热力学")
        self.assertEqual(first.location, "业精楼B406")
        self.assertEqual(first.uid, events_from_exams(schedule)[0].uid)
        self.assertNotEqual(events[0].uid, events[1].uid)
        self.assertEqual(
            first.dtstart,
            datetime(2026, 12, 17, 17, 0, tzinfo=first.dtstart.tzinfo),
        )
        self.assertEqual(
            first.dtend,
            datetime(2026, 12, 17, 18, 30, tzinfo=first.dtstart.tzinfo),
        )
        offset = first.dtstart.utcoffset()
        self.assertIsNotNone(offset)
        self.assertEqual(offset.total_seconds(), 8 * 3600)
        self.assertIn("课程编号：10302001", first.description)
        self.assertIn("授课教师：沈琳", first.description)
        self.assertIn("考试场次：第一场", first.description)
        self.assertIn("座位号：07", first.description)
        self.assertIn("准考证号：2026001", first.description)
        self.assertIn("备注：闭卷", first.description)
        self.assertEqual(first.reminder_minutes, 15)
        self.assertEqual(first.alarm_description, "考试提醒")

    def test_build_calendar_with_exams(self) -> None:
        ics = build_calendar(events_from_exams(make_schedule(), reminder_minutes=15), "考试安排")
        self.assertEqual(ics.count("BEGIN:VEVENT"), 2)
        self.assertIn("SUMMARY:【考试】工程热力学", ics)
        self.assertIn("TRIGGER:-PT15M", ics)
        self.assertIn("DESCRIPTION:考试提醒", ics)
        self.assertIn("X-WR-CALNAME:考试安排", ics)
        without_alarm = build_calendar(events_from_exams(make_schedule()), "考试安排")
        self.assertNotIn("BEGIN:VALARM", without_alarm)


if __name__ == "__main__":
    unittest.main()
