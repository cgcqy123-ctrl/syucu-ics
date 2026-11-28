"""PyInstaller 打包入口：双击 exe 启动本地网页服务（无控制台窗口）。

用法（与源码运行一致）：
    双击 exe                        -> 启动网页服务并自动打开浏览器
    syucu-ics.exe check             -> 检查 Cookie（会附加/打开控制台输出）
    syucu-ics.exe export --future 3 -> 命令行导出 ICS
"""

from __future__ import annotations

import multiprocessing
import os
import sys

import jwxt_ics.updater

from jwxt_ics.cli import main


def _setup_windows_stdio() -> None:
    """窗口模式 exe 没有标准输出：GUI 写日志，命令行参数则附加到控制台。"""
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return
    if sys.stdout is not None and sys.stderr is not None:
        return

    import ctypes

    kernel32 = ctypes.windll.kernel32
    if len(sys.argv) > 1:
        attached = bool(kernel32.AttachConsole(-1))
        if not attached:
            kernel32.AllocConsole()
        try:
            sys.stdout = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            sys.stderr = open("CONOUT$", "w", encoding="utf-8", errors="replace", buffering=1)
            sys.stdin = open("CONIN$", "r", encoding="utf-8", errors="replace")
        except OSError:
            pass
        return

    try:
        from jwxt_ics.config import data_dir

        sys.stdout = open(data_dir() / "app.log", "a", encoding="utf-8", errors="replace", buffering=1)
        sys.stderr = sys.stdout
    except OSError:
        pass


if __name__ == "__main__":
    _setup_windows_stdio()
    multiprocessing.freeze_support()
    sys.exit(main(sys.argv[1:]))
