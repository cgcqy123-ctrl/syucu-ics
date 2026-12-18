"""配置与 Cookie 文本处理。

配置文件默认位于数据目录 ``.data/config.json``：

* 源码运行时：项目根目录下 ``.data/``；
* 打包成单文件 exe 运行时：exe 同目录下 ``.data/``（若不可写则回退到
  ``%LOCALAPPDATA%\\syucu-ics\\.data``）。

可用环境变量 ``JWXT_CONFIG`` 覆盖配置文件路径、``JWXT_DATA_DIR`` 覆盖数据目录（测试用）。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT: Path = Path(__file__).resolve().parent.parent

DEFAULT_BASE_URL: str = (
    "https://vpn.syucu.edu.cn/https/"
    "77726476706e69737468656265737421fae00f8f3e256b45300d8db9d6562d"
)
DEFAULT_SJMS_VALUE: str = "ADD87381B10E4DCF998AF5598C5BFA08"
DEFAULT_LOGIN_URL: str = "https://vpn.syucu.edu.cn/login"
DEFAULT_TIMEZONE: str = "Asia/Shanghai"
DEFAULT_TARGET_COOKIE: str = "wengine_vpn_ticketvpn_syucu_edu_cn"
#: 扫码登录窗口最长保持时间（秒）：今日校园扫码 + 教务系统账号登录需要更长时间。
DEFAULT_QR_TIMEOUT: float = 300.0
#: 点击「获取 Cookie」后等待浏览器读取结果的最长时间（秒）。
DEFAULT_QR_CAPTURE_TIMEOUT: float = 300.0
#: ICS 默认提前多少分钟提醒（0 表示不提醒），可在网页或配置中修改。
DEFAULT_REMINDER_MINUTES: int = 15
#: 提醒分钟数上限（7 天），避免误填过大的值。
MAX_REMINDER_MINUTES: int = 10080

CST = timezone(timedelta(hours=8))


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包的 exe 中。"""
    return bool(getattr(sys, "frozen", False))


def _exe_dir() -> Path | None:
    """打包运行时返回 exe 所在目录，源码运行返回 None。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return None


def _fallback_data_dir() -> Path:
    """exe 目录不可写时的用户级回退目录。"""
    base = os.environ.get("LOCALAPPDATA")
    root = Path(base) if base else Path.home() / "AppData" / "Local"
    return root / "syucu-ics" / ".data"


def _data_dir_path() -> Path:
    """计算数据目录路径（不创建目录）。"""
    env = os.environ.get("JWXT_DATA_DIR")
    if env:
        return Path(env)
    exe_dir = _exe_dir()
    return exe_dir / ".data" if exe_dir is not None else PROJECT_ROOT / ".data"


def _hide_directory(directory: Path) -> None:
    """在 Windows 上把数据目录设为隐藏。"""
    if os.name != "nt":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        attrs = kernel32.GetFileAttributesW(str(directory))
        if attrs != -1:
            # FILE_ATTRIBUTE_HIDDEN = 0x2，保留原有属性
            kernel32.SetFileAttributesW(str(directory), attrs | 0x2)
    except Exception:
        pass


def schedule_data_cleanup() -> None:
    """退出后删除本次运行生成的 .data 目录（Windows 下等进程退出再删）。"""
    if os.environ.get("JWXT_KEEP_DATA"):
        return
    if os.environ.get("JWXT_DATA_DIR"):
        return  # 测试/开发显式指定的目录不动
    target = _data_dir_path()
    if not target.exists():
        return
    if os.name != "nt":
        shutil.rmtree(target, ignore_errors=True)
        return
    try:
        powershell = shutil.which("powershell.exe") or str(
            Path(os.environ.get("SystemRoot") or r"C:\Windows")
            / "System32"
            / "WindowsPowerShell"
            / "v1.0"
            / "powershell.exe"
        )
        pid = os.getpid()
        quoted = str(target).replace("'", "''")
        script = (
            f"$p = Get-Process -Id {pid} -ErrorAction SilentlyContinue; "
            f"if ($p) {{ [void]$p.WaitForExit(15000) }}; "
            "$deadline = (Get-Date).AddSeconds(20); "
            f"while ((Test-Path -LiteralPath '{quoted}') -and ((Get-Date) -lt $deadline)) {{ "
            f"Remove-Item -LiteralPath '{quoted}' -Recurse -Force -ErrorAction SilentlyContinue; "
            "Start-Sleep -Milliseconds 500 "
            "}"
        )
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        proc = subprocess.Popen(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-WindowStyle",
                "Hidden",
                "-Command",
                script,
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=flags,
            close_fds=True,
        )
    except Exception:
        pass


def data_dir() -> Path:
    """返回数据目录（日志、截图、导出文件、配置文件所在）；不存在则创建。"""
    env = os.environ.get("JWXT_DATA_DIR")
    directory = _data_dir_path()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        _hide_directory(directory)
        return directory
    except OSError:
        if env:  # 显式指定的目录不可写时直接报错，便于排查
            raise
        fallback = _fallback_data_dir()
        fallback.mkdir(parents=True, exist_ok=True)
        _hide_directory(fallback)
        return fallback


def config_path() -> Path:
    """返回配置文件路径。"""
    env = os.environ.get("JWXT_CONFIG")
    return Path(env) if env else data_dir() / "config.json"


def _defaults() -> dict[str, Any]:
    return {
        "cookie": "",
        "base_url": DEFAULT_BASE_URL,
        "sjms_value": DEFAULT_SJMS_VALUE,
        "login_url": DEFAULT_LOGIN_URL,
        "student": {},
        "reminder_minutes": DEFAULT_REMINDER_MINUTES,
        "updated_at": "",
    }


def normalize_reminder_minutes(value: Any, *, default: int = DEFAULT_REMINDER_MINUTES) -> int:
    """把提醒分钟数规范化为 ``0..MAX_REMINDER_MINUTES`` 的整数。

    非法值（非数字、布尔、负数、超过上限）返回 ``default``，不抛异常，
    便于读取旧配置或损坏配置时安全回退。
    """
    if isinstance(value, bool):
        return default
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return default
    if minutes < 0 or minutes > MAX_REMINDER_MINUTES:
        return default
    return minutes


def load_config() -> dict[str, Any]:
    """读取配置；文件不存在或损坏时返回默认配置。"""
    data = _defaults()
    path = config_path()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if isinstance(raw, dict):
        for key, value in raw.items():
            if value is None:
                continue
            data[key] = value
    if not isinstance(data.get("student"), dict):
        data["student"] = {}
    data["reminder_minutes"] = normalize_reminder_minutes(data.get("reminder_minutes"))
    return data


def save_config(patch: dict[str, Any]) -> dict[str, Any]:
    """把 ``patch`` 合并进配置并原子写回，返回合并后的完整配置。"""
    data = load_config()
    for key, value in patch.items():
        if value is not None:
            data[key] = value
    data["updated_at"] = datetime.now(tz=CST).isoformat(timespec="seconds")
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)
    return data


def normalize_cookie(raw: str) -> str:
    """把各种形态的 Cookie 文本清洗为 ``a=b; c=d`` 形式。

    支持：DevTools 复制的一整行、多行、带 ``Cookie:`` 前缀、多余空格/换行/分号。
    """
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("Cookie 不能为空")
    text = raw.strip()
    if text.lower().startswith("cookie:"):
        text = text[len("cookie:"):]
    parts: list[str] = []
    seen: set[str] = set()
    for chunk in text.replace("\r", ";").replace("\n", ";").split(";"):
        item = chunk.strip()
        if not item:
            continue
        if "=" not in item:
            continue
        name, _, value = item.partition("=")
        name = name.strip()
        value = value.strip()
        if not name:
            continue
        if name in seen:
            continue
        seen.add(name)
        parts.append(f"{name}={value}")
    if not parts:
        raise ValueError("未找到合法的 Cookie 键值对（形如 name=value; name2=value2）")
    return "; ".join(parts)


def cookie_dict(raw: str) -> dict[str, str]:
    """把 Cookie 文本解析为字典。"""
    result: dict[str, str] = {}
    if not raw:
        return result
    for chunk in raw.replace("\r", ";").replace("\n", ";").split(";"):
        item = chunk.strip()
        if not item or "=" not in item:
            continue
        name, _, value = item.partition("=")
        name = name.strip()
        if name:
            result[name] = value.strip()
    return result


def mask_cookie(raw: str) -> str:
    """脱敏展示 Cookie（优先展示票据类 Cookie：只露名称 + 值前 4 位 + 总项数）。"""
    items = cookie_dict(raw)
    if not items:
        return ""
    # 优先展示票据/会话类 Cookie，避免首项是 show_vpn 之类的短开关值
    preferred = [
        name
        for name in items
        if any(key in name.lower() for key in ("ticket", "session", "token", "wengine"))
    ]
    name = preferred[0] if preferred else next(iter(items))
    value = items[name]
    if len(value) <= 6:
        shown = "***"
    else:
        shown = value[:4] + "…"
    return f"{name}={shown}（共 {len(items)} 项）"
