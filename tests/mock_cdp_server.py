"""测试用 mock CDP 服务器（不启动真实浏览器）。

组成：

* 标准库 ``http.server`` 提供 DevTools HTTP 接口：
  ``GET /json/version``、``GET /json/list``、``PUT|GET /json/new``；
* ``websockets.sync.server`` 提供页级 WebSocket，响应测试所需的 CDP 命令：
  ``Network.enable`` / ``Page.enable`` / ``Network.getAllCookies`` /
  ``Network.getCookies`` / ``Page.captureScreenshot`` / ``Runtime.evaluate`` /
  ``Page.navigate`` / ``Page.getLayoutMetrics``。

两个服务都监听 ``127.0.0.1`` 的随机端口（HTTP 与 WS 可不同端口，``/json/list``
返回的 ``webSocketDebuggerUrl`` 会指向真实 WS 端口），因此可安全地并发运行。
"""

from __future__ import annotations

import base64
import json
import struct
import threading
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import unquote, urlsplit

from websockets.sync.server import Server as WsServer
from websockets.sync.server import serve as ws_serve

__all__ = ["PNG_1X1", "MockCdpState", "MockCdpServer"]


def _make_1x1_png() -> bytes:
    """用标准库现场生成一张合法的 1x1 黑色 PNG（避免硬编码 base64 出错）。"""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0)  # 1x1 RGB8
    raw = b"\x00" + b"\x00\x00\x00"  # 行过滤 0 + 一个黑色像素
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


#: mock 截图返回的 1x1 PNG。
PNG_1X1: bytes = _make_1x1_png()


class MockCdpState:
    """mock 浏览器状态：Cookie 列表、命令调用计数、可配置的前 N 次空 Cookie。"""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        #: 浏览器真实存在的 Cookie（Network.getAllCookies 原样返回）。
        self.cookies: list[dict[str, Any]] = []
        #: 前 N 次 getAllCookies 返回空列表（模拟"还未登录"），之后返回 cookies。
        self.cookie_polls_before_ready: int = 0
        #: getAllCookies/getCookies 实际被调用次数（mock 侧计数）。
        self.cookie_calls: int = 0
        #: 收到的 CDP 命令名列表（按顺序）。
        self.commands: list[str] = []
        #: Page.navigate 收到的 URL 列表。
        self.navigate_urls: list[str] = []
        #: Runtime.evaluate 固定返回值。
        self.evaluate_value: Any = 2
        #: Page.captureScreenshot 返回的 PNG 字节。
        self.screenshot_png: bytes = PNG_1X1
        #: 当前页面 target id 列表；置空可测试 ``/json/new`` 兜底逻辑。
        self.page_targets: list[str] = ["PAGE-1"]
        #: 通过 /json/new 创建的 target 记录。
        self.created_targets: list[dict[str, Any]] = []

    def command_count(self, method: str) -> int:
        """某条 CDP 命令被调用的次数。"""
        with self.lock:
            return sum(1 for item in self.commands if item == method)

    def reset_command_log(self) -> None:
        """清空命令与导航记录（Cookie 计数也一并清零）。"""
        with self.lock:
            self.commands.clear()
            self.navigate_urls.clear()
            self.cookie_calls = 0


class MockCdpServer:
    """同时提供 DevTools HTTP 接口与 CDP WebSocket 的假浏览器。"""

    def __init__(self, state: MockCdpState | None = None, host: str = "127.0.0.1") -> None:
        self.state = state if state is not None else MockCdpState()
        self.host = host
        self.http_port: int = 0
        self.ws_port: int = 0
        self._httpd: ThreadingHTTPServer | None = None
        self._ws_server: WsServer | None = None
        self._threads: list[threading.Thread] = []

    # ------------------------------------------------------------ 生命周期
    def start(self) -> "MockCdpServer":
        """启动 WS 与 HTTP 服务（都监听随机端口），可重复调用。"""
        if self._ws_server is not None or self._httpd is not None:
            return self
        self._start_ws()
        self._start_http()
        return self

    def _start_ws(self) -> None:
        self._ws_server = ws_serve(self._handle_ws, self.host, 0)
        self.ws_port = int(self._ws_server.socket.getsockname()[1])
        thread = threading.Thread(
            target=self._ws_server.serve_forever,
            name="mock-cdp-ws",
            daemon=True,
        )
        thread.start()
        self._threads.append(thread)

    def _start_http(self) -> None:
        httpd = ThreadingHTTPServer((self.host, 0), _MockHttpHandler)
        httpd.daemon_threads = True
        httpd.mock = self  # type: ignore[attr-defined]
        self._httpd = httpd
        self.http_port = int(httpd.server_address[1])
        thread = threading.Thread(
            target=lambda: httpd.serve_forever(poll_interval=0.02),
            name="mock-cdp-http",
            daemon=True,
        )
        thread.start()
        self._threads.append(thread)

    def stop(self) -> None:
        """停止 HTTP / WS 服务（可重复调用）。"""
        httpd, self._httpd = self._httpd, None
        if httpd is not None:
            try:
                httpd.shutdown()
            except Exception:  # noqa: BLE001 - 已停止时忽略
                pass
            try:
                httpd.server_close()
            except Exception:  # noqa: BLE001
                pass
        ws_server, self._ws_server = self._ws_server, None
        if ws_server is not None:
            try:
                ws_server.shutdown()
            except Exception:  # noqa: BLE001 - 关闭竞态时忽略
                pass
        for thread in self._threads:
            thread.join(timeout=3.0)
        self._threads.clear()

    def __enter__(self) -> "MockCdpServer":
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    # ------------------------------------------------------------ HTTP 数据
    @property
    def http_base(self) -> str:
        """DevTools HTTP 接口根地址。"""
        return f"http://{self.host}:{self.http_port}"

    def version_info(self) -> dict[str, Any]:
        """/json/version 响应内容。"""
        return {
            "Browser": "MockChrome/1.0",
            "Protocol-Version": "1.3",
            "User-Agent": "MockChrome/1.0",
            "webSocketDebuggerUrl": f"ws://{self.host}:{self.ws_port}/devtools/browser/mock",
        }

    def _target_dict(self, target_id: str, url: str = "about:blank") -> dict[str, Any]:
        return {
            "id": target_id,
            "type": "page",
            "title": "mock login page",
            "url": url,
            "webSocketDebuggerUrl": f"ws://{self.host}:{self.ws_port}/devtools/page/{target_id}",
        }

    def targets_info(self) -> list[dict[str, Any]]:
        """/json/list 响应内容（只含 page target）。"""
        with self.state.lock:
            target_ids = list(self.state.page_targets)
        return [self._target_dict(target_id) for target_id in target_ids]

    def create_target(self, url: str) -> dict[str, Any]:
        """/json/new 创建新页面 target。"""
        with self.state.lock:
            target_id = f"PAGE-{len(self.state.page_targets) + 1}"
            self.state.page_targets.append(target_id)
            target = self._target_dict(target_id, url or "about:blank")
            self.state.created_targets.append(target)
        return target

    # ------------------------------------------------------------ WS 数据
    def _handle_ws(self, websocket: Any) -> None:
        """处理一条页级 WebSocket 连接。"""
        try:
            for raw in websocket:
                reply = self._handle_command(raw)
                if reply is not None:
                    websocket.send(json.dumps(reply, ensure_ascii=False))
        except Exception:  # noqa: BLE001 - 客户端断开等，测试服务器静默退出即可
            return

    def _handle_command(self, raw: Any) -> dict[str, Any] | None:
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", errors="replace")
        try:
            message = json.loads(raw)
        except (TypeError, ValueError):
            return None
        if not isinstance(message, dict):
            return None
        message_id = message.get("id")
        method = str(message.get("method") or "")
        params = message.get("params")
        if not isinstance(params, dict):
            params = {}
        with self.state.lock:
            self.state.commands.append(method)
        result = self.dispatch(method, params)
        if message_id is None:
            return None
        return {"id": message_id, "result": result}

    def dispatch(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        """按 CDP 方法名生成响应 result。"""
        if method in ("Network.enable", "Page.enable", "Page.setLifecycleEventsEnabled"):
            return {}
        if method in ("Network.getAllCookies", "Network.getCookies"):
            return {"cookies": self._current_cookies()}
        if method == "Page.captureScreenshot":
            data = base64.b64encode(self.state.screenshot_png).decode("ascii")
            return {"data": data}
        if method == "Runtime.evaluate":
            return {"result": {"type": "number", "value": self.state.evaluate_value}}
        if method == "Page.navigate":
            url = str(params.get("url") or "")
            with self.state.lock:
                self.state.navigate_urls.append(url)
            return {"frameId": "FRAME-1", "loaderId": "LOAD-1"}
        if method == "Page.getLayoutMetrics":
            content_size = {"x": 0, "y": 0, "width": 1280, "height": 800}
            return {
                "layoutViewport": content_size,
                "contentSize": content_size,
                "cssContentSize": content_size,
            }
        return {}

    def _current_cookies(self) -> list[dict[str, Any]]:
        """按"前 N 次为空"的配置返回 Cookie。"""
        with self.state.lock:
            self.state.cookie_calls += 1
            ready = self.state.cookie_calls > self.state.cookie_polls_before_ready
            source = self.state.cookies if ready else []
            return [dict(cookie) for cookie in source]


class _MockHttpHandler(BaseHTTPRequestHandler):
    """DevTools HTTP 接口的极简实现。"""

    server_version = "MockCDP/1.0"
    sys_version = ""

    @property
    def mock(self) -> MockCdpServer:
        return self.server.mock  # type: ignore[attr-defined]

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 覆盖基类签名
        """静默访问日志（测试输出保持干净）。"""
        return

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    @staticmethod
    def _new_target_url(path: str) -> str:
        """从 ``/json/new?<url>`` 或 ``/json/new?url=<url>`` 中取出目标 URL。"""
        query = urlsplit(path).query
        if not query:
            return "about:blank"
        if query.startswith("url="):
            query = query[len("url="):]
        return unquote(query)

    def do_GET(self) -> None:  # noqa: N802 - 基类要求的方法名
        path = urlsplit(self.path).path
        if path == "/json/version":
            self._send_json(self.mock.version_info())
        elif path == "/json/list":
            self._send_json(self.mock.targets_info())
        elif path == "/json/new":
            self._send_json(self.mock.create_target(self._new_target_url(self.path)))
        else:
            self._send_json({"error": "not found", "path": path}, status=404)

    def do_PUT(self) -> None:  # noqa: N802 - 基类要求的方法名
        path = urlsplit(self.path).path
        if path == "/json/new":
            self._send_json(self.mock.create_target(self._new_target_url(self.path)))
        else:
            self._send_json({"error": "not found", "path": path}, status=404)
