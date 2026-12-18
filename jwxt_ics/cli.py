"""命令行入口。

用法：
    python -m jwxt_ics                     # 启动 Windows 原生窗口（源码运行）
    python -m jwxt_ics serve [--port 8765] [--no-browser] [--browser]
    python -m jwxt_ics export [--date YYYY-MM-DD] [--future N] [--reminder MIN] [--out FILE] [--cookie "..."]
    python -m jwxt_ics export --exams       # 周课表与考试安排合并导出
    python -m jwxt_ics exams [--semester ...] [--reminder MIN]  # 仅导出考试安排 ICS
    python -m jwxt_ics login [--timeout 300]
    python -m jwxt_ics check
"""

from __future__ import annotations

import argparse
import sys
import ctypes
import os
import threading
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from . import __version__
from .config import (
    CST,
    DEFAULT_BASE_URL,
    DEFAULT_LOGIN_URL,
    DEFAULT_SJMS_VALUE,
    DEFAULT_TARGET_COOKIE,
    data_dir,
    is_frozen,
    load_config,
    mask_cookie,
    normalize_cookie,
    normalize_reminder_minutes,
    MAX_REMINDER_MINUTES,
    save_config,
    schedule_data_cleanup,
)
from .ics import build_calendar, events_from_timetable, write_ics
from .exam import events_from_exams
from .netclient import AuthError, JwxtClient, NetworkError, NotInSemesterError
from .timetable import WeekTimetable, monday_of
from .updater import UpdateError, check_update, current_version, download_update, apply_update


def _today() -> date:
    return datetime.now(tz=CST).date()


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="syucu-ics",
        description="沈阳城市建设学院教务系统本周课表 → ICS 日历文件工具",
    )
    parser.add_argument("--version", action="version", version=f"syucu-ics {__version__}")
    sub = parser.add_subparsers(dest="command")

    p_serve = sub.add_parser("serve", help="启动本地网页服务（默认）")
    p_serve.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765）")
    p_serve.add_argument("--no-browser", action="store_true", help="不打开窗口；仅启动本地服务（无窗口模式）")
    p_serve.add_argument("--browser", action="store_true", help="改用系统默认浏览器打开（兼容旧行为）")

    p_export = sub.add_parser("export", help="导出 ICS 文件")
    p_export.add_argument("--date", default=None, help="目标周内任意日期，默认今天（YYYY-MM-DD）")
    p_export.add_argument("--future", type=int, default=0, help="额外导出未来 N 周（默认 0，仅本周）")
    p_export.add_argument("--out", default=None, help="输出 ics 路径")
    p_export.add_argument("--cookie", default=None, help="临时指定 cookie（不写入配置文件）")
    p_export.add_argument("--exams", action="store_true", help="同时导出当前学期考试安排")
    p_export.add_argument(
        "--reminder",
        type=int,
        default=None,
        help="提前提醒分钟数（0=不提醒；默认读取配置，初始 15）",
    )

    p_exams = sub.add_parser("exams", help="查询考试安排并导出 ICS")
    p_exams.add_argument("--semester", default=None, help="学年学期（如 2026-2027-1），默认当前学期")
    p_exams.add_argument(
        "--type", dest="exam_type", default="", help="考试类型：1=期初 2=期中 3=期末，默认全部"
    )
    p_exams.add_argument("--out", default=None, help="输出 ics 路径")
    p_exams.add_argument("--cookie", default=None, help="临时指定 cookie（不写入配置文件）")
    p_exams.add_argument(
        "--reminder",
        type=int,
        default=None,
        help="提前提醒分钟数（0=不提醒；默认读取配置，初始 15）",
    )

    p_login = sub.add_parser("login", help="打开登录窗口，登录后按回车手动获取并保存 cookie")
    p_login.add_argument("--timeout", type=float, default=300.0, help="等待登录窗口就绪的超时秒数（默认 300）")

    sub.add_parser("check", help="检查当前 cookie 并打印本周概况")

    p_update = sub.add_parser("update", help="检查 CNB Release 更新")
    p_update.add_argument("--download", action="store_true", help="发现新版本时下载到本地（退出后自动安装）")
    return parser


def _make_client(cookie: str, *, base_url: str | None = None, sjms: str | None = None) -> JwxtClient:
    return JwxtClient(cookie, base_url=base_url or DEFAULT_BASE_URL, sjms_value=sjms or DEFAULT_SJMS_VALUE)


def _print_error(message: str) -> None:
    print(f"[错误] {message}", file=sys.stderr)


def _resolve_reminder_minutes(value: int | None, cfg: dict[str, object]) -> int:
    """解析命令行 ``--reminder``；未指定时读取配置，非法范围抛 ValueError。"""
    if value is None:
        return normalize_reminder_minutes(cfg.get("reminder_minutes"))
    if not 0 <= value <= MAX_REMINDER_MINUTES:
        raise ValueError(f"--reminder 取值应在 0~{MAX_REMINDER_MINUTES} 之间（0=不提醒）")
    return value


def _cmd_serve(args: argparse.Namespace) -> int:
    from .server import serve

    try:
        server, port = serve(port=args.port, open_browser=False)
    except OSError as exc:
        _print_error(f"无法启动本地服务：{exc}")
        return 1
    url = f"http://127.0.0.1:{port}/"
    print(f"[OK] 本地服务已启动：{url}")
    if args.no_browser:
        print("     无窗口模式；请手动访问上述地址。按 Ctrl+C 停止服务。")
    else:
        print("     正在打开原生窗口；关闭窗口即可退出程序。")
    worker = threading.Thread(target=server.serve_forever, name="jwxt-http", daemon=True)
    worker.start()
    try:
        if args.no_browser:
            try:
                while worker.is_alive():
                    worker.join(timeout=0.5)
            except KeyboardInterrupt:
                print("\n正在停止服务…")
        elif args.browser:
            import webbrowser

            webbrowser.open(url)
            print("     已在系统浏览器打开；按 Ctrl+C 停止服务。")
            try:
                while worker.is_alive():
                    worker.join(timeout=0.5)
            except KeyboardInterrupt:
                print("\n正在停止服务…")
        else:
            from .desktop import open_desktop_window

            try:
                open_desktop_window(url)
            except KeyboardInterrupt:
                pass
            except Exception as exc:  # noqa: BLE001 - 窗口失败时回退到浏览器
                _print_error(f"原生窗口启动失败，已回退到系统浏览器：{exc}")
                import webbrowser

                webbrowser.open(url)
                try:
                    while worker.is_alive():
                        worker.join(timeout=0.5)
                except KeyboardInterrupt:
                    pass
    finally:
        server.shutdown()
        server.server_close()
        if is_frozen() and not args.no_browser:
            schedule_data_cleanup()
        if os.name == "nt":
            try:
                ctypes.windll.kernel32.FreeConsole()
            except Exception:
                pass
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    config = load_config()
    cookie = config.get("cookie") or ""
    if not cookie:
        _print_error("尚未配置 Cookie。请先运行 `python -m jwxt_ics login` 扫码获取，或运行 `python -m jwxt_ics serve` 在网页中粘贴。")
        return 1
    print(f"当前 Cookie：{mask_cookie(cookie)}")
    client = _make_client(cookie, base_url=config.get("base_url"), sjms=config.get("sjms_value"))
    try:
        info = client.fetch_home_info()
        tt = client.fetch_week(_today())
    except AuthError as exc:
        _print_error(f"Cookie 已失效：{exc}")
        return 1
    except NotInSemesterError as exc:
        _print_error(f"当前日期不在教学周历内：{exc}")
        return 1
    except NetworkError as exc:
        _print_error(f"网络请求失败：{exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - 兜底给用户可读提示
        _print_error(f"检查失败：{exc}")
        return 1
    print(f"学生：{info.student_name or '(未知)'}  学号：{info.student_id or '(未知)'}")
    if info.college or info.major:
        print(f"学院/专业：{info.college or '-'} / {info.major or '-'}")
    print(f"当前：第{tt.week_no}周 / 共{tt.total_weeks}周（{tt.monday} ~ {tt.sunday}）")
    print(f"本周课程：{len(tt.courses)} 门（合并节次后）")
    for course in tt.courses:
        periods = ", ".join(str(p) for p in course.periods)
        print(f"  {tt.day_label(course.day)} 第{periods}节 {course.start:%H:%M}-{course.end:%H:%M}  {course.name}  @{course.location}")
    return 0


def _cmd_login(args: argparse.Namespace) -> int:
    """打开登录窗口，用户完成登录后按回车**手动**读取 Cookie 并保存。"""
    from .qrlogin import QrLoginError, QrLoginSession

    cfg = load_config()
    base_url = cfg.get("base_url") or DEFAULT_BASE_URL
    session = QrLoginSession(
        login_url=cfg.get("login_url") or DEFAULT_LOGIN_URL,
        target_cookie_name=DEFAULT_TARGET_COOKIE,
        auto_capture=False,
    )
    print("[提示] 正在启动浏览器并打开 VPN 登录页…")
    try:
        session.start()
    except QrLoginError as exc:
        _print_error(str(exc))
        return 1

    print("[提示] 请在弹出的浏览器窗口中用手机扫码（今日校园/企业微信）或账号密码登录。")
    print(f"[提示] 最长等待 {int(args.timeout)} 秒；登录完成后按回车键才会读取 Cookie。")
    deadline = time.monotonic() + max(args.timeout, 30.0)
    last_state = ""
    try:
        while time.monotonic() < deadline:
            status = session.status()
            state = str(status.get("state", ""))
            if state != last_state:
                last_state = state
                print(f"[状态] {state} {(status.get('message') or '').strip()}".rstrip())
            if state == "waiting_scan":
                break
            if state in ("error", "cancelled"):
                _print_error(status.get("message") or "扫码登录失败")
                return 1
            time.sleep(0.5)
        else:
            _print_error("等待登录超时。请重试，或在网页界面手动粘贴 Cookie。")
            return 1

        print("[提示] 登录完成后按回车键获取 Cookie（Ctrl+C 取消）…")
        try:
            input()
        except EOFError:
            pass

        try:
            cookie = session.capture_cookie()
        except QrLoginError as exc:
            _print_error(f"获取 Cookie 失败：{exc}")
            return 1
        try:
            cookie = normalize_cookie(cookie)
        except ValueError as exc:
            _print_error(f"读取到的 Cookie 格式不正确：{exc}")
            return 1

        # 校验 Cookie 并补充学生信息（网络失败则直接报告）
        patch: dict[str, object] = {"cookie": cookie}
        try:
            client = _make_client(cookie, base_url=base_url, sjms=cfg.get("sjms_value"))
            info = client.fetch_home_info()
            patch["student"] = {
                "name": info.student_name,
                "id": info.student_id,
                "college": info.college,
                "major": info.major,
            }
            try:
                tt = client.fetch_week(monday_of(_today()))
                patch["week"] = tt.week_no
                patch["total_weeks"] = tt.total_weeks
            except NotInSemesterError:
                pass
        except AuthError as exc:
            _print_error(f"Cookie 校验失败（可能尚未完成登录）：{exc}")
            return 1
        except NetworkError as exc:
            _print_error(f"网络请求失败：{exc}")
            return 1

        save_config(patch)
        session.complete(cookie)
        print("[OK] 已获取并保存 Cookie。可以运行 `python -m jwxt_ics check` 或 `export` 了。")
        return 0
    finally:
        if session.status().get("state") in ("starting", "waiting_scan"):
            session.cancel()
        session.join(timeout=3.0)


def _cmd_export(args: argparse.Namespace) -> int:
    config = load_config()
    cookie = args.cookie or config.get("cookie") or ""
    if not cookie:
        _print_error("尚未配置 Cookie。请先运行 `python -m jwxt_ics login` 扫码获取，或手动粘贴到网页界面。")
        return 1
    try:
        cookie = normalize_cookie(cookie)
    except ValueError as exc:
        _print_error(str(exc))
        return 1
    if not 0 <= args.future <= 20:
        _print_error("--future 取值应在 0~20 之间")
        return 1
    try:
        reminder = _resolve_reminder_minutes(args.reminder, config)
    except ValueError as exc:
        _print_error(str(exc))
        return 1

    try:
        target = date.fromisoformat(args.date) if args.date else _today()
    except ValueError:
        _print_error(f"日期格式错误：{args.date!r}，应为 YYYY-MM-DD（例如 2026-11-04）")
        return 1
    monday = monday_of(target)
    client = _make_client(cookie, base_url=config.get("base_url"), sjms=config.get("sjms_value"))

    weeks: list[WeekTimetable] = []
    warnings: list[str] = []
    exam_schedule = None
    try:
        for index in range(args.future + 1):
            rq = monday + timedelta(days=7 * index)
            try:
                weeks.append(client.fetch_week(rq))
            except NotInSemesterError as exc:
                if index == 0:
                    raise
                warnings.append(f"第 {index + 1} 周跳过：{exc}")
                break
        if args.exams:
            exam_schedule = client.fetch_exam_schedule()
    except AuthError as exc:
        _print_error(f"Cookie 已失效，请重新获取：{exc}")
        return 1
    except NotInSemesterError as exc:
        _print_error(f"目标日期不在教学周历内：{exc}")
        return 1
    except NetworkError as exc:
        _print_error(f"网络请求失败：{exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - 兜底提示
        _print_error(f"获取课表失败：{exc}")
        return 1

    events = []
    for timetable in weeks:
        events.extend(events_from_timetable(timetable, reminder_minutes=reminder))
    if exam_schedule is not None:
        events.extend(events_from_exams(exam_schedule, reminder_minutes=reminder))
    if not events:
        _print_error("本周没有可导出的课程（可能为假期或课表为空）。")
        return 1

    if len(weeks) > 1:
        calendar_name = f"课表 第{weeks[0].week_no}-{weeks[-1].week_no}周"
        file_name = f"课表_第{weeks[0].week_no}-{weeks[-1].week_no}周_{weeks[0].monday}.ics"
    else:
        first = weeks[0]
        calendar_name = f"课表 第{first.week_no}周 ({first.monday}~{first.sunday})"
        file_name = f"课表_第{first.week_no}周_{first.monday}.ics"

    if exam_schedule is not None and exam_schedule.exams:
        calendar_name += " + 考试安排"
        if file_name.endswith(".ics"):
            file_name = file_name[:-4] + "_含考试.ics"

    out_path = Path(args.out) if args.out else data_dir() / "exports" / file_name
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        written = write_ics(out_path, events, calendar_name)
    except Exception as exc:  # noqa: BLE001
        _print_error(f"写入 ICS 失败：{exc}")
        return 1

    for warning in warnings:
        print(f"[警告] {warning}")
    first_week = weeks[0]
    print(f"[OK] 已生成：{written}")
    print(f"     周次：第{first_week.week_no}周 / 共{first_week.total_weeks}周（{first_week.monday} ~ {first_week.sunday}）")
    print(f"     课程条数：{len(events)} 个日程事件（覆盖 {len(weeks)} 周）")
    if exam_schedule is not None:
        print(f"     考试安排：{len(exam_schedule.exams)} 场")
    return 0


def _cmd_exams(args: argparse.Namespace) -> int:
    """查询考试安排并导出独立 ICS。"""
    config = load_config()
    cookie = args.cookie or config.get("cookie") or ""
    if not cookie:
        _print_error("尚未配置 Cookie。请先运行 `python -m jwxt_ics login` 扫码获取，或手动粘贴到网页界面。")
        return 1
    try:
        cookie = normalize_cookie(cookie)
    except ValueError as exc:
        _print_error(str(exc))
        return 1
    try:
        reminder = _resolve_reminder_minutes(args.reminder, config)
    except ValueError as exc:
        _print_error(str(exc))
        return 1
    client = _make_client(cookie, base_url=config.get("base_url"), sjms=config.get("sjms_value"))
    try:
        schedule = client.fetch_exam_schedule(
            semester=args.semester or None, exam_type=args.exam_type or None
        )
    except AuthError as exc:
        _print_error(f"Cookie 已失效，请重新获取：{exc}")
        return 1
    except NetworkError as exc:
        _print_error(f"获取考试安排失败：{exc}")
        return 1
    except Exception as exc:  # noqa: BLE001 - 兜底提示
        _print_error(f"获取考试安排失败：{exc}")
        return 1

    events = events_from_exams(schedule, reminder_minutes=reminder)
    if not events:
        _print_error("当前学期没有可导出的考试安排。")
        return 1
    for warning in schedule.warnings:
        print(f"[警告] {warning}")
    semester_label = schedule.semester_name or schedule.semester or "当前学期"
    calendar_name = f"考试安排 {semester_label}"
    if schedule.exam_type_name:
        calendar_name += f" {schedule.exam_type_name}"
    file_name = f"考试安排_{schedule.semester or 'current'}"
    if schedule.exam_type:
        file_name += f"_{schedule.exam_type_name or schedule.exam_type}"
    file_name += ".ics"
    out_path = Path(args.out) if args.out else data_dir() / "exports" / file_name
    out_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        written = write_ics(out_path, events, calendar_name)
    except Exception as exc:  # noqa: BLE001
        _print_error(f"写入 ICS 失败：{exc}")
        return 1
    print(f"[OK] 已生成：{written}")
    print(f"     学期：{semester_label}")
    print(f"     考试场次：{len(events)} 场")
    for exam in sorted(schedule.exams, key=lambda item: (item.exam_date, item.start, item.name)):
        print(
            f"  {exam.exam_date} {exam.start:%H:%M}-{exam.end:%H:%M}  {exam.name}  @{exam.location}"
        )
    return 0

def _cmd_update(args: argparse.Namespace) -> int:
    print(f"当前版本：{current_version()}")
    try:
        result = check_update()
    except UpdateError as exc:
        _print_error(str(exc))
        return 1
    print(f"最新版本：{result.get('latest') or '(未知)'}")
    print(result.get("message") or "")
    print(f"Release 地址：{result.get('url')}")
    if result.get("notes"):
        print("--- 更新说明 ---")
        print(result["notes"][:1000])
    if args.download and result.get("available") and result.get("has_asset"):
        try:
            downloaded = download_update()
        except UpdateError as exc:
            _print_error(str(exc))
            return 1
        print(downloaded.get("message") or "更新已下载")
        print("关闭本程序后会自动安装，下次启动生效。")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        args = parser.parse_args(["serve"])
    try:
        if args.command == "serve":
            return _cmd_serve(args)
        if args.command == "export":
            return _cmd_export(args)
        if args.command == "login":
            return _cmd_login(args)
        if args.command == "check":
            return _cmd_check(args)
        if args.command == "exams":
            return _cmd_exams(args)
        if args.command == "update":
            return _cmd_update(args)
    except KeyboardInterrupt:
        print("\n已取消。")
        return 130
    parser.print_help()
    return 2


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
