# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['exe_entry.py'],
    pathex=[],
    binaries=[],
    datas=[('jwxt_ics/static', 'jwxt_ics/static'), ('vendor/chromium', 'vendor/chromium'), ('THIRD_PARTY_NOTICES.md', '.')],
    hiddenimports=['websockets.sync.client', 'websockets.sync.server'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'pytest'],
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
