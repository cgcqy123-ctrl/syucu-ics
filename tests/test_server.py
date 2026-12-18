"""本地 Web 服务（server.py）接口测试。

覆盖 SPEC §9.1 / §12 的服务端验收点：status、cookie 校验成功/失败、timetable、
export 的响应头与 ICS 内容、坏 JSON/404、扫码接口（用假会话对象替换）。

测试启动**真实**的本地 HTTP 服务（``serve(port=0)`` + 线程），通过 HTTP 请求验证。
不依赖真实网络：``STATE.client_factory`` 替换为 ``FakeClient``，QR 替换
``STATE.qr_factory``。

注意：DSH 沙箱下系统临时目录（%TEMP%）不可写，所以临时配置/数据目录统一放在
项目内 ``.data/test-tmp/``，绝不触碰真实的 ``.data/config.json``。
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import sys
import threading
import time as time_module
import unittest
import urllib.error
import urllib.request
import uuid
from datetime import date, time, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from jwxt_ics import config, server
from jwxt_ics.exam import ExamSchedule, ExamSlot
from jwxt_ics.netclient import AuthError, HomeInfo, NotInSemesterError
from jwxt_ics.server import serve
from jwxt_ics.timetable import CellNote, CourseSlot, WeekTimetable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TEST_TMP_ROOT = PROJECT_ROOT / ".data" / "test-tmp"

WEEK11_MONDAY = date(2026, 11, 2)
#: 合法 Cookie（FakeClient 只把含 "expired" 的 Cookie 当失效）。
VALID_COOKIE = "wengine_vpn_ticketvpn_syucu_edu_cn=0b47abcd1234efgh; show_vpn=0"
BAD_COOKIE = "wengine_vpn_ticketvpn_syucu_edu_cn=expired0000; show_vpn=0"
#: 1x1 PNG（模拟扫码会话截图）。
TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGA"
    "hKmMIQAAAABJRU5ErkJggg=="
)


def make_temp_dir(prefix: str) -> Path:
    """在项目内创建测试临时目录（不用 %TEMP%）。"""
    directory = TEST_TMP_ROOT / f"{prefix}-{uuid.uuid4().hex[:8]}"
    directory.mkdir(parents=True, exist_ok=True)
    return directory


def make_week(week_no: int) -> WeekTimetable:
    """构造第 ``week_no`` 周的假课表（week 11 / 12 有数据，其余视为非教学周）。"""
    monday = WEEK11_MONDAY + timedelta(weeks=week_no - 11)
    if week_no == 11:
        courses = [
            CourseSlot(
                name="机电认知实训",
                location="机电工程实训中心-五轴加工中心实训区",
                day=1,
                periods=(1, 2, 3, 4, 5, 6, 7, 8),
                start=time(8, 30),
                end=time(16, 20),
                week_no=11,
                attr="必修",
                credit="1",
            ),
            CourseSlot(
                name="大学英语1(3)（分组08-C）",
                location="业精楼C309",
                day=4,
                periods=(3, 4),
                start=time(10, 25),
                end=time(12, 0),
                week_no=11,
                attr="必修",
                credit="3",
            ),
            CourseSlot(
                name="物理实验I",
                location="科技楼308",
                day=5,
                periods=(1, 2),
                start=time(8, 30),
                end=time(10, 5),
                week_no=11,
                attr="必修",
                credit="1",
            ),
        ]
        notes = [CellNote(day=3, periods=(5, 6), text="***")]
        warnings = ["示例警告：测试数据"]
    elif week_no == 12:
        courses = [
            CourseSlot(
                name="高等数学",
                location="明理楼A101",
                day=2,
                periods=(1, 2),
                start=time(8, 30),
                end=time(10, 5),
                week_no=12,
            ),
            CourseSlot(
                name="体育",
                location="东区操场",
                day=6,
                periods=(3, 4),
                start=time(10, 25),
                end=time(12, 0),
                week_no=12,
            ),
        ]
        notes = []
        warnings = []
    else:  # pragma: no cover - 假数据只覆盖 11/12 周
        courses = []
        notes = []
        warnings = []
    return WeekTimetable(
        week_no=week_no,
        total_weeks=20,
        monday=monday,
        courses=courses,
        notes=notes,
        warnings=warnings,
    )




def make_exam_schedule() -> ExamSchedule:
    """构造固定考试安排，供 /api/exams 与导出接口测试使用。"""
    return ExamSchedule(
        semester="2026-2027-1",
        semester_name="2026年秋季学期",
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

class FakeClient:
    """测试用 ``JwxtClient``：``valid=False`` 时所有请求抛 ``AuthError``。"""

    def __init__(self, cookie: str, *, valid: bool = True) -> None:
        self.cookie = cookie
        self.valid = valid
        self.closed = False
        self.requests: list[str] = []
        self.exam_empty = False

    def _check(self) -> None:
        if not self.valid:
            raise AuthError("Cookie 无效或已过期")

    def fetch_sjms_value(self) -> str:
        self._check()
        self.requests.append("sjms")
        return "SJMS-TEST"

    def fetch_home_info(self) -> HomeInfo:
        self._check()
        self.requests.append("home")
        return HomeInfo(
            student_id="255010609",
            student_name="测试同学",
            college="智能制造学院",
            major="机电一体化",
            week_no=11,
            total_weeks=20,
        )

    def fetch_week_html(self, rq: date) -> str:
        self._check()
        return "<html></html>"

    def fetch_week(self, rq: date) -> WeekTimetable:
        self._check()
        self.requests.append(f"week:{rq.isoformat()}")
        monday = rq - timedelta(days=rq.weekday())
        if monday == WEEK11_MONDAY:
            return make_week(11)
        if monday == WEEK11_MONDAY + timedelta(weeks=1):
            return make_week(12)
        raise NotInSemesterError("当前日期不在教学周历内")

    def fetch_exam_schedule(
        self, semester: str | None = None, exam_type: str | None = None
    ) -> ExamSchedule:
        self._check()
        self.requests.append(f"exams:{semester or ''}:{exam_type or ''}")
        if self.exam_empty:
            return ExamSchedule(
                semester=semester or "2026-2027-1",
                semester_name="2026年秋季学期",
                exam_type=exam_type or "",
            )
        return make_exam_schedule()

    def close(self) -> None:
        self.closed = True


class FakeQrSession:
    """测试用扫码会话（接口与 ``QrLoginSession`` 对齐）。"""

    def __init__(
        self,
        *,
        state: str = "starting",
        message: str = "",
        cookie: str | None = None,
        screenshot_bytes: bytes | None = TINY_PNG,
    ) -> None:
        self.state = state
        self.message = message
        self.cookie = cookie
        self.screenshot_bytes = screenshot_bytes
        self.screenshot_seq = 0
        self.start_calls = 0
        self.cancelled = False
        self.capture_calls = 0
        self.completed_with: str | None = None

    def start(self) -> None:
        self.start_calls += 1
        self.state = "starting" if self.state == "idle" else self.state

    def status(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "message": self.message,
            "screenshot_seq": self.screenshot_seq,
            "cookie": self.cookie,
            "elapsed_s": 1.5,
            "manual_capture": True,
            "can_capture": self.state == "waiting_scan",
        }

    def screenshot(self) -> bytes | None:
        return self.screenshot_bytes

    def capture_cookie(self, timeout: float = 8.0) -> str:
        """模拟用户点击「获取 Cookie」：未登录时抛错，已登录返回 Cookie 头。"""
        del timeout
        self.capture_calls += 1
        if not self.cookie:
            raise RuntimeError("未检测到 VPN 登录 Cookie：请先完成登录")
        return self.cookie

    def complete(self, cookie: str) -> None:
        self.cookie = cookie
        self.state = "success"
        self.message = "登录成功，已获取 Cookie。"
        self.completed_with = cookie

    def cancel(self) -> None:
        self.cancelled = True
        self.state = "cancelled"
        self.message = "已取消"

    def join(self, timeout: float | None = None) -> None:
        return None


def header_value(headers: dict[str, str], name: str) -> str:
    """大小写不敏感地取响应头。"""
    for key, value in headers.items():
        if key.lower() == name.lower():
            return value
    return ""


class ServerAPITests(unittest.TestCase):
    """本地 HTTP 服务接口集成测试。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.class_root = make_temp_dir("server-class")
        cls._old_env = {key: os.environ.get(key) for key in ("JWXT_CONFIG", "JWXT_DATA_DIR")}
        os.environ["JWXT_DATA_DIR"] = str(cls.class_root / "data")
        os.environ["JWXT_CONFIG"] = str(cls.class_root / "data" / "config.json")
        cls._default_client_factory = server.STATE.client_factory
        cls._default_qr_factory = server.STATE.qr_factory
        cls._server, cls._port = serve(port=0)
        cls._thread = threading.Thread(target=cls._server.serve_forever, daemon=True)
        cls._thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        server.STATE.reset_runtime()
        server.STATE.client_factory = cls._default_client_factory
        server.STATE.qr_factory = cls._default_qr_factory
        cls._server.shutdown()
        cls._server.server_close()
        cls._thread.join(timeout=5)
        server._reset_logging()
        for key, value in cls._old_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        shutil.rmtree(cls.class_root, ignore_errors=True)

    # ------------------------------------------------------------------ 准备
    def setUp(self) -> None:
        self.case_dir = make_temp_dir("server-case")
        self.addCleanup(shutil.rmtree, self.case_dir, True)
        os.environ["JWXT_DATA_DIR"] = str(self.case_dir / "data")
        os.environ["JWXT_CONFIG"] = str(self.case_dir / "data" / "config.json")
        server.STATE.reset_runtime()
        server.STATE.qr_factory = type(self)._default_qr_factory
        self.created = self.install_fake_factory()

    def install_fake_factory(self, *, valid: bool = True) -> list[FakeClient]:
        """安装返回 ``FakeClient`` 的工厂，返回已创建客户端列表。"""
        created: list[FakeClient] = []

        def factory(cookie: str) -> FakeClient:
            client = FakeClient(cookie, valid=valid and "expired" not in cookie)
            created.append(client)
            return client

        server.STATE.client_factory = factory  # type: ignore[assignment]
        return created

    def preset_cookie(self, cookie: str = VALID_COOKIE) -> None:
        """直接把 Cookie/学生信息写进当前测试的临时配置。"""
        config.save_config(
            {"cookie": config.normalize_cookie(cookie), "student": {"name": "测试同学", "id": "255010609"}}
        )

    # ------------------------------------------------------------------ HTTP
    def http(
        self,
        path: str,
        *,
        method: str = "GET",
        body: Any = None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], bytes]:
        """发一个 HTTP 请求，返回 ``(状态码, 响应头, 响应体)``。"""
        url = f"http://127.0.0.1:{self._port}{path}"
        request_headers = dict(headers or {})
        data: bytes | None = None
        if raw_body is not None:
            data = raw_body
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            request_headers.setdefault("Content-Type", "application/json")
        request = urllib.request.Request(url, data=data, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=15) as response:
                return response.status, dict(response.headers), response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, dict(exc.headers), exc.read()

    def http_json(
        self,
        path: str,
        *,
        method: str = "GET",
        body: Any = None,
        raw_body: bytes | None = None,
        headers: dict[str, str] | None = None,
    ) -> tuple[int, dict[str, str], Any]:
        """发请求并按 JSON 解析响应体。"""
        status, response_headers, raw = self.http(
            path, method=method, body=body, raw_body=raw_body, headers=headers
        )
        payload = json.loads(raw.decode("utf-8")) if raw else None
        return status, response_headers, payload

    @staticmethod
    def assert_error(payload: dict[str, Any], code: str) -> None:
        """断言统一 JSON 错误结构。"""
        assert payload is not None, "响应体为空"
        assert set(payload.keys()) == {"ok", "error", "message"}, payload
        assert payload["ok"] is False
        assert payload["error"] == code, payload
        assert isinstance(payload["message"], str) and payload["message"]

    # ------------------------------------------------------------- /api/status
    def test_status_without_cookie(self) -> None:
        status, headers, payload = self.http_json("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(header_value(headers, "Content-Type"), "application/json; charset=utf-8")
        self.assertTrue(payload["ok"])
        self.assertFalse(payload["cookie_configured"])
        self.assertEqual(payload["cookie_masked"], "")
        self.assertEqual(payload["base_url"], config.DEFAULT_BASE_URL)
        self.assertIsNone(payload["week"])
        self.assertEqual(payload["student"], {"name": "", "id": ""})
        self.assertEqual(payload["qr"]["state"], "idle")
        self.assertEqual(payload["qr"]["screenshot_seq"], 0)
        self.assertEqual(payload["reminder_minutes"], 15)
        # /api/status 不允许发起网络请求
        self.assertEqual(self.created, [])

    def test_status_reads_student_from_config(self) -> None:
        config.save_config({"student": {"name": "测试同学", "id": "255010609"}})
        status, _headers, payload = self.http_json("/api/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload["student"], {"name": "测试同学", "id": "255010609"})
        self.assertFalse(payload["cookie_configured"])

    def test_status_masks_short_cookie_values(self) -> None:
        """很短的 Cookie 值也不能在 /api/status 中露出明文（QA 验收要求）。"""
        self.preset_cookie("test=1; show_vpn=0")
        _status, headers, payload = self.http_json("/api/status")
        raw = json.dumps(payload, ensure_ascii=False)
        self.assertNotIn("test=1", raw)
        self.assertIn("test=***", payload["cookie_masked"])
        self.assertEqual(header_value(headers, "Content-Type"), "application/json; charset=utf-8")

    # ------------------------------------------------------------- /api/cookie
    def test_cookie_save_success(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", body={"cookie": "Cookie: " + VALID_COOKIE}
        )
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["week"], 11)
        self.assertEqual(payload["total_weeks"], 20)
        self.assertEqual(payload["courses"], 3)
        self.assertEqual(payload["student"], {"name": "测试同学", "id": "255010609"})
        # 配置写入的是清洗后的 Cookie（去掉了 "Cookie:" 前缀）
        saved = config.load_config()
        self.assertEqual(saved["cookie"], config.normalize_cookie(VALID_COOKIE))
        self.assertEqual(saved["student"]["name"], "测试同学")
        self.assertTrue(saved["updated_at"])
        # 客户端已关闭，且确实做了验证请求
        self.assertTrue(self.created)
        self.assertTrue(self.created[-1].closed)
        self.assertIn("home", self.created[-1].requests)
        # 状态卡随即可见，但不泄漏完整 Cookie
        _status, _headers, status_payload = self.http_json("/api/status")
        self.assertTrue(status_payload["cookie_configured"])
        self.assertEqual(status_payload["week"], 11)
        self.assertEqual(status_payload["total_weeks"], 20)
        self.assertEqual(status_payload["student"], {"name": "测试同学", "id": "255010609"})
        self.assertNotIn("0b47abcd1234efgh", json.dumps(status_payload, ensure_ascii=False))
        self.assertIn("wengine_vpn_ticketvpn_syucu_edu_cn", status_payload["cookie_masked"])

    def test_cookie_invalid_401(self) -> None:
        self.install_fake_factory(valid=False)
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", body={"cookie": VALID_COOKIE}
        )
        self.assertEqual(status, 401)
        self.assert_error(payload, "COOKIE_INVALID")
        self.assertEqual(payload["message"], "Cookie 无效或已过期，请重新获取")
        self.assertEqual(config.load_config()["cookie"], "")

    def test_cookie_network_error_500(self) -> None:
        def broken_factory(cookie: str) -> FakeClient:
            client = FakeClient(cookie)
            def boom() -> HomeInfo:
                raise server.NetworkError("连接超时")
            client.fetch_home_info = boom  # type: ignore[method-assign]
            return client

        server.STATE.client_factory = broken_factory  # type: ignore[assignment]
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", body={"cookie": VALID_COOKIE}
        )
        self.assertEqual(status, 500)
        self.assert_error(payload, "NETWORK_ERROR")

    def test_cookie_bad_json_400(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", raw_body=b"{not-a-json"
        )
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_REQUEST")

    def test_cookie_bad_utf8_400(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", raw_body=b"\xff\xfe\x00"
        )
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_REQUEST")

    def test_cookie_json_not_object_400(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", body=[1, 2, 3]
        )
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_REQUEST")

    def test_cookie_missing_field_400(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", body={"foo": "bar"}
        )
        self.assertEqual(status, 400)
        self.assert_error(payload, "COOKIE_FORMAT")

    def test_cookie_bad_format_400(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/cookie", method="POST", body={"cookie": "not a cookie at all"}
        )
        self.assertEqual(status, 400)
        self.assert_error(payload, "COOKIE_FORMAT")

    # ---------------------------------------------------------- /api/timetable
    def test_timetable_success(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json("/api/timetable?date=2026-11-04")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["week"], 11)
        self.assertEqual(payload["total_weeks"], 20)
        self.assertEqual(payload["monday"], "2026-11-02")
        self.assertEqual(payload["sunday"], "2026-11-08")
        self.assertEqual(len(payload["courses"]), 3)

        course = payload["courses"][0]
        self.assertEqual(course["name"], "机电认知实训")
        self.assertEqual(course["location"], "机电工程实训中心-五轴加工中心实训区")
        self.assertEqual(course["day"], 1)
        self.assertEqual(course["weekday"], "星期一")
        self.assertEqual(course["periods"], [1, 2, 3, 4, 5, 6, 7, 8])
        self.assertEqual(course["start"], "08:30")
        self.assertEqual(course["end"], "16:20")
        self.assertEqual(course["date"], "2026-11-02")
        self.assertEqual(course["attr"], "必修")
        self.assertEqual(course["credit"], "1")
        self.assertEqual(course["groups"], "")

        self.assertEqual(payload["notes"], [{"day": 3, "weekday": "星期三", "periods": [5, 6], "text": "***"}])
        self.assertEqual(payload["warnings"], ["示例警告：测试数据"])
        # 请求的是该周周一
        self.assertIn("week:2026-11-02", self.created[-1].requests)
        self.assertTrue(self.created[-1].closed)

    def test_timetable_without_cookie_401(self) -> None:
        status, _headers, payload = self.http_json("/api/timetable?date=2026-11-04")
        self.assertEqual(status, 401)
        self.assert_error(payload, "COOKIE_EXPIRED")

    def test_timetable_expired_cookie_401(self) -> None:
        self.preset_cookie(BAD_COOKIE)
        status, _headers, payload = self.http_json("/api/timetable?date=2026-11-04")
        self.assertEqual(status, 401)
        self.assert_error(payload, "COOKIE_EXPIRED")

    def test_timetable_bad_date_400(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json("/api/timetable?date=2026-13-99")
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_DATE")

    def test_timetable_not_in_semester_400(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json("/api/timetable?date=2027-01-15")
        self.assertEqual(status, 400)
        self.assert_error(payload, "NOT_IN_SEMESTER")

    # ------------------------------------------------------- /api/export.ics
    def test_export_single_week(self) -> None:
        self.preset_cookie()
        status, headers, raw = self.http("/api/export.ics?date=2026-11-04")
        self.assertEqual(status, 200)
        self.assertEqual(header_value(headers, "Content-Type"), "text/calendar; charset=utf-8")
        disposition = header_value(headers, "Content-Disposition")
        self.assertIn("attachment", disposition)
        self.assertIn('filename="kebiao.ics"', disposition)
        match = disposition.split("filename*=UTF-8''", 1)
        self.assertEqual(len(match), 2, disposition)
        filename = unquote(match[1])
        self.assertEqual(filename, "课表_第11周_2026-11-02.ics")

        text = raw.decode("utf-8")
        self.assertTrue(text.startswith("BEGIN:VCALENDAR\r\n"))
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))
        self.assertEqual(text.count("BEGIN:VEVENT"), 3)
        self.assertEqual(text.count("BEGIN:VALARM"), 3)
        self.assertIn("TRIGGER:-PT15M", text)
        self.assertIn("SUMMARY:机电认知实训", text)
        self.assertIn("DTSTART;TZID=Asia/Shanghai:20261102T083000", text)
        self.assertIn("第11周", text)
        # 全程 CRLF：去掉 CRLF 后不应再有裸 \n
        self.assertNotIn("\n", text.replace("\r\n", ""))

        exports_dir = Path(os.environ["JWXT_DATA_DIR"]) / "exports"
        saved_files = sorted(exports_dir.glob("*.ics"))
        self.assertEqual(len(saved_files), 1)
        self.assertEqual(saved_files[0].read_bytes(), raw)

    def test_export_future_weeks_stops_after_semester(self) -> None:
        self.preset_cookie()
        status, headers, raw = self.http("/api/export.ics?date=2026-11-04&future=3")
        self.assertEqual(status, 200)
        disposition = header_value(headers, "Content-Disposition")
        filename = unquote(disposition.split("filename*=UTF-8''", 1)[1])
        # 第 13 周不在教学周历内，自动停止 → 实际导出第 11-12 周
        self.assertEqual(filename, "课表_第11-12周_2026-11-02.ics")
        text = raw.decode("utf-8")
        self.assertEqual(text.count("BEGIN:VEVENT"), 5)
        self.assertIn("SUMMARY:高等数学", text)
        self.assertIn("SUMMARY:体育", text)
        self.assertIn("课表 第11-12周", text)

    def test_export_bad_future_400(self) -> None:
        self.preset_cookie()
        for value in ("21", "-1", "abc"):
            status, _headers, payload = self.http_json(
                f"/api/export.ics?date=2026-11-04&future={value}"
            )
            self.assertEqual(status, 400, value)
            self.assert_error(payload, "BAD_FUTURE")

    def test_export_without_cookie_401(self) -> None:
        status, _headers, payload = self.http_json("/api/export.ics?date=2026-11-04")
        self.assertEqual(status, 401)
        self.assert_error(payload, "COOKIE_EXPIRED")

    def test_export_bad_date_400(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json("/api/export.ics?date=oops")
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_DATE")

    def test_export_custom_reminder_and_disable(self) -> None:
        self.preset_cookie()
        status, _headers, raw = self.http("/api/export.ics?date=2026-11-04&reminder=30")
        self.assertEqual(status, 200)
        text = raw.decode("utf-8")
        self.assertEqual(text.count("BEGIN:VALARM"), 3)
        self.assertIn("TRIGGER:-PT30M", text)

        status, _headers, raw = self.http("/api/export.ics?date=2026-11-04&reminder=0")
        self.assertEqual(status, 200)
        self.assertNotIn("BEGIN:VALARM", raw.decode("utf-8"))

        # 合并考试导出时课表与考试都使用同一个提醒分钟数
        status, _headers, raw = self.http(
            "/api/export.ics?date=2026-11-02&future=0&exams=1&reminder=20"
        )
        self.assertEqual(status, 200)
        self.assertEqual(raw.decode("utf-8").count("TRIGGER:-PT20M"), 5)

    def test_export_bad_reminder_400(self) -> None:
        self.preset_cookie()
        for value in ("-1", "10081", "abc"):
            status, _headers, payload = self.http_json(
                f"/api/export.ics?date=2026-11-04&reminder={value}"
            )
            self.assertEqual(status, 400, value)
            self.assert_error(payload, "BAD_REMINDER")

    def test_exams_ics_custom_reminder(self) -> None:
        self.preset_cookie()
        status, _headers, raw = self.http("/api/exams.ics?reminder=45")
        self.assertEqual(status, 200)
        text = raw.decode("utf-8")
        self.assertEqual(text.count("BEGIN:VALARM"), 2)
        self.assertIn("TRIGGER:-PT45M", text)

    def test_settings_reminder_persists_and_applies(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json(
            "/api/settings", method="POST", body={"reminder_minutes": 25}
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["reminder_minutes"], 25)
        self.assertEqual(config.load_config()["reminder_minutes"], 25)

        _status, _headers, status_payload = self.http_json("/api/status")
        self.assertEqual(status_payload["reminder_minutes"], 25)

        status, _headers, raw = self.http("/api/export.ics?date=2026-11-04")
        self.assertEqual(status, 200)
        self.assertIn("TRIGGER:-PT25M", raw.decode("utf-8"))

        status, _headers, payload = self.http_json(
            "/api/settings", method="POST", body={"reminder_minutes": -1}
        )
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_REMINDER")

    # ------------------------------------------------------------- 静态文件
    def test_index_page(self) -> None:
        status, headers, raw = self.http("/")
        self.assertEqual(status, 200)
        self.assertEqual(header_value(headers, "Content-Type"), "text/html; charset=utf-8")
        text = raw.decode("utf-8")
        self.assertIn('<meta charset="utf-8">', text)
        self.assertIn("课表预览", text)
        self.assertIn("/static/app.js", text)
        self.assertIn("/static/style.css", text)
        # 不允许引用外部资源
        self.assertNotIn("http://", text)
        self.assertNotIn("https://", text)

    def test_static_assets(self) -> None:
        status, headers, raw = self.http("/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("text/javascript", header_value(headers, "Content-Type"))
        self.assertIn("function", raw.decode("utf-8"))
        status, headers, raw = self.http("/static/style.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", header_value(headers, "Content-Type"))
        self.assertIn("{", raw.decode("utf-8"))

    def test_static_path_traversal_404(self) -> None:
        status, _headers, payload = self.http_json("/static/%2e%2e/config.py")
        self.assertEqual(status, 404)
        self.assert_error(payload, "NOT_FOUND")

    def test_favicon_no_content(self) -> None:
        status, _headers, raw = self.http("/favicon.ico")
        self.assertEqual(status, 204)
        self.assertEqual(raw, b"")

    # --------------------------------------------------------------- 404/其他
    def test_unknown_api_404(self) -> None:
        status, headers, payload = self.http_json("/api/unknown")
        self.assertEqual(status, 404)
        self.assertEqual(header_value(headers, "Content-Type"), "application/json; charset=utf-8")
        self.assert_error(payload, "NOT_FOUND")

    def test_unknown_post_api_404(self) -> None:
        status, _headers, payload = self.http_json(
            "/api/unknown", method="POST", raw_body=b"{}"
        )
        self.assertEqual(status, 404)
        self.assert_error(payload, "NOT_FOUND")

    # ------------------------------------------------------------ 扫码接口
    def test_qr_status_idle(self) -> None:
        status, _headers, payload = self.http_json("/api/qr/status")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["qr"]["state"], "idle")
        self.assertEqual(payload["qr"]["message"], "")
        self.assertEqual(payload["qr"]["screenshot_seq"], 0)
        self.assertEqual(payload["qr"]["elapsed_s"], 0.0)
        status, _headers, raw = self.http("/api/qr/screen.png")
        self.assertEqual(status, 204)
        self.assertEqual(raw, b"")

    def test_qr_cancel_without_session(self) -> None:
        status, _headers, payload = self.http_json("/api/qr/cancel", method="POST", raw_body=b"")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["qr"]["state"], "idle")

    def test_qr_start_status_screenshot_cancel(self) -> None:
        fake = FakeQrSession(state="starting", message="正在启动登录窗口……")
        server.STATE.qr_factory = lambda: fake  # type: ignore[assignment,return-value]

        status, _headers, payload = self.http_json("/api/qr/start", method="POST", raw_body=b"")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["qr"]["state"], "starting")
        self.assertEqual(fake.start_calls, 1)

        fake.state = "waiting_scan"
        fake.message = "等待扫码登录……"
        fake.screenshot_seq = 1
        status, _headers, payload = self.http_json("/api/qr/status")
        self.assertEqual(status, 200)
        self.assertEqual(payload["qr"]["state"], "waiting_scan")
        self.assertEqual(payload["qr"]["message"], "等待扫码登录……")
        self.assertEqual(payload["qr"]["screenshot_seq"], 1)
        self.assertGreaterEqual(payload["qr"]["elapsed_s"], 0.0)

        status, headers, raw = self.http("/api/qr/screen.png")
        self.assertEqual(status, 200)
        self.assertEqual(header_value(headers, "Content-Type"), "image/png")
        self.assertEqual(header_value(headers, "Cache-Control"), "no-store")
        self.assertEqual(raw, TINY_PNG)

        status, _headers, payload = self.http_json("/api/qr/cancel", method="POST", raw_body=b"")
        self.assertEqual(status, 200)
        self.assertTrue(fake.cancelled)
        self.assertEqual(payload["qr"]["state"], "cancelled")

        _status, _headers, status_payload = self.http_json("/api/status")
        self.assertEqual(status_payload["qr"]["state"], "cancelled")

        # 取消后截图仍可读取（会话对象保留），但不会再轮询
        status, _headers, raw = self.http("/api/qr/screen.png")
        self.assertEqual(status, 200)
        self.assertEqual(raw, TINY_PNG)

    def test_qr_start_idempotent(self) -> None:
        fake = FakeQrSession(state="starting")
        server.STATE.qr_factory = lambda: fake  # type: ignore[assignment,return-value]
        first_status, _headers, first = self.http_json("/api/qr/start", method="POST", raw_body=b"")
        second_status, _headers, second = self.http_json("/api/qr/start", method="POST", raw_body=b"")
        self.assertEqual(first_status, 200)
        self.assertEqual(second_status, 200)
        self.assertEqual(first["qr"]["state"], "starting")
        self.assertEqual(second["qr"]["state"], "starting")
        self.assertEqual(fake.start_calls, 1)

    def test_qr_start_factory_failure_500(self) -> None:
        def broken_factory() -> FakeQrSession:
            raise RuntimeError("未找到 Chrome/Edge 浏览器")

        server.STATE.qr_factory = broken_factory  # type: ignore[assignment]
        status, _headers, payload = self.http_json("/api/qr/start", method="POST", raw_body=b"")
        self.assertEqual(status, 500)
        self.assert_error(payload, "QR_START_FAILED")

    def test_qr_screen_without_screenshot_204(self) -> None:
        fake = FakeQrSession(state="starting", screenshot_bytes=None)
        server.STATE.qr_factory = lambda: fake  # type: ignore[assignment,return-value]
        self.http_json("/api/qr/start", method="POST", raw_body=b"")
        status, headers, raw = self.http("/api/qr/screen.png")
        self.assertEqual(status, 204)
        self.assertEqual(raw, b"")
        self.assertEqual(header_value(headers, "Cache-Control"), "no-store")

    def test_qr_capture_saves_cookie_and_refreshes_week(self) -> None:
        """新流程：登录后不会自动获取，必须调用 /api/qr/capture 手动获取。"""
        fake = FakeQrSession(state="waiting_scan", message="等待登录", cookie=None)
        server.STATE.qr_factory = lambda: fake  # type: ignore[assignment,return-value]
        status, _headers, payload = self.http_json("/api/qr/start", method="POST", raw_body=b"")
        self.assertEqual(status, 200)
        self.assertEqual(payload["qr"]["state"], "waiting_scan")
        self.assertFalse(fake.cancelled, "start 后不应自动完成/关闭会话")

        # 尚未登录 → 手动获取失败 400，会话保持等待
        status, _headers, payload = self.http_json("/api/qr/capture", method="POST", raw_body=b"")
        self.assertEqual(status, 400)
        self.assert_error(payload, "QR_CAPTURE_FAILED")
        self.assertEqual(fake.state, "waiting_scan")

        # 用户在浏览器完成登录后，点击「获取 Cookie」→ 校验并保存
        fake.cookie = VALID_COOKIE
        status, _headers, payload = self.http_json("/api/qr/capture", method="POST", raw_body=b"{}")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["week"], 11)
        self.assertEqual(payload["courses"], 3)
        self.assertEqual(payload["student"], {"name": "测试同学", "id": "255010609"})
        self.assertEqual(payload["qr"]["state"], "success")
        self.assertEqual(fake.capture_calls, 2)
        self.assertEqual(fake.completed_with, config.normalize_cookie(VALID_COOKIE))
        self.assertEqual(config.load_config()["cookie"], config.normalize_cookie(VALID_COOKIE))

        _status, _headers, status_payload = self.http_json("/api/status")
        self.assertTrue(status_payload["cookie_configured"])
        self.assertEqual(status_payload["qr"]["state"], "success")
        self.assertNotIn("0b47abcd1234efgh", json.dumps(status_payload, ensure_ascii=False))

    def test_qr_capture_without_session_returns_400(self) -> None:
        status, _headers, payload = self.http_json("/api/qr/capture", method="POST", raw_body=b"{}")
        self.assertEqual(status, 400)
        self.assert_error(payload, "QR_NOT_RUNNING")

    # ------------------------------------------------------------- 考试安排
    def test_exams_requires_cookie(self) -> None:
        status, _headers, payload = self.http_json("/api/exams")
        self.assertEqual(status, 401)
        self.assert_error(payload, "COOKIE_EXPIRED")

    def test_exams_payload(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json("/api/exams")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["semester"], "2026-2027-1")
        self.assertEqual(payload["semester_name"], "2026年秋季学期")
        self.assertEqual(len(payload["exams"]), 2)
        first = payload["exams"][0]
        self.assertEqual(first["course_name"], "工程热力学")
        self.assertEqual(first["date"], "2026-12-17")
        self.assertEqual(first["weekday"], "星期四")
        self.assertEqual(first["start"], "17:00")
        self.assertEqual(first["end"], "18:30")
        self.assertEqual(first["location"], "业精楼B406")
        self.assertEqual(first["session"], "第一场")
        self.assertEqual(first["course_code"], "10302001")
        self.assertEqual(self.created[-1].requests[-1], "exams::")
        self.assertTrue(self.created[-1].closed)

    def test_exams_query_params_forwarded(self) -> None:
        self.preset_cookie()
        status, _headers, _payload = self.http_json("/api/exams?semester=2026-2027-1&type=3")
        self.assertEqual(status, 200)
        self.assertEqual(self.created[-1].requests[-1], "exams:2026-2027-1:3")

    def test_exams_bad_type_and_semester(self) -> None:
        self.preset_cookie()
        status, _headers, payload = self.http_json("/api/exams?type=9")
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_EXAM_TYPE")
        status, _headers, payload = self.http_json("/api/exams?semester=oops")
        self.assertEqual(status, 400)
        self.assert_error(payload, "BAD_SEMESTER")

    def test_export_combined_with_exams(self) -> None:
        self.preset_cookie()
        status, headers, raw = self.http("/api/export.ics?date=2026-11-02&future=0&exams=1")
        self.assertEqual(status, 200)
        self.assertIn("text/calendar", header_value(headers, "Content-Type"))
        text = raw.decode("utf-8")
        self.assertEqual(text.count("BEGIN:VEVENT"), 5)
        self.assertIn("SUMMARY:【考试】工程热力学", text)
        self.assertIn("SUMMARY:【考试】大学英语1(3)", text)
        self.assertIn("SUMMARY:机电认知实训", text)
        self.assertIn("考试安排", text)
        disposition = unquote(header_value(headers, "Content-Disposition"))
        self.assertIn("含考试.ics", disposition)
        self.assertTrue(text.endswith("END:VCALENDAR\r\n"))

    def test_export_without_exams_flag(self) -> None:
        self.preset_cookie()
        status, _headers, raw = self.http("/api/export.ics?date=2026-11-02&future=0")
        self.assertEqual(status, 200)
        text = raw.decode("utf-8")
        self.assertEqual(text.count("BEGIN:VEVENT"), 3)
        self.assertNotIn("【考试】", text)

    def test_export_exams_only(self) -> None:
        self.preset_cookie()
        status, headers, raw = self.http("/api/exams.ics")
        self.assertEqual(status, 200)
        self.assertIn("text/calendar", header_value(headers, "Content-Type"))
        text = raw.decode("utf-8")
        self.assertEqual(text.count("BEGIN:VEVENT"), 2)
        self.assertIn("SUMMARY:【考试】工程热力学", text)
        self.assertIn("考试提醒", text)
        disposition = unquote(header_value(headers, "Content-Disposition"))
        self.assertIn("考试安排_2026-2027-1.ics", disposition)
        saved = Path(os.environ["JWXT_DATA_DIR"]) / "exports" / "考试安排_2026-2027-1.ics"
        self.assertTrue(saved.is_file())

    def test_export_exams_empty_400(self) -> None:
        self.preset_cookie()
        created: list[FakeClient] = []

        def factory(cookie: str) -> FakeClient:
            client = FakeClient(cookie)
            client.exam_empty = True
            created.append(client)
            return client

        server.STATE.client_factory = factory  # type: ignore[assignment]
        status, _headers, payload = self.http_json("/api/exams.ics")
        self.assertEqual(status, 400)
        self.assert_error(payload, "NO_EXAMS")
        self.assertTrue(created and created[-1].closed)

    # ------------------------------------------------------------- 其他行为
    def test_dispatcher_error_does_not_leak_cookie(self) -> None:
        """访问日志写入 .data/app.log，但不能出现 Cookie 明文。"""
        self.preset_cookie()
        self.http_json("/api/timetable?date=2026-11-04")
        self.http_json("/api/status")
        log_path = type(self).class_root / "data" / "app.log"
        self.assertTrue(log_path.is_file())
        text = log_path.read_text(encoding="utf-8")
        self.assertIn("GET /api/status", text)
        self.assertNotIn("0b47abcd1234efgh", text)
        self.assertNotIn("wengine_vpn_ticketvpn_syucu_edu_cn", text)

    def test_bind_only_localhost(self) -> None:
        self.assertEqual(self._server.server_address[0], "127.0.0.1")
        self.assertEqual(self._server.server_address[1], self._port)

    def test_serve_port_retry_when_occupied(self) -> None:
        blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if sys.platform == "win32" and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            blocker.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        httpd = None
        case_data = os.environ["JWXT_DATA_DIR"]
        try:
            blocker.bind(("127.0.0.1", 0))
            blocker.listen(1)
            busy_port = blocker.getsockname()[1]
            if busy_port >= 65534:
                self.skipTest("随机端口过于靠后，跳过端口重试测试")
            # serve() 会按当前 JWXT_DATA_DIR 初始化 app.log；这里临时指回类级目录，
            # 避免日志文件句柄占用本用例的临时目录导致清理失败。
            os.environ["JWXT_DATA_DIR"] = str(type(self).class_root / "data")
            try:
                httpd, actual_port = serve(port=busy_port)
            finally:
                os.environ["JWXT_DATA_DIR"] = case_data
            self.assertGreaterEqual(actual_port, busy_port + 1)
            self.assertLessEqual(actual_port, busy_port + 19)
            self.assertEqual(httpd.server_address[1], actual_port)
        finally:
            if httpd is not None:
                httpd.server_close()
            blocker.close()


if __name__ == "__main__":
    unittest.main()
