"""PyInstaller 打包入口：双击 exe 时启动本地网页服务。

用法（与源码运行一致）：
    双击 exe                        -> 启动网页服务并自动打开浏览器
    jwxt-ics.exe check              -> 检查 Cookie
    jwxt-ics.exe export --future 3  -> 命令行导出 ICS
"""

from __future__ import annotations

import multiprocessing
import sys

import jwxt_ics.updater

from jwxt_ics.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main(sys.argv[1:]))
