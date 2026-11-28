"""生成 samples/ 下的示例 ICS 文件（自造 WeekTimetable，不联网、不需要真实 cookie）。

用法（项目根目录）：``python samples/generate_samples.py``

生成：
- ``samples/week11_sample.ics``：第 11 周（2026-11-02~11-08）4 门课，无提醒，
  供 README 演示与 QA 校验；
- ``samples/multiweek_sample.ics``：第 11~13 周合并，带提前 10 分钟提醒，
  用于验证多周合并时 UID 跨周唯一。
"""

from __future__ import annotations

import sys
from dataclasses import replace
from datetime import date, time
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from jwxt_ics.ics import events_from_timetable, write_ics  # noqa: E402
from jwxt_ics.timetable import CourseSlot, WeekTimetable  # noqa: E402

SAMPLES_DIR = Path(__file__).resolve().parent


def _slot(
    name: str,
    location: str,
    day: int,
    periods: tuple[int, ...],
    start: tuple[int, int],
    end: tuple[int, int],
    *,
    attr: str = "必修",
    credit: str = "",
    groups: str = "",
) -> CourseSlot:
    """构造一条 CourseSlot；week_no 先填 0，由 ``_timetable`` 统一替换为实际周次。"""
    return CourseSlot(
        name=name,
        location=location,
        day=day,
        periods=periods,
        start=time(*start),
        end=time(*end),
        week_no=0,
        attr=attr,
        credit=credit,
        groups=groups,
    )


def _timetable(week_no: int, monday: date, slots: list[CourseSlot]) -> WeekTimetable:
    """组装 WeekTimetable，并把每条 CourseSlot 的 week_no 同步为实际周次。"""
    return WeekTimetable(
        week_no=week_no,
        total_weeks=20,
        monday=monday,
        courses=[replace(slot, week_no=week_no) for slot in slots],
    )


def _week11_timetable() -> WeekTimetable:
    return _timetable(
        11,
        date(2026, 11, 2),
        [
            _slot(
                "机电认知实训",
                "机电工程实训中心-五轴加工中心实训区",
                1,
                (1, 2, 3, 4, 5, 6, 7, 8),
                (8, 30),
                (16, 20),
                credit="1",
            ),
            _slot(
                "创业基础",
                "业精楼B406",
                3,
                (5, 6),
                (13, 30),
                (15, 5),
                attr="任选",
                credit="1",
            ),
            _slot(
                "大学英语1(3)（分组08-C）",
                "业精楼C309",
                4,
                (3, 4),
                (10, 25),
                (12, 0),
                credit="2",
                groups="08-C",
            ),
            _slot("物理实验I", "科技楼310", 5, (1, 2), (8, 30), (10, 5), credit="1"),
        ],
    )


def _multiweek_timetables() -> list[WeekTimetable]:
    """第 11~13 周，课程安排略有差异。"""
    week11 = _week11_timetable()
    week12 = _timetable(
        12,
        date(2026, 11, 9),
        [
            _slot("机械原理", "业精楼B405", 2, (1, 2), (8, 30), (10, 5), credit="3"),
            _slot(
                "大学英语1(3)（分组08-C）",
                "业精楼C309",
                4,
                (3, 4),
                (10, 25),
                (12, 0),
                credit="2",
                groups="08-C",
            ),
            _slot("物理实验I", "科技楼310", 5, (3, 4), (10, 25), (12, 0), credit="1"),
        ],
    )
    week13 = _timetable(
        13,
        date(2026, 11, 16),
        [
            _slot(
                "机电认知实训",
                "机电工程实训中心-五轴加工中心实训区",
                1,
                (1, 2, 3, 4, 5, 6, 7, 8),
                (8, 30),
                (16, 20),
                credit="1",
            ),
            _slot("电工与电子技术", "业精楼中502", 3, (1, 2), (8, 30), (10, 5), credit="2"),
            _slot(
                "马克思主义基本原理",
                "业精楼A403",
                5,
                (5, 6),
                (13, 30),
                (15, 5),
                credit="3",
            ),
        ],
    )
    return [week11, week12, week13]


def main() -> int:
    """生成两个示例 ICS 并打印摘要。"""
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)

    week11_path = write_ics(
        SAMPLES_DIR / "week11_sample.ics",
        events_from_timetable(_week11_timetable()),
        "课表 第11周 (2026-11-02~11-08)",
    )
    print(f"已生成 {week11_path}（4 门课，第11周）")

    multiweek_events = []
    for timetable in _multiweek_timetables():
        multiweek_events.extend(events_from_timetable(timetable, reminder_minutes=10))
    multiweek_path = write_ics(
        SAMPLES_DIR / "multiweek_sample.ics",
        multiweek_events,
        "课表 第11-13周",
    )
    print(f"已生成 {multiweek_path}（{len(multiweek_events)} 个事件，第11-13周，提前10分钟提醒）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
