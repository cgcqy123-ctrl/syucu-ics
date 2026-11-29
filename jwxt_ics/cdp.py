"""极简 Chrome DevTools Protocol（CDP）客户端。

实现方式：用 ``subprocess`` 启动用户本机默认浏览器或已安装的 Edge / Chrome（受控窗口 + 独立
``--user-data-dir``），轮询 ``http://127.0.0.1:<port>/json/version`` 直到调试端口
就绪，再从 ``/json/list`` 取页级 ``webSocketDebuggerUrl``，用
``websockets.sync.client`` 建立同步 WebSocket，调用 ``Network.getAllCookies``
读取包括 HttpOnly 在内的全部 Cookie，并可截图 / 执行 JS / 导航。

仅用于本地扫码登录场景，不适合无人值守或多实例并发使用。
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

try:  # Windows 注册表（读取系统默认浏览器）
    import winreg
except ImportError:  # pragma: no cover - 非 Windows 平台
    winreg = None  # type: ignore[assignment]
from pathlib import Path
from typing import Any

from websockets.exceptions import ConnectionClosed, WebSocketException
from websockets.sync.client import connect

from . import config

__all__ = ["CdpError", "find_browser", "CdpBrowser"]

#: 访问 DevTools HTTP 接口的单次超时（秒）。
_HTTP_TIMEOUT: float = 1.5
#: 浏览器启动后等待调试端口就绪的最长时间（秒）。
_READY_TIMEOUT: float = 25.0
#: 建立页级 WebSocket 的超时（秒）。
_CONNECT_TIMEOUT: float = 10.0
#: 关闭页级 WebSocket 的超时（秒）。
_CLOSE_TIMEOUT: float = 5.0
#: 页级 WebSocket 单帧最大字节数（大截图需要留足空间）。
_MAX_WS_SIZE: int = 50 * 1024 * 1024


class CdpError(Exception):
    """CDP 连接 / 命令失败。消息为中文，尽量包含可操作提示。"""


def _existing_file(path: str | None) -> str | None:
    """把路径展开环境变量后判断是否为已存在的文件，是则返回字符串路径。"""
    if not path:
        return None
    expanded = Path(os.path.expandvars(str(path))).expanduser()
    try:
        if expanded.is_file():
            return str(expanded)
    except OSError:
        return None
    return None


def _is_bundled_browser(browser: str) -> bool:
    """判断浏览器是否来自随 exe 内置的 vendor/chromium。"""
    text = str(browser).replace("\\", "/").lower()
    return "/vendor/chromium/" in text

def _bundled_browser_path() -> str | None:
    """返回随 exe 内置的 Chromium 可执行文件路径（没有则返回 None）。"""
    roots: list[Path] = []
    bundle_dir = getattr(sys, "_MEIPASS", None)
    if bundle_dir:
        roots.append(Path(bundle_dir))
    # 源码运行时也支持项目内 vendor/chromium 目录。
    roots.append(Path(__file__).resolve().parent.parent)
    for root in roots:
        for relative in (Path("vendor") / "chromium" / "chrome.exe",
                         Path("vendor") / "chromium" / "chrome-win64" / "chrome.exe"):
            candidate = root / relative
            found = _existing_file(str(candidate))
            if found:
                return found
    return None

def _default_browser_path() -> str | None:
    """读取 Windows 当前默认浏览器的可执行文件路径（非 Windows 返回 None）。"""
    if os.name != "nt" or winreg is None:
        return None
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice",
        ) as key:
            prog_id, _ = winreg.QueryValueEx(key, "ProgId")
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, rf"{prog_id}\shell\open\command") as key:
            command, _ = winreg.QueryValueEx(key, "")
    except OSError:
        return None
    text = str(command or "").strip()
    match = re.match(r'^"([^"]+)"|^(\S+)', text)
    if not match:
        return None
    return _existing_file(match.group(1) or match.group(2))


def _is_chromium_browser(browser: str) -> bool:
    """判断浏览器是否 Chromium 内核（只有这类浏览器支持 CDP 受控窗口）。"""
    name = Path(str(browser)).name.lower()
    return any(marker in name for marker in ("msedge", "chrome", "chromium", "brave", "vivaldi", "opera"))


def _versioned_browser_candidates(root: str, exe_name: str) -> list[str]:
    """在 root/<版本号>/<exe> 安装结构中按版本从新到旧列出可执行文件。"""
    if not root or not os.path.isdir(root):
        return []
    found: list[tuple[tuple[int, ...], str]] = []
    try:
        entries = os.listdir(root)
    except OSError:
        return []
    for name in entries:
        if not re.fullmatch(r"\d+(?:\.\d+)+", name):
            continue
        candidate = os.path.join(root, name, exe_name)
        if os.path.isfile(candidate):
            try:
                version = tuple(int(part) for part in name.split("."))
            except ValueError:
                continue
            found.append((version, candidate))
    return [candidate for _version, candidate in sorted(found, reverse=True)]


def find_browser() -> str | None:
    """按优先级查找可用于扫码登录的浏览器可执行文件。

    顺序：
    1. 环境变量 JWXT_BROWSER（手动指定优先）；
    2. 随 exe 内置的 Chromium（vendor/chromium/chrome.exe）；
    3. Windows 系统默认浏览器（仅当它是 Edge / Chrome / Chromium 等 Chromium 内核）；
    4. 系统已安装的 Edge（含 EdgeCore/<版本>/msedge.exe 安装方式）；
    5. 系统已安装的 Chrome；
    6. PATH 中的 msedge / chrome / chromium。

    不直接调用 WebView2 Runtime：msedgewebview2.exe 必须由宿主程序创建
    WebView2 控件才能工作，不能作为独立浏览器启动。
    """
    env_path = _existing_file(os.environ.get("JWXT_BROWSER", "").strip())
    if env_path:
        return env_path

    # 内置 Chromium 优先：版本固定，不受目标电脑是否安装浏览器影响。
    bundled = _bundled_browser_path()
    if bundled:
        return bundled

    default_browser = _default_browser_path()
    if default_browser and _is_chromium_browser(default_browser):
        return default_browser

    program_files_x86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
    program_files = os.environ.get("ProgramFiles", r"C:\Program Files")
    local_appdata = os.environ.get("LOCALAPPDATA", "")

    candidates: list[str] = []
    candidates.extend(_versioned_browser_candidates(
        os.path.join(program_files_x86, "Microsoft", "EdgeCore"), "msedge.exe"))
    candidates.extend(_versioned_browser_candidates(
        os.path.join(program_files, "Microsoft", "EdgeCore"), "msedge.exe"))
    candidates.extend([
        os.path.join(program_files_x86, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(program_files, "Microsoft", "Edge", "Application", "msedge.exe"),
        os.path.join(local_appdata, "Microsoft", "Edge", "Application", "msedge.exe") if local_appdata else "",
        os.path.join(program_files, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(program_files_x86, "Google", "Chrome", "Application", "chrome.exe"),
        os.path.join(local_appdata, "Google", "Chrome", "Application", "chrome.exe") if local_appdata else "",
    ])
    for candidate in candidates:
        found = _existing_file(candidate)
        if found:
            return found

    for name in ("msedge", "msedge.exe", "chrome", "chrome.exe", "chromium", "chromium.exe"):
        found = shutil.which(name)
        if found:
            return found
    return None

class CdpBrowser:
    """一个受控浏览器窗口 + 页级 CDP 连接。

    典型用法::

        browser = CdpBrowser()
        browser.start("https://vpn.syucu.edu.cn/login")
        try:
            cookies = browser.cookies()
        finally:
            browser.stop()

    调试/测试用法：``launch=False`` 或设置环境变量 ``JWXT_CDP_PORT`` 时不会启动
    任何进程，直接连接已存在的调试端口（例如 mock CDP 服务器）。
    """

    def __init__(
        self,
        *,
        browser_path: str | None = None,
        port: int | None = None,
        profile_dir: Path | None = None,
        launch: bool = True,
    ) -> None:
        self._browser_path = browser_path
        self._port = port
        self._profile_dir = Path(profile_dir) if profile_dir is not None else None
        self._launch = launch
        self._process: subprocess.Popen[bytes] | None = None
        self._ws: Any = None
        self._ws_stack: contextlib.ExitStack | None = None
        self._lock = threading.RLock()
        self._next_id = 0
        self._started = False
        self._closed = False
        self._url = ""
        self._launch_log: Any = None
        self._launch_log_path: Path | None = None
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    # ------------------------------------------------------------------ 属性
    @property
    def port(self) -> int | None:
        """实际使用的 CDP 调试端口。"""
        return self._port

    @property
    def pid(self) -> int | None:
        """受控浏览器进程 PID（仅自己启动时有值）。"""
        process = self._process
        return process.pid if process is not None else None

    @property
    def started(self) -> bool:
        """是否已完成 start()。"""
        return self._started

    # -------------------------------------------------------------- 生命周期
    def start(self, url: str) -> None:
        """启动浏览器（或连接已有调试端口）并建立页级 CDP 连接。"""
        if not url:
            raise CdpError("必须提供要打开的页面地址（url 不能为空）")
        with self._lock:
            if self._closed:
                raise CdpError("CDP 客户端已关闭，请重新创建 CdpBrowser 实例")
            if self._started:
                raise CdpError("CDP 客户端已启动，请勿重复调用 start()")
            env_port = os.environ.get("JWXT_CDP_PORT", "").strip()
            if env_port:
                # 环境变量存在：只连接已有端口（可测试性 / 调试用），绝不启动进程
                self._port = self._parse_port(env_port)
                connect_only = True
            else:
                connect_only = not self._launch
            if connect_only:
                if self._port is None:
                    raise CdpError(
                        "连接已有浏览器时必须指定 CDP 端口：请传 port=... 或设置环境变量 JWXT_CDP_PORT"
                    )
                self._port = self._parse_port(self._port)
            elif self._port is None:
                self._port = self._find_free_port()
            else:
                self._port = self._parse_port(self._port)
            self._url = url
            try:
                if connect_only:
                    self._ensure_existing_port()
                else:
                    self._launch_browser(url)
                self._ws = self._connect_page(url)
                self.call("Network.enable")
                self.call("Page.enable")
                self._ensure_page_url(url)
                self._started = True
            except Exception:
                self.stop()
                raise

    def stop(self) -> None:
        """关闭 WebSocket 并清理浏览器进程树（可重复调用）。"""
        with self._lock:
            self._closed = True
            self._ws = None
            ws_stack, self._ws_stack = self._ws_stack, None
            process, self._process = self._process, None
        if ws_stack is not None:
            try:
                ws_stack.close()
            except Exception:  # noqa: BLE001 - 关闭失败不影响后续清理
                pass
        try:
            self._kill_process_tree(process)
        finally:
            self._close_launch_log()

    def is_alive(self) -> bool:
        """浏览器是否仍在运行。

        Edge 可能把启动参数转交给后台进程后退出启动器；此时 Popen.poll()
        会显示已退出，但浏览器与 CDP 端口仍然正常。因此启动器退出后还要探测
        调试端口，避免误判为“浏览器窗口已被关闭”。
        """
        if self._closed:
            return False
        if self._ws is not None:
            return True
        process = self._process
        if process is None:
            return False
        if process.poll() is None:
            return True
        try:
            self._http_json("/json/version", timeout=0.8)
            return True
        except (OSError, ValueError, TimeoutError):
            return False

    # -------------------------------------------------------------- CDP 调用
    def call(self, method: str, **params: Any) -> dict:
        """同步调用一个 CDP 命令，返回 ``result`` 字典（忽略事件消息）。"""
        with self._lock:
            return self._call_locked(method, params)

    def _call_locked(self, method: str, params: dict[str, Any]) -> dict:
        if self._closed:
            raise CdpError("CDP 客户端已关闭，无法继续调用命令")
        ws = self._ws
        if ws is None:
            raise CdpError("CDP 尚未连接，请先调用 start()")
        self._next_id += 1
        message_id = self._next_id
        payload: dict[str, Any] = {"id": message_id, "method": method}
        if params:
            payload["params"] = params
        try:
            ws.send(json.dumps(payload, ensure_ascii=False))
            while True:
                raw = ws.recv()
                try:
                    data = json.loads(raw)
                except (TypeError, ValueError):
                    continue
                if not isinstance(data, dict) or data.get("id") != message_id:
                    continue  # 事件消息或无关响应，忽略
                if "error" in data:
                    error = data.get("error") or {}
                    detail = error.get("message", error) if isinstance(error, dict) else error
                    raise CdpError(f"CDP 命令 {method} 失败：{detail}")
                result = data.get("result")
                return result if isinstance(result, dict) else {}
        except CdpError:
            raise
        except ConnectionClosed as exc:
            raise CdpError("浏览器调试连接已断开（浏览器窗口可能已被关闭），请重新开始扫码登录") from exc
        except (OSError, WebSocketException) as exc:
            raise CdpError(f"CDP 命令 {method} 发送/接收失败：{exc}") from exc

    def cookies(self, urls: list[str] | None = None) -> list[dict]:
        """读取浏览器 Cookie（``Network.getAllCookies``，包含 HttpOnly）。"""
        if urls:
            result = self.call("Network.getCookies", urls=[str(item) for item in urls])
        else:
            result = self.call("Network.getAllCookies")
        items = result.get("cookies")
        if not isinstance(items, list):
            return []
        return [item for item in items if isinstance(item, dict)]

    def cookie_header(self, domain_suffix: str = "vpn.syucu.edu.cn") -> str:
        """把域名匹配的 Cookie 拼成 ``a=b; c=d`` 形式的请求头。

        匹配规则：Cookie 域名等于目标域名、是目标域名的子域，或者是目标域名的
        父域（浏览器会把父域 Cookie 一并发给子域），忽略 path 差异。
        """
        suffix = (domain_suffix or "").strip().lower().lstrip(".")
        parts: list[str] = []
        for cookie in self.cookies():
            domain = str(cookie.get("domain") or "").lower().lstrip(".")
            if suffix and not (
                domain == suffix
                or domain.endswith("." + suffix)
                or suffix.endswith("." + domain)
            ):
                continue
            name = str(cookie.get("name") or "")
            if not name:
                continue
            parts.append(f"{name}={cookie.get('value', '')}")
        return "; ".join(parts)

    def screenshot(self, *, clip: bool = False) -> bytes:
        """截取当前页面，返回 PNG 字节。

        ``clip=True`` 时尽量截取整页（超出视口部分），失败则退回视口截图。
        """
        params: dict[str, Any] = {"format": "png"}
        if clip:
            clip_params = self._full_page_clip()
            if clip_params is not None:
                params["clip"] = clip_params
                params["captureBeyondViewport"] = True
        result = self.call("Page.captureScreenshot", **params)
        data = result.get("data")
        if not isinstance(data, str) or not data:
            raise CdpError("浏览器截图失败：Page.captureScreenshot 未返回图像数据")
        try:
            return base64.b64decode(data)
        except (ValueError, TypeError) as exc:
            raise CdpError("浏览器截图失败：返回的图像数据不是合法 base64") from exc

    def evaluate(self, expression: str) -> Any:
        """在页面里执行 JS 表达式并返回其值（``returnByValue``）。"""
        result = self.call(
            "Runtime.evaluate",
            expression=expression,
            returnByValue=True,
            awaitPromise=True,
        )
        exception = result.get("exceptionDetails")
        if exception:
            text = ""
            if isinstance(exception, dict):
                text = str(exception.get("text") or exception.get("exception", {}))
            raise CdpError(f"页面脚本执行失败：{text or '未知错误'}")
        inner = result.get("result")
        if isinstance(inner, dict):
            return inner.get("value")
        return None

    def navigate(self, url: str) -> None:
        """让页面导航到指定地址。"""
        result = self.call("Page.navigate", url=url)
        error_text = result.get("errorText")
        if error_text:
            raise CdpError(f"页面导航失败：{error_text}（{url}）")

    # -------------------------------------------------------------- 内部实现
    @staticmethod
    def _parse_port(value: int | str) -> int:
        try:
            port = int(value)
        except (TypeError, ValueError) as exc:
            raise CdpError(f"CDP 端口不是合法整数：{value!r}") from exc
        if not (1 <= port <= 65535):
            raise CdpError(f"CDP 端口超出范围（1-65535）：{port}")
        return port

    @staticmethod
    def _find_free_port() -> int:
        """让系统分配一个空闲的 TCP 端口（bind 0 后立即释放）。"""
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.bind(("127.0.0.1", 0))
            return int(sock.getsockname()[1])

    def _http_json(
        self,
        path: str,
        *,
        method: str = "GET",
        timeout: float = _HTTP_TIMEOUT,
    ) -> Any:
        """请求本地 DevTools HTTP 接口并解析 JSON。"""
        url = f"http://127.0.0.1:{self._port}{path}"
        request = urllib.request.Request(url, method=method)
        with self._opener.open(request, timeout=timeout) as response:
            raw = response.read()
        return json.loads(raw.decode("utf-8", errors="replace"))

    def _ensure_existing_port(self) -> None:
        """连接已有端口前先探测 ``/json/version``，失败给出可操作提示。"""
        try:
            self._http_json("/json/version", timeout=2.0)
        except (OSError, ValueError) as exc:
            raise CdpError(
                f"无法连接 CDP 调试端口 127.0.0.1:{self._port}。"
                f"请确认浏览器已用 --remote-debugging-port={self._port} 启动（{exc}）"
            ) from exc

    def _launch_browser(self, url: str) -> None:
        """启动浏览器进程并等待调试端口就绪；默认 profile 失败时换目录重试一次。"""
        browser = self._browser_path or find_browser()
        if not browser:
            env_hint = os.environ.get("JWXT_BROWSER", "").strip()
            extra = f"（环境变量 JWXT_BROWSER={env_hint!r} 指向的文件不存在）" if env_hint else ""
            raise CdpError(
                "未找到可用的 Chromium 内核浏览器（系统默认浏览器、Edge 或 Chrome），"
                f"或设置环境变量 JWXT_BROWSER 指向 msedge.exe / chrome.exe 的完整路径{extra}"
            )
        if not Path(browser).is_file():
            raise CdpError(f"浏览器路径不存在：{browser}，请检查环境变量 JWXT_BROWSER")

        default_profile = self._profile_dir is None
        self._profile_dir = self._profile_dir or (config.data_dir() / "chrome-profile")
        bundled = _is_bundled_browser(browser)
        profiles = [self._profile_dir]
        if default_profile:
            profiles.append(config.data_dir() / f"chrome-profile-{time.strftime('%Y%m%d-%H%M%S')}")
        last_hint = ""
        for profile in profiles:
            variants: list[tuple[tuple[str, ...], float]] = [((), _READY_TIMEOUT)]
            if bundled:
                # 受限环境（沙箱/远程桌面）下 Chromium 可能无法创建沙箱子进程：
                # 先用较短超时尝试正常沙箱，失败后立即用 --no-sandbox 重试。
                variants = [((), 8.0), (("--no-sandbox",), _READY_TIMEOUT)]
            for extra_args, ready_timeout in variants:
                last_hint = self._attempt_launch(browser, profile, url, extra_args, ready_timeout) or ""
                if not last_hint:
                    self._profile_dir = profile
                    return
        raise CdpError(
            (last_hint or "浏览器启动失败")
            + "。请确认浏览器未被安全软件/企业策略禁止远程调试，"
            "或手动关闭残留的浏览器进程后重试"
        )


    def _attempt_launch(self, browser: str, profile: Path, url: str, extra_args: tuple[str, ...] = (), ready_timeout: float = _READY_TIMEOUT) -> str | None:
        """尝试启动一次浏览器；成功返回 ``None``，失败返回中文错误提示并清理进程。"""
        try:
            profile.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            return f"无法创建浏览器用户数据目录 {profile}：{exc}"
        process = self._launch_process(browser, profile, url, extra_args)
        self._process = process
        if self._wait_for_devtools(ready_timeout):
            return None
        self._kill_process_tree(process)
        self._process = None
        hint = self._read_launch_stderr()
        return hint or (
            f"浏览器启动后 {ready_timeout:.0f} 秒内未能连接调试端口 "
            f"127.0.0.1:{self._port}（可能被安全软件或企业策略拦截）"
        )

    def _launch_process(self, browser: str, profile: Path, url: str, extra_args: tuple[str, ...] = ()) -> subprocess.Popen[bytes]:
        """用受控参数启动浏览器子进程。"""
        args = [
            browser,
            f"--remote-debugging-port={self._port}",
            f"--user-data-dir={profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--new-window",
            *extra_args,
            url,
        ]
        self._close_launch_log()
        log_path = config.data_dir() / "chrome-launch.log"
        stderr_target: Any = subprocess.DEVNULL
        try:
            self._launch_log = open(log_path, "w+b")
            stderr_target = self._launch_log
        except OSError:
            self._launch_log = None
        self._launch_log_path = log_path
        try:
            return subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=stderr_target,
            )
        except OSError as exc:
            raise CdpError(
                f"无法启动浏览器进程（{browser}）：{exc}。"
                "请确认浏览器已正确安装，且未被安全软件拦截"
            ) from exc

    def _wait_for_devtools(self, timeout: float = _READY_TIMEOUT) -> bool:
        """轮询 ``/json/version`` 直到调试端口可用或超时。

        Edge 可能退出启动器进程但把调试端口交给后台浏览器，所以这里的进程
        退出不再立即判定失败，而是继续等端口就绪直到超时。
        """
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                self._http_json("/json/version")
                return True
            except (OSError, ValueError, TimeoutError):
                time.sleep(0.25)
        return False

    def _read_launch_stderr(self) -> str:
        """读取浏览器启动日志末尾几行，作为错误提示补充信息。"""
        self._close_launch_log()
        path = self._launch_log_path
        if path is None:
            return ""
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        if not lines:
            return ""
        return "浏览器输出：" + " | ".join(lines[-3:])[:400]

    def _close_launch_log(self) -> None:
        log = self._launch_log
        self._launch_log = None
        if log is not None:
            try:
                log.close()
            except OSError:
                pass

    def _kill_process_tree(self, process: subprocess.Popen[bytes] | None) -> None:
        """强制结束浏览器进程树（Windows 用 ``taskkill /F /T``）。"""
        if process is None or process.poll() is not None:
            return
        pid = process.pid
        if os.name == "nt":
            try:
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(pid)],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=10,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError):
                pass
        else:
            try:
                process.terminate()
            except OSError:
                pass
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                process.kill()
                process.wait(timeout=3)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def _connect_page(self, url: str) -> Any:
        """找到页级 target 并建立 WebSocket 连接。"""
        target = self._pick_page_target(url)
        ws_url = target.get("webSocketDebuggerUrl")
        if not isinstance(ws_url, str) or not ws_url:
            target_id = target.get("id")
            if isinstance(target_id, str) and target_id:
                ws_url = f"ws://127.0.0.1:{self._port}/devtools/page/{target_id}"
        if not isinstance(ws_url, str) or not ws_url:
            raise CdpError("浏览器没有可用的页面调试目标（target），请重启浏览器后重试")
        # 用 ExitStack 托管连接上下文，避免长期连接在非 with 用法下触发弃用告警
        stack = contextlib.ExitStack()
        try:
            ws = stack.enter_context(
                connect(
                    ws_url,
                    max_size=_MAX_WS_SIZE,
                    open_timeout=_CONNECT_TIMEOUT,
                    close_timeout=_CLOSE_TIMEOUT,
                    proxy=None,
                )
            )
        except (OSError, TimeoutError, WebSocketException) as exc:
            stack.close()
            raise CdpError(f"无法连接浏览器调试 WebSocket（{ws_url}）：{exc}") from exc
        except Exception:
            stack.close()
            raise
        self._ws_stack = stack
        return ws

    def _ensure_page_url(self, url: str) -> None:
        """确保当前页面已经导航到目标地址。"""
        current = ""
        try:
            history = self.call("Page.getNavigationHistory")
            entries = history.get("entries") if isinstance(history, dict) else None
            index = history.get("currentIndex") if isinstance(history, dict) else None
            if isinstance(entries, list) and isinstance(index, int) and 0 <= index < len(entries):
                current = str(entries[index].get("url") or "")
        except CdpError:
            current = ""
        host = urllib.parse.urlsplit(url).hostname or ""
        if host and host in current:
            return
        try:
            self.call("Page.navigate", url=url)
        except CdpError as exc:
            raise CdpError(f"无法在浏览器中打开登录页：{exc}") from exc

    def _pick_page_target(self, url: str) -> dict:
        """从 ``/json/list`` 选一个页面 target；没有则用 ``/json/new`` 兜底创建。"""
        try:
            targets = self._http_json("/json/list")
        except (OSError, ValueError):
            targets = []
        pages: list[dict] = []
        if isinstance(targets, list):
            pages = [
                item
                for item in targets
                if isinstance(item, dict) and item.get("type") == "page"
            ]
        if pages:
            host = urllib.parse.urlsplit(url).hostname or ""
            if host:
                preferred = [
                    page
                    for page in pages
                    if host in str(page.get("url") or "")
                ]
                if preferred:
                    return preferred[0]
            return pages[0]

        encoded = urllib.parse.quote(url, safe="")
        created: Any = None
        try:
            created = self._http_json(f"/json/new?{encoded}", method="PUT")
        except (OSError, ValueError):
            try:
                created = self._http_json(f"/json/new?{encoded}", method="GET")
            except (OSError, ValueError) as exc:
                raise CdpError(
                    "浏览器没有可用的页面调试目标，且无法新建页面。"
                    "请关闭手动打开的浏览器窗口后重试"
                ) from exc
        if isinstance(created, dict) and created.get("type", "page") == "page":
            return created
        raise CdpError("浏览器未能返回有效的页级调试目标，请重启浏览器后重试")

    def _full_page_clip(self) -> dict[str, Any] | None:
        """取整页尺寸用于截图裁剪；拿不到时返回 ``None``（退回视口截图）。"""
        try:
            metrics = self.call("Page.getLayoutMetrics")
        except CdpError:
            return None
        size: Any = None
        for key in ("cssContentSize", "contentSize"):
            candidate = metrics.get(key)
            if isinstance(candidate, dict) and candidate.get("width") and candidate.get("height"):
                size = candidate
                break
        if size is None:
            return None
        return {
            "x": 0.0,
            "y": 0.0,
            "width": float(size["width"]),
            "height": float(size["height"]),
            "scale": 1.0,
        }
