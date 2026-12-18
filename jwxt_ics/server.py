"""本地 Web 服务：HTTP 接口 + 单页前端（webapp 实现）。

只绑定 ``127.0.0.1``，供本机浏览器访问。业务接口遵循 :file:`SPEC.md` §9.1：

- ``GET /``、``GET /static/<file>``：静态页面（原生 JS / CSS，无外部资源）
- ``GET /api/status``：Cookie 与课表缓存状态（不发起网络请求）
- ``POST /api/cookie``：清洗 Cookie 并用教务系统验证后保存
- ``POST /api/qr/start`` / ``GET /api/qr/status`` / ``GET /api/qr/screen.png`` /
  ``POST /api/qr/capture`` / ``POST /api/qr/cancel``：扫码登录会话管理。
  扫码登录后**不会自动获取 Cookie**，必须由用户在网页上点击「获取 Cookie」，
  触发 ``POST /api/qr/capture`` 手动读取并校验保存。
- ``GET /api/timetable?date=YYYY-MM-DD``：目标日期所在教学周的课表
- ``GET /api/exams?semester=&type=``：当前/指定学期的考试安排
- ``GET /api/exams.ics``：仅下载考试安排 ICS
- ``POST /api/settings``：保存用户设置（如 ``reminder_minutes``）
- ``GET /api/export.ics?date=YYYY-MM-DD&future=N&exams=1&reminder=15``：下载 ICS 日历文件
  （``exams=1`` 时把当前学期考试安排一并写入同一个 ICS；``reminder`` 为提前提醒分钟数，0=不提醒）

统一 JSON 错误格式 ``{"ok": false, "error": "<CODE>", "message": "<中文提示>"}``；
Cookie 失效返回 401，参数错误返回 400，其他返回 500。服务日志写
``.data/app.log``（UTF-8），不记录 Cookie 明文；导出文件另存一份到 ``.data/exports/``。
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import sys
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, quote, unquote, urlparse

from . import config
from .exam import EXAM_TYPE_NAMES, ExamSchedule, events_from_exams
from .ics import build_calendar, events_from_timetable
from .netclient import (
    AuthError,
    JwxtClient,
    NetworkError,
    NotInSemesterError as NetNotInSemesterError,
)
from .qrlogin import QrLoginSession
from .timetable import NotInSemesterError as ParseNotInSemesterError
from .timetable import DAY_LABELS, WeekTimetable, monday_of
from .updater import RELEASE_PAGE, UpdateManager

__all__ = ["STATE", "UPDATE_MANAGER", "AppState", "serve", "DEFAULT_PORT", "HOST"]

UPDATE_MANAGER: UpdateManager = UpdateManager()

HOST: str = "127.0.0.1"
DEFAULT_PORT: int = 8765
MAX_PORT_ATTEMPTS: int = 20
MAX_BODY_BYTES: int = 1 << 20


def _resolve_static_dir() -> Path:
    """定位前端静态文件目录（兼容 PyInstaller 打包后的运行环境）。"""
    candidates = [Path(__file__).resolve().parent / "static"]
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        candidates.append(Path(bundle_dir) / "jwxt_ics" / "static")
    for candidate in candidates:
        if candidate.is_dir():
            return candidate
    return candidates[0]


STATIC_DIR: Path = _resolve_static_dir()

# 两个模块各自定义了同名异常：netclient 侧包装后的 NotInSemesterError 与
# timetable 解析时抛出的 NotInSemesterError，接口层统一捕获。
_NOT_IN_SEMESTER = (NetNotInSemesterError, ParseNotInSemesterError)


def _effective_today() -> date:
    """测试环境可用 JWXT_TEST_DATE 固定“今天”，避免依赖真实教学周日期。"""
    env = os.environ.get("JWXT_TEST_DATE", "").strip()
    if env:
        try:
            return date.fromisoformat(env)
        except ValueError:
            pass
    return date.today()

_MIME_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".txt": "text/plain; charset=utf-8",
}


# ---------------------------------------------------------------------------
# 日志
# ---------------------------------------------------------------------------

_LOGGER = logging.getLogger("jwxt_ics.server")
_LOGGER.addHandler(logging.NullHandler())
_FILE_HANDLER: logging.FileHandler | None = None
_LOG_PATH: Path | None = None
_LOG_LOCK = threading.Lock()


def _setup_logging() -> None:
    """把服务日志接到 ``.data/app.log``（UTF-8）；路径变化时重建句柄。"""
    global _FILE_HANDLER, _LOG_PATH
    with _LOG_LOCK:
        path = config.data_dir() / "app.log"
        if _FILE_HANDLER is not None and _LOG_PATH == path:
            return
        if _FILE_HANDLER is not None:
            _LOGGER.removeHandler(_FILE_HANDLER)
            _FILE_HANDLER.close()
            _FILE_HANDLER = None
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        _LOGGER.addHandler(handler)
        _LOGGER.setLevel(logging.INFO)
        _LOGGER.propagate = False
        _FILE_HANDLER = handler
        _LOG_PATH = path
        _LOGGER.info("---- 本地 Web 服务日志开始 ----")


def _reset_logging() -> None:
    """关闭日志文件句柄（测试清理临时目录前调用）。"""
    global _FILE_HANDLER, _LOG_PATH
    with _LOG_LOCK:
        if _FILE_HANDLER is not None:
            _LOGGER.removeHandler(_FILE_HANDLER)
            _FILE_HANDLER.close()
            _FILE_HANDLER = None
        _LOG_PATH = None


def _redact(text: str) -> str:
    """把文本中可能出现的 Cookie 值替换为 ``***``（日志防泄漏）。"""
    try:
        cookie = str(config.load_config().get("cookie") or "")
    except Exception:  # pragma: no cover - 配置读取失败时保持原样
        return text
    if not cookie:
        return text
    for value in config.cookie_dict(cookie).values():
        if value and len(value) >= 4 and value in text:
            text = text.replace(value, "***")
    return text


# ---------------------------------------------------------------------------
# 全局状态
# ---------------------------------------------------------------------------


@dataclass
class _StatusCache:
    """最近一次成功请求得到的课表/学生缓存（供 ``/api/status`` 直接读取）。"""

    week: int | None = None
    total_weeks: int | None = None
    student: dict[str, str] = field(default_factory=dict)
    courses: int = 0
    updated_at: str = ""


class AppState:
    """服务进程内的全局可变状态。

    ``client_factory`` / ``qr_factory`` 可在测试中替换为假实现，避免真实网络与浏览器。
    """

    def __init__(self) -> None:
        self.client_factory: Callable[[str], JwxtClient] = JwxtClient
        self.qr_factory: Callable[[], QrLoginSession] = _default_qr_factory
        self.qr_session: QrLoginSession | None = None
        self.qr_started_at: float = 0.0
        self.qr_cookie_saved: bool = False
        self.qr_result: dict[str, Any] | None = None
        self.qr_lock: threading.RLock = threading.RLock()
        self.cache: _StatusCache = _StatusCache()
        self.cache_lock: threading.Lock = threading.Lock()

    # -- 运行时状态 -------------------------------------------------------
    def reset_runtime(self) -> None:
        """清空缓存与扫码会话（测试隔离用）。"""
        with self.qr_lock:
            session = self.qr_session
            self.qr_session = None
            self.qr_started_at = 0.0
            self.qr_cookie_saved = False
            self.qr_result = None
        if session is not None:
            try:
                session.cancel()
            except Exception:
                pass
        with self.cache_lock:
            self.cache = _StatusCache()

    # -- 课表缓存 ---------------------------------------------------------
    def cache_snapshot(self) -> dict[str, Any]:
        """返回缓存快照（副本，避免外部修改）。"""
        with self.cache_lock:
            return {
                "week": self.cache.week,
                "total_weeks": self.cache.total_weeks,
                "student": dict(self.cache.student),
                "courses": self.cache.courses,
                "updated_at": self.cache.updated_at,
            }

    def cache_update(
        self,
        *,
        week: int | None = None,
        total_weeks: int | None = None,
        student: dict[str, str] | None = None,
        courses: int | None = None,
    ) -> None:
        """更新课表缓存并落盘到 ``.data/status_cache.json``。"""
        with self.cache_lock:
            if week is not None:
                self.cache.week = int(week)
            if total_weeks is not None:
                self.cache.total_weeks = int(total_weeks)
            if student:
                self.cache.student = {str(k): str(v) for k, v in student.items() if v}
            if courses is not None:
                self.cache.courses = int(courses)
            self.cache.updated_at = datetime.now(tz=config.CST).isoformat(timespec="seconds")
            snapshot: dict[str, Any] = {
                "week": self.cache.week,
                "total_weeks": self.cache.total_weeks,
                "student": dict(self.cache.student),
                "courses": self.cache.courses,
                "updated_at": self.cache.updated_at,
            }
        _persist_cache(snapshot)


def _cache_file() -> Path:
    """返回状态缓存文件路径。"""
    return config.data_dir() / "status_cache.json"


def _persist_cache(snapshot: dict[str, Any]) -> None:
    """原子写入状态缓存文件；失败不影响主流程。"""
    try:
        path = _cache_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:  # pragma: no cover - 磁盘异常时忽略
        _LOGGER.warning("写入状态缓存失败：%s", exc)


def _load_cache_file() -> dict[str, Any] | None:
    """读取状态缓存文件；不存在或损坏返回 None。"""
    try:
        raw = json.loads(_cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return raw if isinstance(raw, dict) else None


def _restore_cache() -> None:
    """启动时从缓存文件 / 配置文件恢复状态（不发起网络请求）。"""
    data = _load_cache_file() or {}
    try:
        cfg_student = config.load_config().get("student")
    except Exception:  # pragma: no cover - 配置异常时忽略
        cfg_student = None
    student = data.get("student")
    if not isinstance(student, dict) or not student:
        student = cfg_student if isinstance(cfg_student, dict) else {}
    week = data.get("week")
    total_weeks = data.get("total_weeks")
    courses = data.get("courses")
    with STATE.cache_lock:
        STATE.cache.week = week if isinstance(week, int) else None
        STATE.cache.total_weeks = total_weeks if isinstance(total_weeks, int) else None
        STATE.cache.student = {str(k): str(v) for k, v in student.items() if v}
        STATE.cache.courses = courses if isinstance(courses, int) else 0
        STATE.cache.updated_at = str(data.get("updated_at") or "")


# ---------------------------------------------------------------------------
# 内部小工具
# ---------------------------------------------------------------------------


def _student_from_home(home: Any) -> dict[str, str]:
    """把 ``HomeInfo`` 转成配置里保存的 student 字典。"""
    return {
        "name": str(getattr(home, "student_name", "") or ""),
        "id": str(getattr(home, "student_id", "") or ""),
        "college": str(getattr(home, "college", "") or ""),
        "major": str(getattr(home, "major", "") or ""),
    }


def _student_brief(student: dict[str, str]) -> dict[str, str]:
    """``/api/status`` / 接口响应里展示的学生信息（只含姓名与学号）。"""
    return {"name": str(student.get("name") or ""), "id": str(student.get("id") or "")}


def _mask_cookie_for_status(cookie: str) -> str:
    """状态卡展示用的脱敏 Cookie。

    :func:`config.mask_cookie` 对很短的 Cookie 值会露出完整值（如 ``test=1``），
    这里再做一次兜底打码，确保 HTTP 响应里不出现完整 Cookie 明文。
    """
    try:
        masked = config.mask_cookie(cookie)
    except Exception:  # pragma: no cover - 配置异常时宁可不展示
        return ""
    if not masked:
        return ""
    for name, value in config.cookie_dict(cookie).items():
        if value and len(value) < 8:
            masked = masked.replace(f"{name}={value}", f"{name}=***")
    return masked


def _close_client(client: Any) -> None:
    """安全关闭 ``JwxtClient``（失败忽略）。"""
    if client is None:
        return
    try:
        client.close()
    except Exception:
        pass


def _verify_cookie_quick(cookie: str) -> bool:
    """扫码登录用：用 ``client_factory`` 快速校验 Cookie 是否可用。"""
    try:
        normalized = config.normalize_cookie(cookie)
    except ValueError:
        return False
    client = None
    try:
        client = STATE.client_factory(normalized)
        client.fetch_home_info()
        return True
    except Exception:
        return False
    finally:
        _close_client(client)


def _validate_cookie_and_save(cookie: str) -> dict[str, Any]:
    """校验 Cookie（抓学生信息 + 本周课表）并保存配置；失败抛 :class:`ApiError`。

    供 ``POST /api/cookie`` 与 ``POST /api/qr/capture`` 共用。
    """
    student: dict[str, str] = {}
    week: int | None = None
    total_weeks: int | None = None
    courses = 0
    warning = ""
    client = None
    try:
        client = STATE.client_factory(cookie)
        home = client.fetch_home_info()
        student = _student_from_home(home)
        try:
            tt = client.fetch_week(monday_of(_effective_today()))
            week = tt.week_no
            total_weeks = tt.total_weeks
            courses = len(tt.courses)
            STATE.cache_update(
                week=week,
                total_weeks=total_weeks,
                student=student,
                courses=courses,
            )
        except _NOT_IN_SEMESTER:
            warning = "当前日期不在教学周历内，Cookie 已保存，可在教学周内使用"
            STATE.cache_update(student=student)
    except AuthError:
        raise ApiError(401, "COOKIE_INVALID", "Cookie 无效或已过期，请重新获取") from None
    except (NetworkError, OSError) as exc:
        _LOGGER.warning("验证 Cookie 失败：%s", _redact(str(exc)))
        raise ApiError(500, "NETWORK_ERROR", "无法连接教务系统，请检查网络或 VPN 状态后重试") from None
    finally:
        _close_client(client)

    try:
        config.save_config({"cookie": cookie, "student": student})
    except OSError as exc:  # pragma: no cover - 磁盘异常
        _LOGGER.warning("保存 Cookie 配置失败：%s", exc)
        raise ApiError(500, "CONFIG_WRITE_FAILED", "Cookie 已验证通过，但保存配置失败") from None

    _LOGGER.info("Cookie 已验证并保存（第 %s 周，%d 门课程）", week, courses)
    return {
        "week": week,
        "total_weeks": total_weeks,
        "courses": courses,
        "student": student,
        "warning": warning,
    }


def _default_qr_factory() -> QrLoginSession:
    """创建真实的扫码登录会话（网页界面使用：手动点击「获取 Cookie」）。"""
    cfg = config.load_config()
    login_url = str(cfg.get("login_url") or config.DEFAULT_LOGIN_URL)
    try:
        return QrLoginSession(
            login_url=login_url,
            target_cookie_name=config.DEFAULT_TARGET_COOKIE,
            auto_capture=False,
        )
    except TypeError:  # pragma: no cover - 兼容不同实现的构造参数
        return QrLoginSession()


# 全局状态在默认工厂函数定义之后再创建，避免模块导入期前向引用。
STATE = AppState()


def _timetable_payload(tt: WeekTimetable) -> dict[str, Any]:
    """把 ``WeekTimetable`` 转成 ``/api/timetable`` 的 JSON 结构。"""
    courses: list[dict[str, Any]] = []
    for course in tt.courses:
        course_date = tt.monday + timedelta(days=course.day - 1)
        courses.append(
            {
                "name": course.name,
                "location": course.location,
                "day": course.day,
                "weekday": tt.day_label(course.day),
                "periods": list(course.periods),
                "start": course.start.strftime("%H:%M"),
                "end": course.end.strftime("%H:%M"),
                "date": course_date.isoformat(),
                "attr": course.attr,
                "credit": course.credit,
                "groups": course.groups,
            }
        )
    notes = [
        {
            "day": note.day,
            "weekday": tt.day_label(note.day),
            "periods": list(note.periods),
            "text": note.text,
        }
        for note in tt.notes
    ]
    return {
        "ok": True,
        "week": tt.week_no,
        "total_weeks": tt.total_weeks,
        "monday": tt.monday.isoformat(),
        "sunday": tt.sunday.isoformat(),
        "courses": courses,
        "notes": notes,
        "warnings": list(tt.warnings),
    }


def _calendar_name(weeks: list[WeekTimetable]) -> str:
    """按 SPEC §9.1 生成日历名：单周带日期范围，多周为 ``第N-M周``。"""
    first = weeks[0]
    last = weeks[-1]
    if len(weeks) == 1:
        return (
            f"课表 第{first.week_no}周 "
            f"({first.monday.isoformat()}~{first.sunday.strftime('%m-%d')})"
        )
    return f"课表 第{first.week_no}-{last.week_no}周"


def _export_filename(weeks: list[WeekTimetable]) -> str:
    """导出文件名（SPEC 示例：``课表_第11周_2026-11-02.ics``）。"""
    first = weeks[0]
    last = weeks[-1]
    if len(weeks) == 1:
        return f"课表_第{first.week_no}周_{first.monday.isoformat()}.ics"
    return f"课表_第{first.week_no}-{last.week_no}周_{first.monday.isoformat()}.ics"


def _exam_payload(schedule: ExamSchedule) -> dict[str, Any]:
    """把 :class:`ExamSchedule` 转成 ``/api/exams`` 的 JSON 结构。"""
    exams: list[dict[str, Any]] = []
    ordered = sorted(schedule.exams, key=lambda item: (item.exam_date, item.start, item.name))
    for exam in ordered:
        exams.append(
            {
                "course_code": exam.course_code,
                "course_name": exam.name,
                "teacher": exam.teacher,
                "date": exam.exam_date.isoformat(),
                "weekday": DAY_LABELS[exam.exam_date.isoweekday()],
                "start": exam.start.strftime("%H:%M"),
                "end": exam.end.strftime("%H:%M"),
                "location": exam.location,
                "campus": exam.campus,
                "exam_campus": exam.exam_campus,
                "session": exam.session,
                "seat_no": exam.seat_no,
                "ticket_no": exam.ticket_no,
                "note": exam.note,
            }
        )
    return {
        "ok": True,
        "semester": schedule.semester,
        "semester_name": schedule.semester_name,
        "exam_type": schedule.exam_type,
        "exam_type_name": schedule.exam_type_name,
        "exams": exams,
        "warnings": list(schedule.warnings),
    }


def _exam_calendar_name(schedule: ExamSchedule) -> str:
    """考试 ICS 的日历名称。"""
    semester = schedule.semester_name or schedule.semester or "当前学期"
    name = f"考试安排 {semester}"
    if schedule.exam_type_name:
        name += f" {schedule.exam_type_name}"
    return name


def _exam_export_filename(schedule: ExamSchedule) -> str:
    """考试 ICS 的下载文件名。"""
    stem = schedule.semester or "current"
    if schedule.exam_type:
        stem += f"_{schedule.exam_type_name or schedule.exam_type}"
    return f"考试安排_{stem}.ics"


def _load_exam_schedule(client: Any, semester: str | None, exam_type: str) -> ExamSchedule:
    """抓取考试安排并统一转换为 :class:`ApiError`。"""
    try:
        return client.fetch_exam_schedule(semester=semester, exam_type=exam_type)
    except AuthError:
        raise ApiError(401, "COOKIE_EXPIRED", "Cookie 已失效，请重新获取") from None
    except (NetworkError, OSError) as exc:
        _LOGGER.warning("获取考试安排失败：%s", _redact(str(exc)))
        raise ApiError(500, "NETWORK_ERROR", "无法获取考试安排，请检查网络后重试") from None


def _save_export(filename: str, ics_text: str) -> Path | None:
    """把导出的 ICS 另存一份到 ``.data/exports/`` 供排查；失败返回 None。"""
    try:
        directory = config.data_dir() / "exports"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / filename
        path.write_bytes(ics_text.encode("utf-8"))
        return path
    except OSError as exc:  # pragma: no cover - 磁盘异常时忽略
        _LOGGER.warning("保存导出文件失败：%s", exc)
        return None


def _parse_date_query(query: dict[str, list[str]]) -> date:
    """解析 ``?date=YYYY-MM-DD``；缺省为今天，格式错误抛 400。"""
    values = query.get("date") or []
    raw = values[0].strip() if values else ""
    if not raw:
        return date.today()
    try:
        return date.fromisoformat(raw)
    except ValueError:
        raise ApiError(400, "BAD_DATE", "日期格式错误，应为 YYYY-MM-DD") from None


def _parse_future(query: dict[str, list[str]]) -> int:
    """解析 ``?future=N``（0–20 的整数）。"""
    values = query.get("future") or []
    raw = (values[0].strip() if values else "") or "0"
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(400, "BAD_FUTURE", "future 必须是 0–20 的整数") from None
    if not 0 <= value <= 20:
        raise ApiError(400, "BAD_FUTURE", "future 必须是 0–20 的整数")
    return value


def _parse_bool_query(query: dict[str, list[str]], key: str) -> bool:
    """解析布尔查询参数（``1/true/yes/on`` 为真）。"""
    values = query.get(key) or []
    raw = (values[0].strip() if values else "").lower()
    return raw in ("1", "true", "yes", "on")


def _parse_reminder_query(query: dict[str, list[str]], cfg: dict[str, Any]) -> int:
    """解析 ``?reminder=MINUTES``（0–10080 的整数）。

    缺省时读取配置 ``reminder_minutes``（无则 15）；非法值抛 400 ``BAD_REMINDER``。
    """
    values = query.get("reminder") or query.get("reminder_minutes") or []
    raw = values[0].strip() if values else ""
    if not raw:
        return config.normalize_reminder_minutes(cfg.get("reminder_minutes"))
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(
            400,
            "BAD_REMINDER",
            f"提醒分钟数必须是 0–{config.MAX_REMINDER_MINUTES} 的整数",
        ) from None
    if not 0 <= value <= config.MAX_REMINDER_MINUTES:
        raise ApiError(
            400,
            "BAD_REMINDER",
            f"提醒分钟数必须是 0–{config.MAX_REMINDER_MINUTES} 的整数",
        )
    return value


def _parse_semester_query(query: dict[str, list[str]]) -> str | None:
    """解析 ``?semester=YYYY-YYYY-N``；缺省返回 None。"""
    values = query.get("semester") or []
    raw = values[0].strip() if values else ""
    if not raw:
        return None
    if not re.fullmatch(r"\d{4}-\d{4}-[12]", raw):
        raise ApiError(400, "BAD_SEMESTER", "semester 格式错误，应形如 2026-2027-1")
    return raw


def _parse_exam_type_query(query: dict[str, list[str]]) -> str:
    """解析 ``?type=`` 考试类型（1 期初 / 2 期中 / 3 期末，空表示全部）。"""
    values = query.get("type") or query.get("exam_type") or []
    raw = values[0].strip() if values else ""
    if raw in ("", "all", "0"):
        return ""
    if raw not in EXAM_TYPE_NAMES:
        raise ApiError(400, "BAD_EXAM_TYPE", "考试类型错误，可选 1(期初)/2(期中)/3(期末) 或留空")
    return raw


def _require_cookie() -> str:
    """读取已配置 Cookie；未配置/格式坏时抛 401 ``COOKIE_EXPIRED``。"""
    cfg = config.load_config()
    raw = str(cfg.get("cookie") or "").strip()
    if not raw:
        raise ApiError(401, "COOKIE_EXPIRED", "尚未配置 Cookie，请先扫码登录或手动粘贴")
    try:
        return config.normalize_cookie(raw)
    except ValueError:
        raise ApiError(401, "COOKIE_EXPIRED", "Cookie 已失效，请重新获取") from None


# ---------------------------------------------------------------------------
# 扫码会话管理
# ---------------------------------------------------------------------------


def _qr_raw_status(session: Any) -> dict[str, Any]:
    """读取扫码会话快照，异常时退化为 error 状态。"""
    try:
        raw = session.status() or {}
    except Exception as exc:
        _LOGGER.warning("读取扫码会话状态失败：%s", _redact(str(exc)))
        raw = {"state": "error", "message": "扫码会话状态读取失败"}
    if not isinstance(raw, dict):
        raw = {"state": "error", "message": "扫码会话状态异常"}
    return raw


def _qr_snapshot() -> dict[str, Any]:
    """``/api/status`` 里的 qr 简要状态。"""
    with STATE.qr_lock:
        session = STATE.qr_session
    if session is None:
        return {"state": "idle", "message": "", "screenshot_seq": 0}
    raw = _qr_raw_status(session)
    return {
        "state": str(raw.get("state") or "idle"),
        "message": str(raw.get("message") or ""),
        "screenshot_seq": int(raw.get("screenshot_seq") or 0),
    }


def _ensure_qr_cookie_saved(raw_cookie: Any) -> dict[str, Any] | None:
    """扫码成功时把 Cookie 写入配置（幂等），并后台校验以刷新课表缓存。"""
    with STATE.qr_lock:
        if STATE.qr_cookie_saved:
            return STATE.qr_result
    cookie_raw = raw_cookie if isinstance(raw_cookie, str) else ""
    if not cookie_raw.strip():
        return None
    try:
        cookie = config.normalize_cookie(cookie_raw)
    except ValueError:
        return None
    try:
        config.save_config({"cookie": cookie})
    except OSError as exc:
        _LOGGER.warning("保存扫码得到的 Cookie 失败：%s", exc)
        return None
    with STATE.qr_lock:
        STATE.qr_cookie_saved = True
        STATE.qr_result = {"saved": True}
        result = STATE.qr_result
    threading.Thread(
        target=_verify_and_cache_cookie,
        args=(cookie,),
        daemon=True,
        name="qr-verify",
    ).start()
    return result


def _verify_and_cache_cookie(cookie: str) -> None:
    """后台校验扫码得到的 Cookie，并刷新学生/周次缓存。"""
    client = None
    try:
        client = STATE.client_factory(cookie)
        home = client.fetch_home_info()
        student = _student_from_home(home)
        week: int | None = None
        total_weeks: int | None = None
        courses = 0
        try:
            tt = client.fetch_week(monday_of(_effective_today()))
            week = tt.week_no
            total_weeks = tt.total_weeks
            courses = len(tt.courses)
        except _NOT_IN_SEMESTER:
            pass
        try:
            config.save_config({"student": student})
        except OSError:
            pass
        STATE.cache_update(week=week, total_weeks=total_weeks, student=student, courses=courses)
        with STATE.qr_lock:
            STATE.qr_result = {
                "week": week,
                "total_weeks": total_weeks,
                "courses": courses,
                "student": _student_brief(student),
            }
        _LOGGER.info("扫码得到的 Cookie 校验通过（第 %s 周，%d 门课程）", week, courses)
    except AuthError:
        _LOGGER.warning("扫码得到的 Cookie 校验失败：Cookie 无效或已过期")
    except Exception as exc:
        _LOGGER.warning("扫码 Cookie 校验异常：%s", _redact(str(exc)))
    finally:
        _close_client(client)


def _qr_status_payload() -> dict[str, Any]:
    """``/api/qr/status`` 的响应体（含 elapsed_s、成功时的周次信息）。"""
    with STATE.qr_lock:
        session = STATE.qr_session
        started_at = STATE.qr_started_at
    if session is None:
        return {"state": "idle", "message": "", "screenshot_seq": 0, "elapsed_s": 0.0}
    raw = _qr_raw_status(session)
    state = str(raw.get("state") or "idle")
    payload: dict[str, Any] = {
        "state": state,
        "message": str(raw.get("message") or ""),
        "screenshot_seq": int(raw.get("screenshot_seq") or 0),
        "elapsed_s": round(max(0.0, time.time() - started_at), 1) if started_at else 0.0,
    }
    if state == "success":
        _ensure_qr_cookie_saved(raw.get("cookie"))
        snapshot = STATE.cache_snapshot()
        result = STATE.qr_result if STATE.qr_cookie_saved else None
        if result:
            payload["week"] = snapshot["week"]
            payload["total_weeks"] = snapshot["total_weeks"]
            payload["courses"] = snapshot["courses"]
            payload["student"] = _student_brief(snapshot["student"])
    return payload


# ---------------------------------------------------------------------------
# HTTP 处理
# ---------------------------------------------------------------------------


class ApiError(Exception):
    """业务错误：转换为统一 JSON 错误响应。"""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class AppHandler(BaseHTTPRequestHandler):
    """单页应用 + JSON API 的请求处理器。"""

    server_version = "jwxt-ics/0.1"

    # -- 路由 -------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler 约定
        self._dispatch("POST")

    def _dispatch(self, method: str) -> None:
        started = time.monotonic()
        parsed = urlparse(self.path)
        path = parsed.path or "/"
        query = parse_qs(parsed.query, keep_blank_values=True)
        self._status_sent = 0
        try:
            if method == "GET":
                self._route_get(path, query)
            elif method == "POST":
                self._route_post(path, query)
            else:  # pragma: no cover - 只注册了 GET/POST
                raise ApiError(405, "METHOD_NOT_ALLOWED", "不支持的请求方法")
        except ApiError as exc:
            self._safe_send_json(
                exc.status, {"ok": False, "error": exc.code, "message": exc.message}
            )
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # pragma: no cover - 兜底
            _LOGGER.error(
                "处理 %s %s 时发生异常：%s",
                method,
                path,
                _redact(traceback.format_exc()),
            )
            self._safe_send_json(
                500,
                {
                    "ok": False,
                    "error": "INTERNAL_ERROR",
                    "message": "服务器内部错误，请稍后重试",
                },
            )
        finally:
            elapsed_ms = (time.monotonic() - started) * 1000
            _LOGGER.info(
                "%s %s -> %s (%.0f ms)",
                method,
                path,
                getattr(self, "_status_sent", 0),
                elapsed_ms,
            )

    def _route_get(self, path: str, query: dict[str, list[str]]) -> None:
        if path in ("/", "/index.html"):
            self._serve_static("index.html")
            return
        if path == "/favicon.ico":
            self._send_empty(204, [("Cache-Control", "no-store")])
            return
        if path.startswith("/static/"):
            self._serve_static(unquote(path[len("/static/") :]))
            return
        if path == "/api/status":
            self._api_status()
            return
        if path == "/api/update":
            self._api_update()
            return
        if path == "/api/update/release":
            self._redirect_release()
            return
        if path == "/api/qr/status":
            self._api_qr_status()
            return
        if path == "/api/qr/screen.png":
            self._api_qr_screen()
            return
        if path == "/api/timetable":
            self._api_timetable(query)
            return
        if path == "/api/exams":
            self._api_exams(query)
            return
        if path == "/api/exams.ics":
            self._api_export_exams(query)
            return
        if path == "/api/export.ics":
            self._api_export(query)
            return
        raise ApiError(404, "NOT_FOUND", "接口不存在")

    def _route_post(self, path: str, query: dict[str, list[str]]) -> None:
        del query  # POST 接口不读取查询参数
        if path == "/api/cookie":
            self._api_set_cookie()
            return
        if path == "/api/settings":
            self._api_set_settings()
            return
        if path == "/api/update/check":
            self._api_update_check()
            return
        if path == "/api/update/download":
            self._api_update_download()
            return
        if path == "/api/update/install":
            self._api_update_install()
            return
        if path == "/api/qr/start":
            self._api_qr_start()
            return
        if path == "/api/qr/capture":
            self._api_qr_capture()
            return
        if path == "/api/qr/cancel":
            self._api_qr_cancel()
            return
        if path == "/api/shutdown":
            self._api_shutdown()
            return
        raise ApiError(404, "NOT_FOUND", "接口不存在")

    # -- 发送响应 ---------------------------------------------------------
    def _send_bytes(
        self,
        status: int,
        body: bytes,
        content_type: str,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        """发送二进制响应（总是带 Content-Length）。"""
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers or []:
            self.send_header(key, value)
        self.end_headers()
        self._status_sent = status
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        """发送 UTF-8 JSON 响应。"""
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, body, "application/json; charset=utf-8", [("Cache-Control", "no-store")])

    def _safe_send_json(self, status: int, payload: dict[str, Any]) -> None:
        """错误兜底发送：若响应已开始则忽略。"""
        try:
            self._send_json(status, payload)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:  # pragma: no cover - 连接已不可用
            pass

    def _send_empty(self, status: int, headers: list[tuple[str, str]] | None = None) -> None:
        """发送无响应体的状态码（204 等）。"""
        self.send_response(status)
        for key, value in headers or []:
            self.send_header(key, value)
        self.end_headers()
        self._status_sent = status

    def _send_ics_response(self, ics_text: str, filename: str) -> None:
        """以附件形式发送 ICS 文件（UTF-8 文件名）。"""
        body = ics_text.encode("utf-8")
        disposition = (
            'attachment; filename="kebiao.ics"; '
            f"filename*=UTF-8''{quote(filename, safe='')}"
        )
        self._send_bytes(
            200,
            body,
            "text/calendar; charset=utf-8",
            [("Content-Disposition", disposition)],
        )

    # -- 请求体 -----------------------------------------------------------
    def _read_body(self, limit: int = MAX_BODY_BYTES) -> bytes:
        """读取请求体，过大或长度非法返回 400。"""
        raw_length = self.headers.get("Content-Length")
        if raw_length is None:
            return b""
        try:
            length = int(raw_length)
        except (TypeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "Content-Length 不合法") from None
        if length < 0 or length > limit:
            raise ApiError(400, "BAD_REQUEST", "请求体过大")
        if length == 0:
            return b""
        try:
            return self.rfile.read(length)
        except OSError:
            raise ApiError(400, "BAD_REQUEST", "读取请求体失败") from None

    def _read_json(self) -> dict[str, Any]:
        """读取 JSON 对象请求体；非法 JSON 返回 400。"""
        raw = self._read_body()
        if not raw:
            raise ApiError(400, "BAD_REQUEST", "请求体不能为空（需要 JSON）")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise ApiError(400, "BAD_REQUEST", "请求体不是合法的 JSON") from None
        if not isinstance(data, dict):
            raise ApiError(400, "BAD_REQUEST", "JSON 请求体必须是对象")
        return data

    # -- 静态文件 ---------------------------------------------------------
    def _serve_static(self, name: str) -> None:
        """提供 ``jwxt_ics/static/`` 下的文件，阻止路径穿越。"""
        relative = name.strip("/")
        target = (STATIC_DIR / relative).resolve()
        try:
            target.relative_to(STATIC_DIR.resolve())
        except ValueError:
            raise ApiError(404, "NOT_FOUND", "文件不存在") from None
        if not target.is_file():
            raise ApiError(404, "NOT_FOUND", "文件不存在")
        try:
            body = target.read_bytes()
        except OSError:
            raise ApiError(500, "STATIC_READ_FAILED", "读取静态文件失败") from None
        content_type = _MIME_TYPES.get(target.suffix.lower(), "application/octet-stream")
        self._send_bytes(200, body, content_type, [("Cache-Control", "no-cache")])

    # -- /api/status ------------------------------------------------------
    def _api_status(self) -> None:
        """返回 Cookie 与课表缓存状态（不发起网络请求）。"""
        cfg = config.load_config()
        cookie = str(cfg.get("cookie") or "")
        snapshot = STATE.cache_snapshot()
        student = snapshot["student"]
        if not student:
            raw_student = cfg.get("student")
            if isinstance(raw_student, dict):
                student = {str(k): str(v) for k, v in raw_student.items() if v}
        payload = {
            "ok": True,
            "cookie_configured": bool(cookie.strip()),
            "cookie_masked": _mask_cookie_for_status(cookie) if cookie.strip() else "",
            "cookie_updated_at": str(cfg.get("updated_at") or ""),
            "base_url": str(cfg.get("base_url") or config.DEFAULT_BASE_URL),
            "week": snapshot["week"],
            "total_weeks": snapshot["total_weeks"],
            "student": _student_brief(student),
            "reminder_minutes": config.normalize_reminder_minutes(cfg.get("reminder_minutes")),
            "qr": _qr_snapshot(),
        }
        self._send_json(200, payload)

    # -- 自动更新 ---------------------------------------------------------
    def _redirect_release(self) -> None:
        """跳转到 CNB Release 页面（目标地址由服务端提供）。"""
        self._send_empty(302, [("Location", RELEASE_PAGE)])

    def _api_update(self) -> None:
        """返回 CNB Release 更新状态。"""
        self._send_json(200, {"ok": True, **UPDATE_MANAGER.snapshot()})

    def _api_update_check(self) -> None:
        """检查最新版本并**等待结果**后返回；body.auto_download=true 时检查后自动下载。

        等待完成再返回，避免前端第一次点击「重新检查」读到旧状态。
        """
        data = self._read_json()
        auto = bool(data.get("auto_download", False))
        UPDATE_MANAGER.check(auto_download=auto, wait=True)
        self._send_json(200, {"ok": True, **UPDATE_MANAGER.snapshot()})

    def _api_update_download(self) -> None:
        """后台下载最新版本（不立即替换当前 exe）。"""
        UPDATE_MANAGER.download()
        self._send_json(200, {"ok": True, **UPDATE_MANAGER.snapshot()})

    def _api_update_install(self) -> None:
        """安排安装完成后替换 exe（下次启动生效）。"""
        result = UPDATE_MANAGER.install()
        self._send_json(200 if result.get("ok") else 400, result)

    # -- POST /api/cookie -------------------------------------------------
    def _api_set_cookie(self) -> None:
        """清洗 Cookie → 用教务系统验证 → 保存配置。"""
        data = self._read_json()
        raw = data.get("cookie")
        if not isinstance(raw, str) or not raw.strip():
            raise ApiError(400, "COOKIE_FORMAT", "请提供 Cookie 字符串")
        try:
            cookie = config.normalize_cookie(raw)
        except ValueError as exc:
            raise ApiError(400, "COOKIE_FORMAT", f"Cookie 格式不正确：{exc}") from None

        result = _validate_cookie_and_save(cookie)
        response: dict[str, Any] = {
            "ok": True,
            "week": result["week"],
            "total_weeks": result["total_weeks"],
            "courses": result["courses"],
            "student": _student_brief(result["student"]),
            "message": result["warning"] or "Cookie 已保存",
        }
        if result["warning"]:
            response["warning"] = result["warning"]
        self._send_json(200, response)

    # -- POST /api/settings -----------------------------------------------
    def _api_set_settings(self) -> None:
        """保存用户设置（目前支持 ``reminder_minutes``）。"""
        data = self._read_json()
        if "reminder_minutes" not in data:
            raise ApiError(400, "BAD_SETTINGS", "缺少 reminder_minutes")
        raw = data.get("reminder_minutes")
        if isinstance(raw, bool) or not isinstance(raw, (int, str)):
            raise ApiError(
                400,
                "BAD_REMINDER",
                f"提醒分钟数必须是 0–{config.MAX_REMINDER_MINUTES} 的整数",
            )
        try:
            value = int(raw)
        except (TypeError, ValueError):
            raise ApiError(
                400,
                "BAD_REMINDER",
                f"提醒分钟数必须是 0–{config.MAX_REMINDER_MINUTES} 的整数",
            ) from None
        if not 0 <= value <= config.MAX_REMINDER_MINUTES:
            raise ApiError(
                400,
                "BAD_REMINDER",
                f"提醒分钟数必须是 0–{config.MAX_REMINDER_MINUTES} 的整数",
            )
        config.save_config({"reminder_minutes": value})
        self._send_json(200, {"ok": True, "reminder_minutes": value})

    # -- /api/timetable ---------------------------------------------------
    def _api_timetable(self, query: dict[str, list[str]]) -> None:
        """返回目标日期所在教学周的课表。"""
        target = _parse_date_query(query)
        cookie = _require_cookie()
        monday = monday_of(target)
        client = None
        try:
            client = STATE.client_factory(cookie)
            try:
                tt = client.fetch_week(monday)
            except AuthError:
                raise ApiError(401, "COOKIE_EXPIRED", "Cookie 已失效，请重新获取") from None
            except _NOT_IN_SEMESTER:
                raise ApiError(400, "NOT_IN_SEMESTER", "所选日期不在教学周历内，请换一个日期") from None
            except (NetworkError, OSError) as exc:
                _LOGGER.warning("获取课表失败：%s", _redact(str(exc)))
                raise ApiError(500, "NETWORK_ERROR", "无法获取课表，请检查网络后重试") from None
        finally:
            _close_client(client)
        payload = _timetable_payload(tt)
        STATE.cache_update(
            week=tt.week_no,
            total_weeks=tt.total_weeks,
            courses=len(tt.courses),
        )
        self._send_json(200, payload)

    # -- /api/exams -------------------------------------------------------
    def _api_exams(self, query: dict[str, list[str]]) -> None:
        """返回当前/指定学期的考试安排。"""
        semester = _parse_semester_query(query)
        exam_type = _parse_exam_type_query(query)
        cookie = _require_cookie()
        client = None
        try:
            client = STATE.client_factory(cookie)
            schedule = _load_exam_schedule(client, semester, exam_type)
        finally:
            _close_client(client)
        self._send_json(200, _exam_payload(schedule))

    # -- /api/exams.ics ---------------------------------------------------
    def _api_export_exams(self, query: dict[str, list[str]]) -> None:
        """生成并下载考试安排 ICS（独立于周课表）。"""
        semester = _parse_semester_query(query)
        exam_type = _parse_exam_type_query(query)
        reminder = _parse_reminder_query(query, config.load_config())
        cookie = _require_cookie()
        client = None
        try:
            client = STATE.client_factory(cookie)
            schedule = _load_exam_schedule(client, semester, exam_type)
        finally:
            _close_client(client)
        events = events_from_exams(schedule, reminder_minutes=reminder)
        if not events:
            raise ApiError(400, "NO_EXAMS", "当前学期没有可导出的考试安排")
        calendar_name = _exam_calendar_name(schedule)
        filename = _exam_export_filename(schedule)
        try:
            ics_text = build_calendar(events, calendar_name)
        except Exception as exc:
            _LOGGER.warning("生成考试 ICS 失败：%s", _redact(str(exc)))
            raise ApiError(500, "ICS_FAILED", "生成考试 ICS 文件失败，请稍后重试") from None
        saved = _save_export(filename, ics_text)
        if saved is not None:
            _LOGGER.info("导出考试 ICS：%s（%d 场考试）", saved.name, len(events))
        self._send_ics_response(ics_text, filename)

    # -- /api/qr/* --------------------------------------------------------
    def _api_qr_start(self) -> None:
        """启动扫码登录会话；已在运行则直接返回当前状态。"""
        with STATE.qr_lock:
            session = STATE.qr_session
            if session is not None:
                raw = _qr_raw_status(session)
                if str(raw.get("state") or "") in ("starting", "waiting_scan"):
                    self._send_json(200, {"ok": True, "qr": _qr_status_payload()})
                    return
            if session is not None:
                try:
                    session.cancel()
                except Exception:
                    pass
            try:
                session = STATE.qr_factory()
            except Exception as exc:
                _LOGGER.warning("创建扫码会话失败：%s", _redact(str(exc)))
                raise ApiError(
                    500,
                    "QR_START_FAILED",
                    "无法启动扫码登录，请确认系统默认浏览器或 Edge / Chrome 可正常启动",
                ) from None
            STATE.qr_session = session
            STATE.qr_started_at = time.time()
            STATE.qr_cookie_saved = False
            STATE.qr_result = None
            try:
                session.start()
            except Exception as exc:
                _LOGGER.warning("启动扫码会话失败：%s", _redact(str(exc)))
                raise ApiError(
                    500,
                    "QR_START_FAILED",
                    "无法启动扫码登录，请确认浏览器可正常启动",
                ) from None
            # 注意：不启动自动观察线程。扫码登录成功后需用户点击「获取 Cookie」，
            # 由 POST /api/qr/capture 手动触发读取/校验/保存。
            payload = _qr_status_payload()
        self._send_json(200, {"ok": True, "qr": payload})

    def _api_qr_status(self) -> None:
        """返回扫码会话状态（成功时含周次/课程数）。"""
        self._send_json(200, {"ok": True, "qr": _qr_status_payload()})

    def _api_qr_screen(self) -> None:
        """返回扫码会话最新截图 PNG；暂无截图返回 204。"""
        with STATE.qr_lock:
            session = STATE.qr_session
        png: bytes | None = None
        if session is not None:
            try:
                candidate = session.screenshot()
            except Exception as exc:
                _LOGGER.warning("读取登录截图失败：%s", _redact(str(exc)))
                candidate = None
            if isinstance(candidate, (bytes, bytearray)) and candidate:
                png = bytes(candidate)
        if not png:
            self._send_empty(204, [("Cache-Control", "no-store")])
            return
        self._send_bytes(200, png, "image/png", [("Cache-Control", "no-store")])

    def _api_qr_capture(self) -> None:
        """手动获取扫码登录后的 Cookie：读取浏览器 → 校验 → 保存。

        只有用户点击网页上的「获取 Cookie」按钮才会执行；不会自动触发。
        """
        with STATE.qr_lock:
            session = STATE.qr_session
        if session is None:
            raise ApiError(400, "QR_NOT_RUNNING", "扫码登录未启动，请先点击「扫码登录」")
        capture = getattr(session, "capture_cookie", None)
        if not callable(capture):
            raise ApiError(400, "QR_NOT_RUNNING", "当前扫码会话不支持手动获取，请重新点击「扫码登录」")
        try:
            raw_cookie = capture()
        except Exception as exc:  # noqa: BLE001 - 未登录/读取失败都返回可读提示
            message = _redact(str(exc)) or "读取浏览器 Cookie 失败，请稍后重试"
            _LOGGER.info("手动获取扫码 Cookie 失败：%s", message)
            raise ApiError(400, "QR_CAPTURE_FAILED", message) from None
        try:
            cookie = config.normalize_cookie(raw_cookie)
        except ValueError as exc:
            raise ApiError(400, "COOKIE_FORMAT", f"读取到的 Cookie 格式不正确：{exc}") from None

        # 校验不通过时保持登录窗口打开，用户可完成登录后再次点击「获取 Cookie」
        result = _validate_cookie_and_save(cookie)

        complete = getattr(session, "complete", None)
        if callable(complete):
            try:
                complete(cookie)
            except Exception as exc:  # noqa: BLE001
                _LOGGER.warning("收尾扫码会话失败：%s", _redact(str(exc)))
        with STATE.qr_lock:
            STATE.qr_cookie_saved = True
            STATE.qr_result = {
                "saved": True,
                "week": result["week"],
                "total_weeks": result["total_weeks"],
                "courses": result["courses"],
                "student": _student_brief(result["student"]),
            }
        payload: dict[str, Any] = {
            "ok": True,
            "week": result["week"],
            "total_weeks": result["total_weeks"],
            "courses": result["courses"],
            "student": _student_brief(result["student"]),
            "message": result["warning"] or "已获取并保存 Cookie",
            "qr": _qr_status_payload(),
        }
        if result["warning"]:
            payload["warning"] = result["warning"]
        _LOGGER.info("用户手动获取扫码 Cookie 成功（第 %s 周，%d 门课程）", result["week"], result["courses"])
        self._send_json(200, payload)

    def _api_shutdown(self) -> None:
        """关闭本地程序（无控制台窗口时使用）。"""
        self._send_json(200, {"ok": True, "message": "程序即将关闭"})

        def _exit() -> None:
            try:
                if config.is_frozen():
                    config.schedule_data_cleanup()
            finally:
                os._exit(0)

        threading.Timer(0.4, _exit).start()

    def _api_qr_cancel(self) -> None:
        """取消扫码登录会话。"""
        with STATE.qr_lock:
            session = STATE.qr_session
            if session is not None:
                try:
                    session.cancel()
                except Exception as exc:
                    _LOGGER.warning("取消扫码会话失败：%s", _redact(str(exc)))
            payload = _qr_status_payload()
        self._send_json(200, {"ok": True, "qr": payload})

    # -- /api/export.ics --------------------------------------------------
    def _api_export(self, query: dict[str, list[str]]) -> None:
        """生成并下载 ICS（可一次导出未来 N 周；``exams=1`` 时合并考试安排）。"""
        target = _parse_date_query(query)
        future = _parse_future(query)
        include_exams = _parse_bool_query(query, "exams")
        reminder = _parse_reminder_query(query, config.load_config())
        cookie = _require_cookie()
        monday = monday_of(target)

        weeks: list[WeekTimetable] = []
        warnings: list[str] = []
        exam_schedule: ExamSchedule | None = None
        client = None
        try:
            client = STATE.client_factory(cookie)
            for index in range(future + 1):
                request_date = monday + timedelta(weeks=index)
                try:
                    tt = client.fetch_week(request_date)
                except AuthError:
                    raise ApiError(401, "COOKIE_EXPIRED", "Cookie 已失效，请重新获取") from None
                except _NOT_IN_SEMESTER:
                    warnings.append(f"第 {index + 1} 周不在教学周历内，停止导出")
                    break
                except (NetworkError, OSError) as exc:
                    if not weeks:
                        _LOGGER.warning("导出课表失败：%s", _redact(str(exc)))
                        raise ApiError(
                            500,
                            "NETWORK_ERROR",
                            "无法获取课表，请检查网络后重试",
                        ) from None
                    warnings.append(f"第 {index + 1} 周获取失败，已跳过")
                    _LOGGER.warning("导出时跳过第 %d 周：%s", index + 1, _redact(str(exc)))
                    continue
                if weeks and tt.week_no <= weeks[-1].week_no:
                    warnings.append("周次未递增，停止导出")
                    break
                weeks.append(tt)
            if include_exams:
                exam_schedule = _load_exam_schedule(client, None, "")
        finally:
            _close_client(client)

        if not weeks:
            raise ApiError(400, "NO_TIMETABLE", "未获取到课表数据，请检查日期后重试")

        events = []
        for tt in weeks:
            events.extend(events_from_timetable(tt, reminder_minutes=reminder))
        calendar_name = _calendar_name(weeks)
        filename = _export_filename(weeks)
        if exam_schedule is not None:
            events.extend(events_from_exams(exam_schedule, reminder_minutes=reminder))
        if exam_schedule is not None and exam_schedule.exams:
            calendar_name = f"{calendar_name} + 考试安排"
            filename = filename[:-4] + "_含考试.ics" if filename.endswith(".ics") else filename + "_含考试.ics"
        try:
            ics_text = build_calendar(events, calendar_name)
        except Exception as exc:
            _LOGGER.warning("生成 ICS 失败：%s", _redact(str(exc)))
            raise ApiError(500, "ICS_FAILED", "生成 ICS 文件失败，请稍后重试") from None

        saved = _save_export(filename, ics_text)
        STATE.cache_update(
            week=weeks[0].week_no,
            total_weeks=weeks[0].total_weeks,
            courses=len(weeks[0].courses),
        )
        if saved is not None:
            _LOGGER.info("导出 ICS：%s（%d 周，%d 个事件）", saved.name, len(weeks), len(events))
        if warnings:
            _LOGGER.info("导出警告：%s", "；".join(warnings))

        self._send_ics_response(ics_text, filename)

    # -- 日志 -------------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        """把访问日志写入 ``.data/app.log``（不记录请求体/请求头）。"""
        try:
            _LOGGER.info("%s - %s", self.address_string(), format % args)
        except Exception:  # pragma: no cover - 日志失败不影响服务
            pass


class _LocalServer(ThreadingHTTPServer):
    """仅监听本机的 HTTP 服务：请求线程为守护线程，端口可快速复用。"""

    daemon_threads = True
    allow_reuse_address = True


# ---------------------------------------------------------------------------
# 启动
# ---------------------------------------------------------------------------


def _start_cache_warmup() -> None:
    """后台预热课表缓存（有已配置 Cookie 时）；不阻塞启动。"""
    try:
        cookie = str(config.load_config().get("cookie") or "").strip()
    except Exception:  # pragma: no cover - 配置异常时忽略
        return
    if not cookie:
        return
    threading.Thread(
        target=_warm_cache_worker,
        args=(cookie,),
        daemon=True,
        name="cache-warmup",
    ).start()


def _warm_cache_worker(cookie: str) -> None:
    """启动时尝试刷新周次/学生缓存（失败只记日志）。"""
    client = None
    try:
        normalized = config.normalize_cookie(cookie)
        client = STATE.client_factory(normalized)
        home = client.fetch_home_info()
        student = _student_from_home(home)
        week: int | None = None
        total_weeks: int | None = None
        courses = 0
        try:
            tt = client.fetch_week(monday_of(_effective_today()))
            week = tt.week_no
            total_weeks = tt.total_weeks
            courses = len(tt.courses)
        except _NOT_IN_SEMESTER:
            pass
        STATE.cache_update(week=week, total_weeks=total_weeks, student=student, courses=courses)
        _LOGGER.info("缓存预热完成（第 %s 周，%d 门课程）", week, courses)
    except AuthError:
        _LOGGER.info("缓存预热：Cookie 已失效")
    except Exception as exc:
        _LOGGER.info("缓存预热失败：%s", _redact(str(exc)))
    finally:
        _close_client(client)


def _open_browser_tab(port: int) -> None:
    """兼容旧接口：保留函数但不再自动打开系统浏览器。"""
    _LOGGER.debug("本地服务已就绪：http://%s:%d/（窗口由 CLI 桌面入口打开）", HOST, port)


def _port_available(port: int) -> bool:
    """探测端口是否可用（Windows 下 SO_REUSEADDR 会允许重复监听，必须显式探测）。"""
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((HOST, port))
        return True
    except OSError:
        return False
    finally:
        probe.close()


def serve(port: int = 0, open_browser: bool = False) -> tuple[ThreadingHTTPServer, int]:
    """创建并绑定本地 HTTP 服务，返回 ``(server, 实际端口)``。

    :param port: 监听端口。``0`` 表示由系统随机分配（测试用）；否则从 ``port``
        开始尝试，被占用则 ``+1`` 重试，最多 20 个端口。
    :param open_browser: 为 ``True`` 时在服务就绪后自动打开浏览器。
    """
    _setup_logging()
    _restore_cache()
    if port == 0:
        candidates = [0]
    else:
        start = max(0, min(int(port), 65535))
        candidates = [value for value in range(start, min(start + MAX_PORT_ATTEMPTS, 65536))]
        if not candidates:
            raise OSError("端口号超出合法范围（1-65535）")
    last_error: OSError | None = None
    httpd: _LocalServer | None = None
    for candidate in candidates:
        if candidate and not _port_available(candidate):
            last_error = OSError(f"端口 {candidate} 已被占用")
            continue
        try:
            httpd = _LocalServer((HOST, candidate), AppHandler)
            break
        except OSError as exc:
            last_error = exc
    if httpd is None:
        raise OSError(
            f"无法绑定本地端口（已尝试 {len(candidates)} 个端口）：{last_error}"
        )
    actual_port = int(httpd.server_address[1])
    _LOGGER.info("本地 Web 服务已启动：http://%s:%d/", HOST, actual_port)
    _start_cache_warmup()
    UPDATE_MANAGER.check(auto_download=False)
    if open_browser:
        threading.Timer(0.4, _open_browser_tab, args=(actual_port,)).start()
    return httpd, actual_port


def main() -> None:
    """直接运行 ``python -m jwxt_ics.server`` 时的入口（CLI 另有入口）。"""
    httpd, port = serve(port=DEFAULT_PORT, open_browser=True)
    print(f"本地服务已启动：http://{HOST}:{port}/ （按 Ctrl+C 停止）")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("已停止本地服务。")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
