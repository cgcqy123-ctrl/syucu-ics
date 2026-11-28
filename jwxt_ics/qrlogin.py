"""扫码登录会话：启动受控浏览器并轮询 CDP 获取 VPN Cookie。

设计要点：把「浏览器启动 + Cookie 轮询 + 截图」放进一个后台线程，GUI 线程只读
``status()`` / ``screenshot()`` 快照，因此不阻塞网页服务。测试时通过
``cdp_port``（连接 mock CDP）或注入 ``browser`` 对象，即可完全脱离真实浏览器。

两种取 Cookie 模式：

* ``auto_capture=True``（默认，命令行/兼容旧行为）：登录成功后自动捕获并校验 Cookie；
* ``auto_capture=False``（网页界面使用）：登录后**不会自动获取**，需要用户点击
  「获取 Cookie」按钮，调用 :meth:`QrLoginSession.capture_cookie` 手动触发读取。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Literal
from urllib.parse import urlsplit

from . import config
from .cdp import CdpBrowser, CdpError

__all__ = ["QrLoginError", "QrLoginSession"]

#: 会话状态。
QrState = Literal["idle", "starting", "waiting_scan", "success", "error", "cancelled"]

_TERMINAL_STATES: frozenset[str] = frozenset({"success", "error", "cancelled"})
#: Cookie 名称前缀：任何 ``wengine_vpn_ticket*`` 都视为 VPN 会话凭据。
_TICKET_PREFIX = "wengine_vpn_ticket"


class QrLoginError(Exception):
    """扫码登录流程失败（同步错误，例如初始化参数非法）。"""


class QrLoginSession:
    """一次扫码登录会话。

    用法::

        session = QrLoginSession()
        session.start()
        while session.status()["state"] in ("starting", "waiting_scan"):
            ...  # GUI 轮询状态与截图
        cookie = session.status()["cookie"]

    参数 ``cdp_port`` / ``browser`` / ``verify_cookie`` / ``timeout`` 主要供测试与
    集成使用：``cdp_port`` 指定时只连接该端口的已有浏览器（不启动任何进程）。
    """

    def __init__(
        self,
        *,
        login_url: str | None = None,
        target_cookie_name: str = config.DEFAULT_TARGET_COOKIE,
        verify_cookie: Callable[[str], bool] | None = None,
        browser: CdpBrowser | None = None,
        cdp_port: int | None = None,
        profile_dir: Path | None = None,
        timeout: float = config.DEFAULT_QR_TIMEOUT,
        poll_interval: float = 1.0,
        screenshot_interval: float = 1.5,
        auto_capture: bool = True,
    ) -> None:
        if timeout <= 0:
            raise QrLoginError("扫码登录超时时间必须大于 0 秒")
        if poll_interval <= 0:
            raise QrLoginError("Cookie 轮询间隔必须大于 0 秒")
        self.login_url: str = login_url or config.DEFAULT_LOGIN_URL
        self.target_cookie_name: str = target_cookie_name or config.DEFAULT_TARGET_COOKIE
        self._verify_cookie = verify_cookie
        self._browser: CdpBrowser | None = browser
        self._cdp_port = cdp_port
        self._profile_dir = Path(profile_dir) if profile_dir is not None else None
        self._timeout = float(timeout)
        self._poll_interval = float(poll_interval)
        self._screenshot_interval = float(screenshot_interval)
        self._auto_capture = bool(auto_capture)
        self._domain_suffix = urlsplit(self.login_url).hostname or "vpn.syucu.edu.cn"

        self._lock = threading.RLock()
        self._state: str = "idle"
        self._message: str = ""
        self._screenshot_seq = 0
        self._screenshot: bytes | None = None
        self._cookie: str | None = None
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._started_at = 0.0
        # 手动获取（auto_capture=False）时，由网页点击「获取 Cookie」触发：
        # 请求/完成事件与结果在轮询线程中处理，避免两个线程并发操作同一个 CDP 连接。
        self._capture_request = threading.Event()
        self._capture_done = threading.Event()
        self._capture_result: str | None = None
        self._capture_error: str = ""

    # ------------------------------------------------------------ 公开接口
    def start(self) -> None:
        """启动后台扫码会话（重复调用时若仍在运行则直接返回）。"""
        with self._lock:
            thread = self._thread
            if thread is not None and thread.is_alive():
                return
            self._state = "starting"
            self._message = "正在启动登录窗口……"
            self._screenshot_seq = 0
            self._screenshot = None
            self._cookie = None
            self._stop_event = threading.Event()
            self._started_at = time.monotonic()
            self._thread = threading.Thread(
                target=self._run,
                name="jwxt-qr-login",
                daemon=True,
            )
            self._thread.start()

    def status(self) -> dict[str, Any]:
        """返回线程安全的状态快照。"""
        with self._lock:
            elapsed = (time.monotonic() - self._started_at) if self._started_at else 0.0
            return {
                "state": self._state,
                "message": self._message,
                "screenshot_seq": self._screenshot_seq,
                "cookie": self._cookie,
                "elapsed_s": round(elapsed, 1),
                "manual_capture": not self._auto_capture,
                "can_capture": self._state == "waiting_scan" and not self._auto_capture,
            }

    def screenshot(self) -> bytes | None:
        """返回最近一次截图（PNG 字节），尚无截图时返回 ``None``。"""
        with self._lock:
            return self._screenshot

    def capture_cookie(self, timeout: float = config.DEFAULT_QR_CAPTURE_TIMEOUT) -> str:
        """手动获取：读取当前浏览器 Cookie 并返回 Cookie 头。

        仅在 ``auto_capture=False`` 模式下由网页的「获取 Cookie」按钮触发。
        读取动作在轮询线程内执行（浏览器 CDP 连接只被该线程使用），本方法等待结果。
        """
        with self._lock:
            if self._state in _TERMINAL_STATES:
                raise QrLoginError("登录窗口已关闭，请重新点击「扫码登录」")
            thread = self._thread
            if thread is None or not thread.is_alive():
                raise QrLoginError("登录窗口未启动或已关闭，请重新点击「扫码登录」")
            self._capture_result = None
            self._capture_error = ""
            self._capture_done.clear()
            self._capture_request.set()
        if not self._capture_done.wait(max(1.0, float(timeout))):
            raise QrLoginError("读取浏览器 Cookie 超时，请确认浏览器窗口仍打开后重试")
        with self._lock:
            result = self._capture_result
            error = self._capture_error
        if error:
            raise QrLoginError(error)
        if not result:
            raise QrLoginError(
                "未检测到 VPN 登录 Cookie：请先在浏览器窗口中完成扫码/账号登录，"
                "进入教务系统主页后再点击「获取 Cookie」"
            )
        return result

    def complete(self, cookie: str) -> None:
        """手动获取成功并已校验/保存后调用：置为 success 并关闭浏览器窗口。"""
        with self._lock:
            if self._state in _TERMINAL_STATES:
                return
            self._cookie = cookie
            self._state = "success"
            self._message = "登录成功，已获取 Cookie。"
        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)

    def cancel(self) -> None:
        """停止轮询、关闭浏览器并置为 cancelled（可重复调用）。"""
        self._stop_event.set()
        with self._lock:
            if self._state not in _TERMINAL_STATES:
                self._state = "cancelled"
                self._message = "扫码登录已取消"
        browser = self._browser
        if browser is not None:
            try:
                browser.stop()
            except Exception:  # noqa: BLE001 - 清理失败不应影响状态
                pass
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=5.0)
        with self._lock:
            if self._state not in _TERMINAL_STATES:
                self._state = "cancelled"
                self._message = "扫码登录已取消"

    def join(self, timeout: float | None = None) -> None:
        """等待后台线程结束。"""
        thread = self._thread
        if thread is not None:
            thread.join(timeout=timeout)

    def is_running(self) -> bool:
        """后台线程是否仍在运行。"""
        thread = self._thread
        return thread is not None and thread.is_alive()

    # ------------------------------------------------------------ 内部实现
    def _set_state(self, state: str, message: str) -> None:
        with self._lock:
            if self._state in _TERMINAL_STATES:
                return
            self._state = state
            self._message = message

    def _finish(self, state: str, message: str) -> None:
        """写入终态（success/error/cancelled）；已有终态时不再覆盖。"""
        with self._lock:
            if self._state in _TERMINAL_STATES:
                return
            self._state = state
            self._message = message

    def _run(self) -> None:
        """后台线程主体：启动浏览器 → 轮询 Cookie / 截图 → 写入终态。"""
        browser: Any = None
        try:
            browser = self._browser
            if browser is None:
                browser = CdpBrowser(
                    port=self._cdp_port,
                    profile_dir=self._profile_dir,
                    launch=self._cdp_port is None,
                )
                with self._lock:
                    self._browser = browser
            if self._stop_event.is_set():
                self._finish("cancelled", "扫码登录已取消")
                return
            browser.start(self.login_url)
            if self._auto_capture:
                self._set_state(
                    "waiting_scan",
                    "已打开系统默认浏览器窗口，请用今日校园扫码，进入【教务系统】并登录。登录成功后会自动获取 Cookie。",
                )
            else:
                self._set_state(
                    "waiting_scan",
                    "已打开系统默认浏览器窗口，请用今日校园扫码，进入【教务系统】并登录。进入教务系统主页后，"
                    "请回到本页点击「获取 Cookie」按钮。",
                )
            self._poll_loop(browser)
        except CdpError as exc:
            if self._stop_event.is_set():
                self._finish("cancelled", "扫码登录已取消")
            else:
                self._finish("error", str(exc))
        except Exception as exc:  # noqa: BLE001 - 后台线程必须兜底，避免静默崩溃
            if self._stop_event.is_set():
                self._finish("cancelled", "扫码登录已取消")
            else:
                self._finish("error", f"扫码登录失败：{exc}")
        finally:
            if browser is not None:
                try:
                    browser.stop()
                except Exception:  # noqa: BLE001 - 清理失败不影响结果
                    pass

    def _poll_loop(self, browser: Any) -> None:
        """轮询 Cookie（找 wengine_vpn_ticket*）与截图，直到成功/超时/取消。"""
        deadline = time.monotonic() + self._timeout
        last_screenshot = 0.0
        while not self._stop_event.is_set():
            now = time.monotonic()
            if now >= deadline:
                self._finish(
                    "error",
                    f"扫码登录超时（{int(self._timeout)} 秒），可重新扫码或手动粘贴 Cookie。",
                )
                return
            if not self._is_browser_alive(browser):
                self._finish(
                    "error",
                    "浏览器窗口已被关闭，扫码登录已取消。可重新点击扫码登录，或手动粘贴 Cookie。",
                )
                return
            if now - last_screenshot >= self._screenshot_interval:
                last_screenshot = now
                self._refresh_screenshot(browser)
                if self._stop_event.is_set():
                    break
            if self._capture_request.is_set():
                self._capture_request.clear()
                self._do_capture(browser)
                if self._stop_event.is_set():
                    break
                self._stop_event.wait(self._poll_interval)
                continue
            if not self._auto_capture:
                # 手动模式：不自动读取/校验 Cookie，等用户点击「获取 Cookie」
                self._stop_event.wait(self._poll_interval)
                continue
            try:
                cookies = browser.cookies()
            except CdpError as exc:
                if self._stop_event.is_set():
                    break
                self._finish("error", f"无法读取浏览器 Cookie：{exc}")
                return
            if self._stop_event.is_set():
                break
            try:
                header = self._build_cookie_header(browser, cookies)
            except Exception:  # noqa: BLE001 - 构造失败按未登录继续等待
                header = ""
            if header:
                with self._lock:
                    self._message = "已获取登录 Cookie，正在校验是否有效……"
                if self._verify(header):
                    with self._lock:
                        self._cookie = header
                    self._finish("success", "登录成功，已获取 Cookie。")
                    return
                with self._lock:
                    self._message = "已获取 Cookie 但校验未通过，继续等待登录……"
            self._stop_event.wait(self._poll_interval)
        self._finish("cancelled", "扫码登录已取消")

    def _is_browser_alive(self, browser: Any) -> bool:
        """判断浏览器是否还活着；对象不支持时视为存活。"""
        checker = getattr(browser, "is_alive", None)
        if callable(checker):
            try:
                return bool(checker())
            except Exception:  # noqa: BLE001 - 探测失败不阻断轮询
                return True
        return True

    def _refresh_screenshot(self, browser: Any) -> None:
        """更新最近截图与序号（失败静默忽略，不影响主流程）。"""
        try:
            png = browser.screenshot()
        except CdpError:
            return
        except Exception:  # noqa: BLE001 - 截图失败不致命
            return
        if not png:
            return
        with self._lock:
            self._screenshot = png
            self._screenshot_seq += 1

    def _do_capture(self, browser: Any) -> None:
        """在轮询线程内读取一次浏览器 Cookie（手动「获取 Cookie」）。"""
        url = self._browser_url(browser)
        if url:
            path = urlsplit(url).path.rstrip("/")
            if path.endswith("/login"):
                with self._lock:
                    self._capture_result = None
                    self._capture_error = (
                        "登录窗口仍停留在登录页：请先进入今日校园扫码，再进入【教务系统】用账号密码登录，"
                        "进入教务系统主页后再点击「获取 Cookie」"
                    )
                self._capture_done.set()
                return
        try:
            cookies = browser.cookies()
            header = self._build_cookie_header(browser, cookies)
        except CdpError as exc:
            with self._lock:
                self._capture_result = None
                self._capture_error = f"读取浏览器 Cookie 失败：{exc}"
            self._capture_done.set()
            return
        except Exception as exc:  # noqa: BLE001 - 任何读取异常都反馈给点击方
            with self._lock:
                self._capture_result = None
                self._capture_error = f"读取浏览器 Cookie 失败：{exc}"
            self._capture_done.set()
            return
        with self._lock:
            self._capture_result = header or None
            self._capture_error = (
                ""
                if header
                else "未检测到 VPN 登录 Cookie：请先在浏览器窗口中完成扫码/账号登录，"
                "看到 VPN 页面后再点击「获取 Cookie」"
            )
        self._capture_done.set()

    def _browser_url(self, browser: Any) -> str:
        """读取浏览器当前页面 URL（失败返回空串，不影响主流程）。"""
        evaluator = getattr(browser, "evaluate", None)
        if not callable(evaluator):
            return ""
        try:
            value = evaluator("location.href")
        except Exception:  # noqa: BLE001 - 探测失败按未知处理
            return ""
        return value if isinstance(value, str) else ""

    def _build_cookie_header(self, browser: Any, cookies: list[dict]) -> str:
        """找到目标 Cookie 后构造完整 Cookie 头；未找到返回空串。"""
        target = self.target_cookie_name.strip()
        matched_name = ""
        for cookie in cookies:
            if not isinstance(cookie, dict):
                continue
            name = str(cookie.get("name") or "")
            if name and (name == target or name.startswith(_TICKET_PREFIX)):
                matched_name = name
                break
        if not matched_name:
            return ""
        header = ""
        try:
            header = browser.cookie_header(self._domain_suffix)
        except (CdpError, TypeError, AttributeError):
            header = ""
        if header and f"{matched_name}=" in header:
            return header
        # 兜底：直接用轮询到的 Cookie 列表拼接（域名过滤可能漏掉父域 Cookie）
        parts = [
            f"{cookie.get('name')}={cookie.get('value', '')}"
            for cookie in cookies
            if isinstance(cookie, dict) and cookie.get("name")
        ]
        return "; ".join(parts)

    def _verify(self, header: str) -> bool:
        """调用外部校验回调；未提供回调视为通过。"""
        if self._verify_cookie is None:
            return True
        try:
            return bool(self._verify_cookie(header))
        except Exception as exc:  # noqa: BLE001 - 校验异常按未通过处理，继续等待
            with self._lock:
                self._message = f"Cookie 校验时出错，继续等待登录……（{exc}）"
            return False
