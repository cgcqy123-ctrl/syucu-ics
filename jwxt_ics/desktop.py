"""Windows 原生窗口封装：用 wxPython 的 WebView2 控件承载本地网页。

扫码登录仍复用项目内置的 Chromium 内核（见 :mod:`jwxt_ics.cdp`），
本模块只负责承载前端界面，不启动系统浏览器。
"""

from __future__ import annotations

import os
import sys
import time
import webbrowser
from pathlib import Path

__all__ = ["open_desktop_window", "is_desktop_available"]

APP_TITLE = "沈阳城市建设学院教务系统日程生成器"


def is_desktop_available() -> bool:
    """检查当前环境能否创建原生窗口。"""
    if os.name != "nt":
        return False
    try:
        import wx  # noqa: F401
        import wx.html2  # noqa: F401
    except Exception:
        return False
    try:
        return bool(wx.html2.WebView.IsBackendAvailable(wx.html2.WebViewBackendEdge))
    except Exception:
        return False


def _open_chromium_app(url: str) -> bool:
    """回退方案：用内置 Chromium 的 --app 模式打开无地址栏窗口。"""
    try:
        from .cdp import find_browser
        from .config import data_dir
    except Exception:
        return False
    browser = find_browser()
    if not browser:
        return False
    import subprocess

    profile = data_dir() / "ui-window-profile"
    base_args = [
        browser,
        "--app=" + url,
        "--user-data-dir=" + str(profile),
        "--window-size=1120,800",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate",
        "--lang=zh-CN",
    ]
    for extra in ([], ["--no-sandbox"]):
        try:
            process = subprocess.Popen(base_args + extra, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except Exception:
            return False
        time.sleep(4)
        if process.poll() is None:
            try:
                process.wait()
            except KeyboardInterrupt:
                process.terminate()
            return True
    return False


def _icon_path() -> Path | None:
    """打包后从 _MEIPASS 取图标，源码运行时从项目根目录取。"""
    base = getattr(sys, "_MEIPASS", None)
    root = Path(base) if base else Path(__file__).resolve().parent.parent
    target = root / "assets" / "syucu-ics.ico"
    return target if target.is_file() else None


def _configure_webview_user_data() -> None:
    """把 WebView2 用户数据放到程序数据目录，避免默认 AppData 缓存目录不可用。

    默认的 ``%LOCALAPPDATA%\\syucu-ics\\EBWebView`` 在某些机器上会残留锁或
    无法创建，导致 wx 的 WebView2 控件静默变成空白窗口；显式指定到
    ``.data/webview-profile``（退出时随数据目录清理）更可靠。
    """
    if os.environ.get("WEBVIEW2_USER_DATA_FOLDER"):
        return
    try:
        from .config import data_dir

        folder = data_dir() / "webview-profile"
        folder.mkdir(parents=True, exist_ok=True)
    except Exception:  # pragma: no cover - 数据目录不可用时交给 WebView2 默认值
        return
    os.environ["WEBVIEW2_USER_DATA_FOLDER"] = str(folder)


def _log_webview_error(message: str) -> None:
    """把 WebView2 错误写入日志/控制台（窗口模式下 stderr 可能为 None）。"""
    try:
        stream = sys.stderr or sys.stdout
        if stream is not None:
            print(message, file=stream, flush=True)
    except Exception:
        pass


class _WindowApp:
    """用 wx.App 承载一个带 WebView2 的窗口。"""

    def __init__(self, url: str) -> None:
        import wx
        import wx.html2

        self._wx = wx
        self._html2 = wx.html2
        self.url = url
        self.frame = None
        self.web = None
        self.loaded = False
        self.failed = False
        self.error_message = ""
        self._load_timer = None

    def run(self) -> int:
        wx = self._wx
        html2 = self._html2
        url = self.url
        owner = self

        class App(wx.App):
            def OnInit(self) -> bool:
                frame = wx.Frame(None, title=APP_TITLE, size=(1120, 800))
                frame.SetMinSize((900, 620))
                icon = _icon_path()
                if icon is not None:
                    frame.SetIcon(wx.Icon(str(icon)))
                backend = html2.WebViewBackendEdge
                web = html2.WebView.New(frame, backend=backend)
                sizer = wx.BoxSizer(wx.VERTICAL)
                sizer.Add(web, 1, wx.EXPAND)
                frame.SetSizer(sizer)
                frame.Layout()
                web.Bind(html2.EVT_WEBVIEW_NEWWINDOW, owner._on_new_window)
                web.Bind(html2.EVT_WEBVIEW_NAVIGATING, owner._on_navigating)
                web.Bind(html2.EVT_WEBVIEW_LOADED, owner._on_loaded)
                web.Bind(html2.EVT_WEBVIEW_ERROR, owner._on_error)
                web.LoadURL(url)
                owner.frame = frame
                owner.web = web
                frame.Show()
                owner._load_timer = wx.CallLater(8000, owner._on_load_timeout)
                return True

        app = App(False)
        app.MainLoop()
        return 0

    def _cancel_load_timer(self) -> None:
        if self._load_timer is not None:
            try:
                self._load_timer.Stop()
            except Exception:
                pass
            self._load_timer = None

    def _on_loaded(self, event: object) -> None:
        """页面加载完成：取消空白窗口兜底计时。"""
        del event
        self.loaded = True
        self._cancel_load_timer()

    def _on_error(self, event: object) -> None:
        """记录 WebView2 加载错误，等待超时兜底切换到 Chromium 窗口。"""
        message = _event_string(event)
        self.error_message = message
        _log_webview_error(f"[webview] 页面加载出错：{message}")

    def _on_load_timeout(self) -> None:
        """WebView2 初始化/加载超时：关闭空白窗口，外层回退到 Chromium。"""
        self._load_timer = None
        if self.loaded:
            return
        self.failed = True
        _log_webview_error(
            f"[webview] WebView2 加载超时，回退到内置 Chromium 窗口：{self.error_message or '无错误信息'}"
        )
        if self.frame is not None:
            try:
                self.frame.Close()
            except Exception:
                pass

    def _on_new_window(self, event: object) -> None:
        target = _event_url(event)
        if target:
            webbrowser.open(target)

    def _on_navigating(self, event: object) -> None:
        target = _event_url(event)
        if not target:
            return
        if target.startswith(("http://", "https://")) and "127.0.0.1" not in target:
            try:
                event.Veto()  # type: ignore[attr-defined]
            except Exception:
                pass
            webbrowser.open(target)


def _event_url(event: object) -> str:
    for name in ("GetURL", "GetString"):
        getter = getattr(event, name, None)
        if callable(getter):
            try:
                value = getter()
                if value:
                    return str(value)
            except Exception:
                continue
    return ""


def _event_string(event: object) -> str:
    getter = getattr(event, "GetString", None)
    if callable(getter):
        try:
            return str(getter() or "")
        except Exception:
            pass
    return ""


def open_desktop_window(url: str) -> None:
    """打开原生窗口并阻塞至窗口关闭。"""
    _configure_webview_user_data()
    if not is_desktop_available():
        if _open_chromium_app(url):
            return
        raise RuntimeError("当前环境不支持 WebView2 原生窗口（需要 wxPython 与 WebView2 运行时）")

    window = _WindowApp(url)
    window.run()
    if window.failed:
        if _open_chromium_app(url):
            return
        raise RuntimeError(
            "WebView2 页面加载失败"
            + (f"：{window.error_message}" if window.error_message else "（加载超时）")
        )
