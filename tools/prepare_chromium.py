"""准备内置 Chromium：从本机 Playwright 缓存复制，或自动下载 Playwright Chromium。

仅开发/打包时使用，不参与用户运行。
运行：python tools/prepare_chromium.py
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "vendor" / "chromium"
SKIP_DIRS = {"Dictionaries", "IwaKeyDistribution", "MEIPreload", "PrivacySandboxAttestationsPreloaded", "WidevineCdm", "First Run"}
SKIP_FILES = {"setup.exe", "chrome_proxy.exe", "notification_helper.exe", "elevated_tracing_service.exe", "elevation_service.exe", "chrome_pwa_launcher.exe"}


def _cache_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    return Path(base) / "ms-playwright" if base else Path.home() / "AppData" / "Local" / "ms-playwright"


def _find_source() -> Path | None:
    root = _cache_root()
    if not root.is_dir():
        return None
    candidates = sorted(root.glob("chromium-*/chrome-win64/chrome.exe"), reverse=True)
    return candidates[0].parent if candidates else None


def _install_playwright() -> None:
    try:
        import playwright  # noqa: F401
    except ImportError:
        subprocess.check_call([sys.executable, "-m", "pip", "install", "playwright"])
    subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])


def _copy_tree(src: Path) -> None:
    if DEST.exists():
        shutil.rmtree(DEST)
    DEST.mkdir(parents=True, exist_ok=True)
    for entry in src.iterdir():
        if entry.is_dir():
            if entry.name == "locales":
                (DEST / "locales").mkdir(exist_ok=True)
                for locale in ("zh-CN.pak", "en-US.pak"):
                    source = entry / locale
                    if source.is_file():
                        shutil.copy2(source, DEST / "locales" / locale)
                continue
            if entry.name in SKIP_DIRS:
                continue
            shutil.copytree(entry, DEST / entry.name)
        elif entry.name not in SKIP_FILES:
            shutil.copy2(entry, DEST / entry.name)


def main() -> int:
    source = _find_source()
    if source is None:
        print("本机没有 Playwright Chromium，正在安装…")
        _install_playwright()
        source = _find_source()
    if source is None:
        print("未找到 Playwright Chromium，安装失败", file=sys.stderr)
        return 1
    print(f"复制 {source} -> {DEST}")
    _copy_tree(source)
    print("完成：", DEST / "chrome.exe")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
