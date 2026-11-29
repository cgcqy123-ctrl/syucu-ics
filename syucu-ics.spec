# -*- mode: python ; coding: utf-8 -*-

import os
import wx as _wx

_WX_DIR = os.path.dirname(_wx.__file__)


a = Analysis(
    ['exe_entry.py'],
    pathex=[],
    binaries=[(os.path.join(_WX_DIR, 'WebView2Loader.dll'), 'wx')],
    datas=[('jwxt_ics/static', 'jwxt_ics/static'), ('vendor/chromium', 'vendor/chromium'), ('THIRD_PARTY_NOTICES.md', '.'), ('assets/syucu-ics.ico', 'assets')],
    hiddenimports=['websockets.sync.client', 'websockets.sync.server', 'wx', 'wx.html2'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'pytest', 'numpy', 'webview', 'clr', 'clr_loader', 'pythonnet', 'bottle'],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='syucu-ics',
    icon='assets/syucu-ics.ico',
    version='version_info.txt',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir='.data/pyi-runtime',
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
