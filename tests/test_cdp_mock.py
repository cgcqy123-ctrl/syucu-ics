"""mock CDP 测试：验证 CdpBrowser 协议逻辑与 QrLoginSession 各状态路径。

全部测试都不启动真实浏览器：
* CDP 协议逻辑连接 ``tests/mock_cdp_server.py`` 的本地假 CDP 服务器；
* 扫码状态机用 mock CDP 或注入的假 browser 对象驱动。

运行：``python -m unittest tests.test_cdp_mock -v``
"""

from __future__ import annotations

import os
import shutil
import sys
import time
import unittest
from pathlib import Path
from typing import Any, Callable
from unittest import mock

from jwxt_ics import cdp as cdp_module
from jwxt_ics import config
from jwxt_ics.cdp import CdpBrowser, CdpError, find_browser
from jwxt_ics.qrlogin import QrLoginError, QrLoginSession
from tests.mock_cdp_server import PNG_1X1, MockCdpServer

PROJECT_ROOT = Path(__file__).resolve().parent.parent

LOGIN_URL = "https://vpn.syucu.edu.cn/login"
TARGET_COOKIE = "wengine_vpn_ticketvpn_syucu_edu_cn"


def _target_cookies() -> list[dict[str, Any]]:
    """构造一组模拟登录成功后的浏览器 Cookie（含 HttpOnly 的 VPN 票据）。"""
    return [
        {
            "name": TARGET_COOKIE,
            "value": "token-abc123",
            "domain": ".vpn.syucu.edu.cn",
            "path": "/",
            "httpOnly": True,
            "secure": True,
        },
        {
            "name": "show_vpn",
            "value": "0",
            "domain": "vpn.syucu.edu.cn",
            "path": "/",
            "httpOnly": False,
            "secure": False,
        },
        {
            "name": "unrelated",
            "value": "x",
            "domain": ".example.com",
            "path": "/",
            "httpOnly": False,
            "secure": False,
        },
    ]


def _wait_for(
    predicate: Callable[[], Any],
    timeout: float = 10.0,
    interval: float = 0.02,
) -> Any:
    """轮询等待 predicate 返回真值；超时抛 AssertionError。"""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value:
            return value
        if time.monotonic() >= deadline:
            raise AssertionError(f"等待条件超时（{timeout:.1f}s）")
        time.sleep(interval)


def _wait_for_state(
    session: QrLoginSession,
    states: set[str],
    timeout: float = 10.0,
) -> dict[str, Any]:
    """等待扫码会话进入给定状态集合之一并返回状态快照。"""

    def check() -> dict[str, Any] | None:
        status = session.status()
        return status if status["state"] in states else None

    return _wait_for(check, timeout=timeout)


class EnvIsolationTest(unittest.TestCase):
    """确保测试不受宿主机 JWXT_* 环境变量影响的基础设施。"""

    def test_find_browser_env_override(self) -> None:
        with mock.patch.dict(os.environ, {"JWXT_BROWSER": sys.executable}, clear=False):
            found = find_browser()
        self.assertIsNotNone(found)
        self.assertTrue(os.path.samefile(str(found), sys.executable))

    def test_find_browser_invalid_env_does_not_crash(self) -> None:
        with mock.patch.dict(
            os.environ,
            {"JWXT_BROWSER": r"C:\definitely\missing\chrome.exe"},
            clear=False,
        ):
            found = find_browser()
        self.assertTrue(found is None or isinstance(found, str))

    def test_versioned_browser_candidates_newest_first(self) -> None:
        root = config.data_dir() / "test-tmp" / f"edgecore-{time.time_ns()}"
        try:
            for version in ("158.0.1.0", "159.0.2.0"):
                folder = root / version
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "msedge.exe").write_text("", encoding="utf-8")
            found = cdp_module._versioned_browser_candidates(str(root), "msedge.exe")
        finally:
            shutil.rmtree(root, ignore_errors=True)
        self.assertEqual(len(found), 2)
        self.assertTrue(found[0].endswith(r"159.0.2.0\msedge.exe"))
        self.assertTrue(found[1].endswith(r"158.0.1.0\msedge.exe"))

    def test_chromium_browser_detection(self) -> None:
        self.assertTrue(cdp_module._is_chromium_browser(r"C:\Program Files (x86)\Microsoft\EdgeCore\158.0\msedge.exe"))
        self.assertTrue(cdp_module._is_chromium_browser(r"C:\Program Files\Google\Chrome\Application\chrome.exe"))
        self.assertFalse(cdp_module._is_chromium_browser(r"C:\Program Files\Mozilla Firefox\firefox.exe"))

    def test_missing_browser_raises_cdp_error(self) -> None:
        browser = CdpBrowser()
        self.addCleanup(browser.stop)
        with mock.patch.dict(os.environ, {"JWXT_CDP_PORT": ""}, clear=False), mock.patch.object(
            cdp_module, "find_browser", return_value=None
        ):
            with self.assertRaises(CdpError) as ctx:
                browser.start(LOGIN_URL)
        message = str(ctx.exception)
        self.assertIn("未找到", message)
        self.assertIn("JWXT_BROWSER", message)


class MockCdpServerTestBase(unittest.TestCase):
    """每个测试起一个独立的 mock CDP 服务器，并清空 JWXT_* 环境变量。"""

    server: MockCdpServer

    def setUp(self) -> None:
        env_patch = mock.patch.dict(
            os.environ,
            {"JWXT_CDP_PORT": "", "JWXT_BROWSER": ""},
            clear=False,
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.server = MockCdpServer().start()
        self.addCleanup(self.server.stop)

    def make_browser(self, *, port: int | None = None) -> CdpBrowser:
        """创建并启动一个连接 mock CDP 的 CdpBrowser（launch=False）。"""
        browser = CdpBrowser(
            port=self.server.http_port if port is None else port,
            launch=False,
        )
        self.addCleanup(browser.stop)
        browser.start(LOGIN_URL)
        return browser


class CdpBrowserMockTest(MockCdpServerTestBase):
    """CdpBrowser 对 mock CDP 的协议行为。"""

    def test_connect_only_requires_port(self) -> None:
        browser = CdpBrowser(launch=False)
        self.addCleanup(browser.stop)
        with self.assertRaises(CdpError) as ctx:
            browser.start(LOGIN_URL)
        self.assertIn("端口", str(ctx.exception))

    def test_cookies_and_cookie_header(self) -> None:
        self.server.state.cookies = _target_cookies()
        browser = self.make_browser()

        cookies = browser.cookies()
        self.assertEqual(len(cookies), 3)
        target = next(item for item in cookies if item["name"] == TARGET_COOKIE)
        self.assertTrue(target["httpOnly"])

        header = browser.cookie_header()
        self.assertIn(f"{TARGET_COOKIE}=token-abc123", header)
        self.assertIn("show_vpn=0", header)
        self.assertNotIn("unrelated=x", header)

        # cookies(urls=...) 走 Network.getCookies 分支
        self.assertEqual(len(browser.cookies(urls=[LOGIN_URL])), 3)
        # 指定其它域名后缀时只取对应 Cookie
        self.assertEqual(browser.cookie_header("example.com"), "unrelated=x")

    def test_screenshot_returns_png_bytes(self) -> None:
        browser = self.make_browser()
        plain = browser.screenshot()
        self.assertEqual(plain, PNG_1X1)
        self.assertTrue(plain.startswith(b"\x89PNG\r\n\x1a\n"))
        # clip=True 会先取 Page.getLayoutMetrics 再截图
        self.assertEqual(browser.screenshot(clip=True), PNG_1X1)
        self.assertGreaterEqual(
            self.server.state.command_count("Page.captureScreenshot"), 2
        )

    def test_cookie_header_includes_parent_domain(self) -> None:
        # VPN 票据可能挂在父域（如 .syucu.edu.cn），发给 vpn.syucu.edu.cn 时必须带上
        self.server.state.cookies = [
            {
                "name": TARGET_COOKIE,
                "value": "parent-domain-token",
                "domain": ".syucu.edu.cn",
                "path": "/",
            }
        ]
        browser = self.make_browser()
        header = browser.cookie_header()
        self.assertIn(f"{TARGET_COOKIE}=parent-domain-token", header)

    def test_evaluate_and_navigate(self) -> None:
        browser = self.make_browser()
        self.assertEqual(browser.evaluate("1+1"), 2)
        browser.navigate("https://vpn.syucu.edu.cn/login?x=1")
        self.assertIn("https://vpn.syucu.edu.cn/login?x=1", self.server.state.navigate_urls)

    def test_network_and_page_enabled_on_start(self) -> None:
        self.make_browser()
        self.assertGreaterEqual(self.server.state.command_count("Network.enable"), 1)
        self.assertGreaterEqual(self.server.state.command_count("Page.enable"), 1)
        self.assertIn(LOGIN_URL, self.server.state.navigate_urls, "start() 应确保页面导航到登录地址")

    def test_env_cdp_port_connects_without_launching(self) -> None:
        # 环境变量 JWXT_CDP_PORT 存在时必须只连接、绝不启动浏览器；
        # 故意给一个不存在的 browser_path，若尝试启动会立刻报错。
        self.server.state.cookies = _target_cookies()
        with mock.patch.dict(os.environ, {"JWXT_CDP_PORT": str(self.server.http_port)}):
            browser = CdpBrowser(browser_path=r"C:\should-not-be-launched\chrome.exe")
            self.addCleanup(browser.stop)
            browser.start(LOGIN_URL)
        self.assertEqual(browser.port, self.server.http_port)
        self.assertIsNone(browser.pid)
        self.assertEqual(len(browser.cookies()), 3)

    def test_new_page_target_fallback(self) -> None:
        self.server.state.page_targets.clear()
        browser = self.make_browser()
        self.assertEqual(len(self.server.state.created_targets), 1)
        created = self.server.state.created_targets[0]
        self.assertTrue(created["url"].startswith("https://vpn.syucu.edu.cn"))
        self.assertTrue(created["webSocketDebuggerUrl"].startswith("ws://"))
        # 新建 target 后仍能正常发命令
        self.assertEqual(browser.evaluate("1+1"), 2)

    def test_stop_is_idempotent_and_rejects_calls(self) -> None:
        self.server.state.cookies = _target_cookies()
        browser = self.make_browser()
        browser.stop()
        browser.stop()
        self.assertFalse(browser.is_alive())
        with self.assertRaises(CdpError):
            browser.call("Network.getAllCookies")


class LaunchLogicTest(unittest.TestCase):
    """真实启动逻辑的纯代码路径测试（mock subprocess.Popen，绝不启动真实浏览器）。

    沙箱内无法启动 Chrome，因此在进程启动调用被 mock 的前提下，验证启动参数、
    默认 profile 失败后的换目录重试以及失败提示。
    """

    def setUp(self) -> None:
        env_patch = mock.patch.dict(
            os.environ,
            {"JWXT_CDP_PORT": "", "JWXT_BROWSER": ""},
            clear=False,
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)
        self.tmp_root = config.data_dir() / "test-tmp" / f"cdp-launch-{time.time_ns()}"
        self.tmp_root.mkdir(parents=True, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.tmp_root, True)

    def _make_fake_popen(self, launched_args: list[list[str]]) -> Callable[..., Any]:
        class _FakeProcess:
            pid = 4242

            def poll(self) -> None:
                return None

        def fake_popen(args: list[str], **kwargs: Any) -> _FakeProcess:
            launched_args.append(list(args))
            return _FakeProcess()

        return fake_popen

    def test_launch_args_and_profile_retry(self) -> None:
        launched: list[list[str]] = []
        browser = CdpBrowser(browser_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe")
        browser._port = 5999  # 模拟 start() 已选好空闲端口
        fake_popen = self._make_fake_popen(launched)
        try:
            with mock.patch.object(cdp_module.config, "data_dir", return_value=self.tmp_root), \
                    mock.patch.object(cdp_module.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(CdpBrowser, "_wait_for_devtools", side_effect=[False, True]), \
                    mock.patch.object(CdpBrowser, "_kill_process_tree", return_value=None):
                browser._launch_browser(LOGIN_URL)
                # 首次失败（默认 profile 可能被占用）→ 换 chrome-profile-<时间戳> 重试一次
                self.assertEqual(len(launched), 2)
                first, second = launched
                self.assertEqual(first[0], r"C:\Program Files\Google\Chrome\Application\chrome.exe")
                self.assertIn("--remote-debugging-port=5999", first)
                self.assertIn(f"--user-data-dir={self.tmp_root / 'chrome-profile'}", first)
                self.assertIn("--no-first-run", first)
                self.assertIn("--no-default-browser-check", first)
                self.assertIn("--new-window", first)
                self.assertEqual(first[-1], LOGIN_URL)
                # 重试时除 user-data-dir 外参数一致（端口复用）
                self.assertEqual(second[0], first[0])
                self.assertEqual(second[1], first[1])
                self.assertEqual(second[3:], first[3:])
                self.assertTrue(
                    second[2].startswith(f"--user-data-dir={self.tmp_root / 'chrome-profile-'}")
                )
                self.assertEqual(browser.port, 5999)
                self.assertEqual(browser.pid, 4242)
        finally:
            browser._process = None  # 假进程不参与真实 taskkill
            browser.stop()

    def test_bundled_browser_retries_without_sandbox(self) -> None:
        launched: list[list[str]] = []
        browser = CdpBrowser(browser_path=str(PROJECT_ROOT / "vendor" / "chromium" / "chrome.exe"))
        browser._port = 5998
        fake_popen = self._make_fake_popen(launched)
        try:
            with mock.patch.object(cdp_module.config, "data_dir", return_value=self.tmp_root), \
                    mock.patch.object(cdp_module.subprocess, "Popen", side_effect=fake_popen), \
                    mock.patch.object(CdpBrowser, "_wait_for_devtools", side_effect=[False, True]), \
                    mock.patch.object(CdpBrowser, "_kill_process_tree", return_value=None):
                browser._launch_browser(LOGIN_URL)
                self.assertEqual(len(launched), 2)
                self.assertNotIn("--no-sandbox", launched[0])
                self.assertIn("--no-sandbox", launched[1])
        finally:
            browser._process = None
            browser.stop()

    def test_explicit_profile_does_not_retry(self) -> None:
        launched: list[list[str]] = []
        explicit = self.tmp_root / "explicit-profile"
        browser = CdpBrowser(
            browser_path=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            profile_dir=explicit,
        )
        self.addCleanup(browser.stop)
        fake_popen = self._make_fake_popen(launched)
        with mock.patch.object(cdp_module.config, "data_dir", return_value=self.tmp_root), \
                mock.patch.object(cdp_module.subprocess, "Popen", side_effect=fake_popen), \
                mock.patch.object(CdpBrowser, "_wait_for_devtools", return_value=False), \
                mock.patch.object(CdpBrowser, "_kill_process_tree", return_value=None):
            with self.assertRaises(CdpError) as ctx:
                browser._launch_browser(LOGIN_URL)
            self.assertEqual(len(launched), 1)
            self.assertIn("调试端口", str(ctx.exception))
            browser.stop()


class _FakeBrowser:
    """假 browser 对象：用于测试"浏览器被用户关闭"等无法在 mock CDP 上直接模拟的路径。"""

    def __init__(self) -> None:
        self.alive = True
        self.stopped = False
        self.started_url = ""
        self.start_error: Exception | None = None

    def start(self, url: str) -> None:
        self.started_url = url
        if self.start_error is not None:
            raise self.start_error

    def is_alive(self) -> bool:
        return self.alive

    def cookies(self) -> list[dict[str, Any]]:
        return []

    def cookie_header(self, domain_suffix: str = "") -> str:
        return ""

    def screenshot(self) -> bytes:
        return PNG_1X1

    def evaluate(self, expression: str) -> Any:
        return None

    def navigate(self, url: str) -> None:
        return None

    def stop(self) -> None:
        self.stopped = True
        self.alive = False


class QrLoginMockTest(MockCdpServerTestBase):
    """QrLoginSession 在 mock CDP 上的各状态路径。"""

    def make_session(self, **kwargs: Any) -> QrLoginSession:
        options: dict[str, Any] = {
            "cdp_port": self.server.http_port,
            "poll_interval": 0.05,
            "screenshot_interval": 0.05,
            "timeout": 10.0,
        }
        options.update(kwargs)
        session = QrLoginSession(**options)
        self.addCleanup(session.cancel)
        return session

    def test_status_before_start(self) -> None:
        session = self.make_session()
        status = session.status()
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["screenshot_seq"], 0)
        self.assertIsNone(status["cookie"])
        self.assertIsNone(session.screenshot())

    def test_success_path(self) -> None:
        self.server.state.cookie_polls_before_ready = 2
        self.server.state.cookies = _target_cookies()
        session = self.make_session()
        session.start()
        status = _wait_for_state(session, {"success", "error", "cancelled"})
        self.assertEqual(status["state"], "success", status["message"])
        self.assertIsNotNone(status["cookie"])
        self.assertIn(f"{TARGET_COOKIE}=token-abc123", str(status["cookie"]))
        self.assertIn("show_vpn=0", str(status["cookie"]))
        self.assertGreaterEqual(status["screenshot_seq"], 1)
        png = session.screenshot()
        self.assertIsNotNone(png)
        assert png is not None
        self.assertTrue(png.startswith(b"\x89PNG"))
        # success 状态先于后台线程清理完成，轮询等待线程真正结束（避免全仓测试时的时序抖动）
        _wait_for(lambda: not session.is_running(), timeout=5.0)
        self.assertFalse(session.is_running())

    def test_success_with_parent_domain_cookie(self) -> None:
        cookies = _target_cookies()
        cookies[0]["domain"] = ".syucu.edu.cn"  # 票据挂在父域
        self.server.state.cookies = cookies
        session = self.make_session()
        session.start()
        status = _wait_for_state(session, {"success", "error", "cancelled"})
        self.assertEqual(status["state"], "success", status["message"])
        self.assertIn(f"{TARGET_COOKIE}=token-abc123", str(status["cookie"]))

    def test_verify_cookie_false_then_true(self) -> None:
        self.server.state.cookies = _target_cookies()
        verified: list[str] = []

        def verify_cookie(header: str) -> bool:
            verified.append(header)
            return len(verified) >= 2

        session = self.make_session(verify_cookie=verify_cookie)
        session.start()
        status = _wait_for_state(session, {"success", "error", "cancelled"})
        self.assertEqual(status["state"], "success", status["message"])
        self.assertGreaterEqual(len(verified), 2)
        self.assertIn(TARGET_COOKIE, verified[0])

    def test_timeout_path(self) -> None:
        session = self.make_session(timeout=0.4, poll_interval=0.05, screenshot_interval=0.1)
        session.start()
        status = _wait_for_state(session, {"success", "error", "cancelled"})
        self.assertEqual(status["state"], "error")
        self.assertIn("超时", status["message"])
        self.assertIsNotNone(session.screenshot())

    def test_cancel_path(self) -> None:
        session = self.make_session(timeout=30.0)
        session.start()
        _wait_for(lambda: session.status()["state"] == "waiting_scan")
        session.cancel()
        session.join(5.0)
        status = session.status()
        self.assertEqual(status["state"], "cancelled")
        self.assertIn("取消", status["message"])
        self.assertFalse(session.is_running())

    def test_start_is_idempotent(self) -> None:
        session = self.make_session(timeout=30.0)
        session.start()
        session.start()
        self.assertTrue(session.is_running())
        session.cancel()

    def test_browser_closed_detected(self) -> None:
        fake = _FakeBrowser()
        session = QrLoginSession(
            browser=fake,  # type: ignore[arg-type] - 测试注入的鸭子类型假对象
            poll_interval=0.05,
            screenshot_interval=0.05,
            timeout=30.0,
        )
        self.addCleanup(session.cancel)
        session.start()
        _wait_for(lambda: session.status()["state"] == "waiting_scan")
        fake.alive = False
        status = _wait_for_state(session, {"error", "success", "cancelled"})
        self.assertEqual(status["state"], "error")
        self.assertIn("关闭", status["message"])
        self.assertTrue(fake.stopped)

    def test_browser_start_error_reported(self) -> None:
        fake = _FakeBrowser()
        fake.start_error = CdpError("模拟：未找到 Chrome/Edge 浏览器")
        session = QrLoginSession(
            browser=fake,  # type: ignore[arg-type] - 测试注入的鸭子类型假对象
            poll_interval=0.05,
            screenshot_interval=0.05,
            timeout=5.0,
        )
        self.addCleanup(session.cancel)
        session.start()
        status = _wait_for_state(session, {"error", "success", "cancelled"})
        self.assertEqual(status["state"], "error")
        self.assertIn("未找到", status["message"])

    def test_invalid_timeout_rejected(self) -> None:
        with self.assertRaises(QrLoginError):
            QrLoginSession(timeout=0)
        with self.assertRaises(QrLoginError):
            QrLoginSession(poll_interval=0)