"""netclient.py 单元测试。

全部离线：通过注入 :class:`FakeSession`（``requests.Session`` 同接口替身）
返回 fixtures 里的真实响应样本或预置异常，**不访问真实网络、不使用真实 Cookie**。
"""

from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import requests

from jwxt_ics import config
from jwxt_ics.netclient import (
    AuthError,
    HomeInfo,
    JwxtClient,
    NetworkError,
    NotInSemesterError,
)

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
BASE = "https://vpn.syucu.edu.cn/https/test-app-prefix"
HOME_URL = BASE + "/jsxsd/framework/xsMain_new.jsp?t1=1"
KB_URL = BASE + "/jsxsd/framework/main_index_loadkb.jsp"
LOGIN_URL = "https://vpn.syucu.edu.cn/login"
FAKE_COOKIE = "wengine_vpn_ticketvpn_syucu_edu_cn=FAKE-TICKET-123; show_vpn=0"
SJMS = "ADD87381B10E4DCF998AF5598C5BFA08"
WEEK11_MONDAY = date(2026, 11, 2)


def _read_fixture(name: str) -> str:
    """读取 fixtures 下的真实 HTML 样本。"""
    return (FIXTURES / name).read_text(encoding="utf-8")


class FakeResponse:
    """最小 ``requests.Response`` 替身。"""

    def __init__(self, text: str = "", status_code: int = 200, url: str = "") -> None:
        self.content = text.encode("utf-8")
        self.status_code = status_code
        self.url = url


class FakeSession:
    """最小 ``requests.Session`` 替身：按顺序返回预置响应，或抛出预置异常。"""

    def __init__(self, responses: list[object] | None = None) -> None:
        self._responses: list[object] = list(responses or [])
        self.calls: list[dict[str, object]] = []
        self.headers: dict[str, str] = {}
        self.closed = False

    def get(self, url: str, **kwargs: object) -> FakeResponse:
        if not self._responses:
            raise AssertionError(f"未预期的请求：{url}")
        self.calls.append({"url": url, "kwargs": kwargs})
        response = self._responses.pop(0)
        if isinstance(response, BaseException):
            raise response
        assert isinstance(response, FakeResponse)
        return response

    def close(self) -> None:
        self.closed = True


def _client(
    session: FakeSession,
    *,
    base_url: str = BASE,
    sjms_value: str | None = SJMS,
    timeout: float = 25.0,
    cookie: str = FAKE_COOKIE,
) -> JwxtClient:
    """构造注入了假 Session 的客户端（默认显式给 sjms，避免无关请求）。"""
    return JwxtClient(
        cookie,
        base_url=base_url,
        sjms_value=sjms_value,
        timeout=timeout,
        session=session,  # type: ignore[arg-type]
    )


class SjmsValueTest(unittest.TestCase):
    """``fetch_sjms_value``：优先页面提取，失败回退默认常量。"""

    def test_explicit_value_needs_no_request(self) -> None:
        session = FakeSession()
        client = _client(session)
        self.assertEqual(client.fetch_sjms_value(), SJMS)
        self.assertEqual(session.calls, [])

    def test_extract_from_home_and_cache(self) -> None:
        session = FakeSession([FakeResponse(_read_fixture("xsMain_new_2026-11-04.html"), url=HOME_URL)])
        client = _client(session, sjms_value=None)
        self.assertEqual(client.fetch_sjms_value(), SJMS)
        self.assertEqual(client.fetch_sjms_value(), SJMS)
        self.assertEqual(len(session.calls), 1, "首页只应请求一次（结果缓存）")
        # fetch_home_info 复用缓存的首页 HTML，不再发请求。
        info = client.fetch_home_info()
        self.assertEqual(info.student_id, "255010609")
        self.assertEqual(len(session.calls), 1)

    def test_fallback_on_network_error(self) -> None:
        session = FakeSession([requests.ConnectionError("boom")])
        client = _client(session, sjms_value=None)
        self.assertEqual(client.fetch_sjms_value(), config.DEFAULT_SJMS_VALUE)

    def test_fallback_when_select_missing(self) -> None:
        session = FakeSession([FakeResponse("<html><body>没有时间模式</body></html>", url=HOME_URL)])
        client = _client(session, sjms_value=None)
        self.assertEqual(client.fetch_sjms_value(), config.DEFAULT_SJMS_VALUE)

    def test_fallback_when_auth_fails(self) -> None:
        session = FakeSession([FakeResponse(_read_fixture("loadkb_login_page_invalid.html"), url=LOGIN_URL)])
        client = _client(session, sjms_value=None)
        self.assertEqual(client.fetch_sjms_value(), config.DEFAULT_SJMS_VALUE)


class HomeInfoTest(unittest.TestCase):
    """``fetch_home_info``：学生信息/当前周次解析与 AuthError 判定。"""

    def test_parse_full_fixture(self) -> None:
        session = FakeSession([FakeResponse(_read_fixture("xsMain_new_2026-11-04.html"), url=HOME_URL)])
        info = _client(session).fetch_home_info()
        self.assertIsInstance(info, HomeInfo)
        self.assertEqual(info.student_id, "255010609")
        self.assertEqual(info.student_name, "佟禹泽")
        self.assertEqual(info.college, "机械工程学院")
        self.assertEqual(info.major, "机械设计制造及其自动化")
        self.assertEqual(info.week_no, 11)
        self.assertEqual(info.total_weeks, 20)
        self.assertEqual(
            session.calls[0]["url"], BASE + "/jsxsd/framework/xsMain_new.jsp"
        )
        self.assertEqual(session.calls[0]["kwargs"]["params"], {"t1": "1"})

    def test_auth_error_via_redirect_url(self) -> None:
        session = FakeSession(
            [FakeResponse(_read_fixture("loadkb_login_page_invalid.html"), url=LOGIN_URL)]
        )
        client = _client(session)
        with self.assertRaises(AuthError) as ctx:
            client.fetch_home_info()
        message = str(ctx.exception)
        self.assertIn("Cookie", message)
        self.assertIn("重新登录", message)
        self.assertNotIn("FAKE-TICKET-123", message, "异常信息不得泄漏 Cookie 值")

    def test_auth_error_via_login_marker_without_tab1(self) -> None:
        # 重定向后的 URL 看不出来，但页面含 login-nav-item 且没有 tab1 → AuthError。
        session = FakeSession(
            [FakeResponse(_read_fixture("loadkb_login_page_invalid.html"), url=HOME_URL)]
        )
        with self.assertRaises(AuthError):
            _client(session).fetch_home_info()

    def test_auth_error_via_jwxt_own_login_page(self) -> None:
        # VPN 会话失效时网关不 302，而是直接返回教务系统自身登录页（含 userAccount/LoginToXk，
        # 且没有 tab1、没有 login-nav-item）→ 也必须判为 AuthError，否则会误存无效 Cookie。
        session = FakeSession(
            [FakeResponse(_read_fixture("jwxt_login_page_stale.html"), url=HOME_URL)]
        )
        with self.assertRaises(AuthError) as ctx:
            _client(session).fetch_home_info()
        self.assertIn("重新登录", str(ctx.exception))

    def test_page_with_tab1_is_not_auth(self) -> None:
        # 非教学周页面含 tab1（还可能带“登录已失效”JS 干扰），不能误判为 AuthError。
        session = FakeSession(
            [FakeResponse(_read_fixture("loadkb_out_of_semester_2027-01-15.html"), url=HOME_URL)]
        )
        info = _client(session).fetch_home_info()
        self.assertIsInstance(info, HomeInfo)
        self.assertIsNone(info.week_no)

    def test_partial_fields_and_defaults(self) -> None:
        html = (
            '<div class="f14 blue middletopdwxxtit">学生姓名：</div>'
            '<div class="middletopdwxxcont">张三</div>'
        )
        session = FakeSession([FakeResponse(html, url=HOME_URL)])
        info = _client(session).fetch_home_info()
        self.assertEqual(info.student_name, "张三")
        self.assertEqual(info.student_id, "")
        self.assertEqual(info.college, "")
        self.assertIsNone(info.week_no)
        self.assertIsNone(info.total_weeks)


class WeekFetchTest(unittest.TestCase):
    """``fetch_week_html`` / ``fetch_week``：参数、AuthError、非教学周与网络错误。"""

    def test_fetch_week_ok(self) -> None:
        session = FakeSession(
            [
                FakeResponse(_read_fixture("xsMain_new_2026-11-04.html"), url=HOME_URL),
                FakeResponse(_read_fixture("loadkb_week11_2026-11-02.html"), url=KB_URL),
            ]
        )
        client = _client(session, sjms_value=None)
        timetable = client.fetch_week(date(2026, 11, 4))

        self.assertEqual(timetable.week_no, 11)
        self.assertEqual(timetable.total_weeks, 20)
        self.assertEqual(timetable.monday, WEEK11_MONDAY)
        self.assertEqual(len(timetable.courses), 14)

        self.assertEqual(len(session.calls), 2)
        kb_call = session.calls[1]
        self.assertEqual(kb_call["url"], KB_URL)
        kwargs = kb_call["kwargs"]
        self.assertEqual(kwargs["params"], {"rq": "2026-11-04", "sjmsValue": SJMS})
        self.assertIs(kwargs["verify"], False, "老式 VPN 必须 verify=False")
        self.assertEqual(kwargs["timeout"], 25.0)
        self.assertIs(kwargs["allow_redirects"], True)

    def test_fetch_week_html_returns_raw_html(self) -> None:
        session = FakeSession([FakeResponse(_read_fixture("loadkb_week11_2026-11-02.html"), url=KB_URL)])
        html = _client(session).fetch_week_html(WEEK11_MONDAY)
        self.assertIn('id="tab1"', html)
        self.assertEqual(session.calls[0]["url"], KB_URL)
        self.assertEqual(session.calls[0]["kwargs"]["params"]["rq"], "2026-11-02")

    def test_fetch_week_auth_error(self) -> None:
        session = FakeSession(
            [
                FakeResponse(_read_fixture("xsMain_new_2026-11-04.html"), url=HOME_URL),
                FakeResponse(_read_fixture("loadkb_login_page_invalid.html"), url=LOGIN_URL),
            ]
        )
        with self.assertRaises(AuthError):
            _client(session, sjms_value=None).fetch_week(WEEK11_MONDAY)

    def test_fetch_week_not_in_semester(self) -> None:
        session = FakeSession(
            [
                FakeResponse(_read_fixture("xsMain_new_2026-11-04.html"), url=HOME_URL),
                FakeResponse(
                    _read_fixture("loadkb_out_of_semester_2027-01-15.html"), url=KB_URL
                ),
            ]
        )
        with self.assertRaises(NotInSemesterError) as ctx:
            _client(session, sjms_value=None).fetch_week(date(2027, 1, 15))
        self.assertEqual(str(ctx.exception), "当前日期不在教学周历内")
        self.assertIsInstance(ctx.exception, NetworkError)

    def test_fetch_week_unparsable_page(self) -> None:
        session = FakeSession(
            [
                FakeResponse(_read_fixture("xsMain_new_2026-11-04.html"), url=HOME_URL),
                FakeResponse("<html><body>不是课表页</body></html>", url=KB_URL),
            ]
        )
        with self.assertRaises(NetworkError) as ctx:
            _client(session, sjms_value=None).fetch_week(WEEK11_MONDAY)
        self.assertNotIsInstance(ctx.exception, AuthError)
        self.assertIn("解析失败", str(ctx.exception))

    def test_http_500(self) -> None:
        session = FakeSession([FakeResponse("", status_code=500, url=HOME_URL)])
        with self.assertRaises(NetworkError) as ctx:
            _client(session).fetch_home_info()
        self.assertNotIsInstance(ctx.exception, AuthError)
        self.assertIn("500", str(ctx.exception))

    def test_timeout_wrapped_as_network_error(self) -> None:
        session = FakeSession([requests.Timeout("timed out")])
        with self.assertRaises(NetworkError) as ctx:
            _client(session).fetch_home_info()
        self.assertNotIsInstance(ctx.exception, AuthError)
        self.assertIn("失败", str(ctx.exception))

    def test_connection_error_wrapped_as_network_error(self) -> None:
        session = FakeSession([requests.ConnectionError("connection refused")])
        with self.assertRaises(NetworkError):
            _client(session).fetch_home_info()


class ClientSetupTest(unittest.TestCase):
    """会话头、Cookie、base_url、close 等构造/清理行为。"""

    def test_headers_and_cookie(self) -> None:
        session = FakeSession()
        _client(session)
        user_agent = session.headers.get("User-Agent", "")
        self.assertIn("Mozilla/5.0", user_agent)
        self.assertIn("Chrome", user_agent, "应使用桌面 Chrome UA")
        referer = session.headers.get("Referer", "")
        self.assertTrue(referer.startswith(BASE))
        self.assertIn("xsMain_new.jsp", referer)
        self.assertEqual(session.headers.get("Cookie"), FAKE_COOKIE)

    def test_no_cookie_header_when_empty(self) -> None:
        session = FakeSession()
        _client(session, cookie="")
        self.assertNotIn("Cookie", session.headers)

    def test_multiline_cookie_is_normalized(self) -> None:
        session = FakeSession()
        client = _client(session, cookie="Cookie: a=b;\r\n  c=d ;\n")
        self.assertEqual(client.cookie, "a=b; c=d")
        self.assertEqual(session.headers.get("Cookie"), "a=b; c=d")

    def test_default_base_url(self) -> None:
        session = FakeSession()
        client = JwxtClient(FAKE_COOKIE, session=session)  # type: ignore[arg-type]
        self.assertEqual(client.base_url, config.DEFAULT_BASE_URL)

    def test_base_url_trailing_slash_stripped(self) -> None:
        client = _client(FakeSession(), base_url=BASE + "/")
        self.assertEqual(client.base_url, BASE)

    def test_custom_timeout_propagated(self) -> None:
        session = FakeSession([FakeResponse(_read_fixture("loadkb_week11_2026-11-02.html"), url=KB_URL)])
        _client(session, timeout=3.5).fetch_week_html(WEEK11_MONDAY)
        self.assertEqual(session.calls[0]["kwargs"]["timeout"], 3.5)

    def test_injected_session_is_not_closed(self) -> None:
        session = FakeSession()
        client = _client(session)
        client.close()
        client.close()  # 幂等
        self.assertFalse(session.closed, "注入的 session 由调用方负责关闭")

    def test_owned_session_is_closed(self) -> None:
        session = FakeSession()
        with patch("jwxt_ics.netclient.requests.Session", return_value=session):
            client = JwxtClient(FAKE_COOKIE, base_url=BASE)
        client.close()
        client.close()  # 幂等
        self.assertTrue(session.closed)

    def test_context_manager(self) -> None:
        session = FakeSession()
        with _client(session) as client:
            self.assertIsInstance(client, JwxtClient)
        self.assertFalse(session.closed)


if __name__ == "__main__":
    unittest.main()
