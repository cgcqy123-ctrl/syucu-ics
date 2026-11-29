"""CNB Release 自动更新（仅打包 exe 模式）。

功能：
* 从 CNB 仓库页 ``https://cnb.cool/cgcqy123-ctrl/syucu-ics/-/releases``
  读取最新 Release（匿名可访问，页面内嵌 JSON），比较语义化版本号；
* 下载 release 中的 ``.exe`` 与同名 ``.sha256``，校验 SHA-256 后写入 ``<exe>.new``；
* 生成一个临时 PowerShell 脚本，在工具退出后替换旧 exe；下次启动自动生效。

注意：源码运行时只报告版本，不会替换源码；网络失败不会阻塞主程序。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

try:
    from . import __version__
except ImportError:  # pragma: no cover - 独立加载时使用
    __version__ = "0.0.0"

__all__ = [
    "UPDATE_REPO",
    "UpdateError",
    "version_tuple",
    "current_version",
    "check_update",
    "download_update",
    "apply_update",
    "UpdateManager",
]

UPDATE_REPO: str = "cgcqy123-ctrl/syucu-ics"
CNB_BASE: str = "https://cnb.cool"
#: CNB 仓库 Release 列表页（匿名可读，内嵌 __NEXT_DATA__ JSON）
RELEASES_API: str = f"{CNB_BASE}/{UPDATE_REPO}/-/releases"
#: Release 详情页（前端「前往 Release 下载」跳转目标）
RELEASE_PAGE: str = f"{CNB_BASE}/{UPDATE_REPO}/-/releases"
HTTP_TIMEOUT: float = 12.0
DOWNLOAD_TIMEOUT: float = 180.0
USER_AGENT: str = "syucu-ics-updater/1.0"
_VERSION_RE = re.compile(r"(\d+(?:\.\d+){1,3})")

class UpdateError(Exception):
    """更新过程中的可展示错误。"""


def version_tuple(value: str) -> tuple[int, ...]:
    """从版本字符串中提取数字元组，例如 ``v1.2.3`` -> ``(1,2,3)``。"""
    match = _VERSION_RE.search(str(value or ""))
    if not match:
        return (0,)
    parts = tuple(int(part) for part in match.group(1).split("."))
    return parts + (0,) * (4 - len(parts))


def current_version() -> str:
    """返回当前版本号（打包后由构建脚本注入）。"""
    override = getattr(sys, "_syucu_ics_version", "")
    return str(override or __version__)

def _request(url: str, *, timeout: float = HTTP_TIMEOUT, headers: dict[str, str] | None = None) -> tuple[bytes, dict[str, str]]:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **(headers or {})})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(request, timeout=timeout) as response:
        return response.read(), {key.lower(): value for key, value in response.headers.items()}


def _normalize_release(rel: dict[str, Any]) -> dict[str, Any]:
    """把 CNB 页面里的 release 对象转换成内部统一格式。"""
    tag_ref = str(rel.get("tag_ref") or "")
    tag = tag_ref.rsplit("/", 1)[-1] if tag_ref else ""
    assets: list[dict[str, Any]] = []
    raw_assets = rel.get("assets")
    if isinstance(raw_assets, list):
        for item in raw_assets:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "")
            if path.startswith("https://"):
                url = path
            elif path.startswith("/"):
                url = CNB_BASE + path
            else:
                continue
            assets.append(
                {
                    "name": str(item.get("name") or ""),
                    "size": int(item.get("size_in_byte") or 0),
                    "browser_download_url": url,
                }
            )
    return {
        "tag_name": tag,
        "name": str(rel.get("title") or tag),
        "body": str(rel.get("body") or ""),
        "published_at": str(rel.get("published_at") or ""),
        "html_url": f"{RELEASE_PAGE}/tag/{tag}" if tag else RELEASE_PAGE,
        "assets": assets,
        "draft": bool(rel.get("is_draft")),
        "prerelease": bool(rel.get("is_prerelease")),
    }


def _latest_release() -> dict[str, Any]:
    """从 CNB Release 列表页解析最新 Release（匿名可访问）。"""
    try:
        raw, _ = _request(RELEASES_API, headers={"Accept": "text/html,application/xhtml+xml"})
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError(f"无法连接 CNB：{exc}") from exc
    text = raw.decode("utf-8", errors="replace")
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>([\s\S]*?)</script>', text)
    if not match:
        raise UpdateError("CNB 页面结构已变化，无法解析 Release 信息")
    try:
        payload = json.loads(match.group(1))
        releases = (
            payload["props"]["pageProps"]["initialState"]["slug"]["repo"]
            ["releases"]["list"]["data"]["releases"]
        )
    except (ValueError, KeyError, TypeError) as exc:
        raise UpdateError("CNB 返回的数据格式不正确") from exc
    if not isinstance(releases, list) or not releases:
        raise UpdateError("CNB 暂无可用 Release")
    chosen = next(
        (item for item in releases if isinstance(item, dict) and item.get("is_latest")),
        releases[0],
    )
    if not isinstance(chosen, dict):
        raise UpdateError("CNB 返回的 Release 数据不完整")
    return _normalize_release(chosen)

def check_update(release: dict[str, Any] | None = None) -> dict[str, Any]:
    """查询最新版本，返回状态字典（``current``/``latest``/``available`` 等）。"""
    release = release or _latest_release()
    tag = str(release.get("tag_name") or "")
    latest = tag.lstrip("vV") or str(release.get("name") or "")
    current = current_version()
    available = version_tuple(latest) > version_tuple(current)
    assets = release.get("assets")
    asset_names = [str(a.get("name")) for a in assets if isinstance(a, dict)] if isinstance(assets, list) else []
    result: dict[str, Any] = {
        "ok": True,
        "current": current,
        "latest": latest,
        "tag": tag,
        "available": available,
        "published_at": str(release.get("published_at") or ""),
        "notes": str(release.get("body") or ""),
        "url": str(release.get("html_url") or RELEASE_PAGE),
        "has_asset": any(name.lower().endswith(".exe") for name in asset_names),
        "assets": asset_names,
    }
    if not result["has_asset"]:
        result["message"] = "最新 Release 尚未上传 exe 安装包"
    elif available:
        result["message"] = f"发现新版本 {latest}，可以下载更新"
    else:
        result["message"] = "当前已是最新版本"
    return result

def _select_asset(release: dict[str, Any]) -> tuple[str, str]:
    """选择 exe 与 sha256 资源的下载 URL。"""
    assets = release.get("assets")
    if not isinstance(assets, list):
        raise UpdateError("Release 没有可下载的文件")
    exe_assets = [a for a in assets if isinstance(a, dict) and str(a.get("name", "")).lower().endswith(".exe")]
    if not exe_assets:
        raise UpdateError("Release 中没有 exe 文件，无法自动更新")
    preferred = [a for a in exe_assets if "syucu" in str(a.get("name", "")).lower()]
    asset = preferred[0] if preferred else exe_assets[0]
    name = str(asset.get("name"))
    url = str(asset.get("browser_download_url") or "")
    if not url.startswith("https://"):
        raise UpdateError("exe 下载地址无效")
    digest_url = ""
    for candidate in assets:
        if not isinstance(candidate, dict):
            continue
        candidate_name = str(candidate.get("name", ""))
        if candidate_name.lower() in (name.lower() + ".sha256", name + ".sha256", "sha256sums.txt"):
            candidate_url = str(candidate.get("browser_download_url") or "")
            if candidate_url.startswith("https://"):
                digest_url = candidate_url
                break
    return url, digest_url

def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest().lower()


def _parse_digest(text: str, filename: str) -> str:
    """从 SHA256SUMS 或单文件 .sha256 中提取目标文件摘要。"""
    text = text.strip().lstrip("\ufeff")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines:
        return ""
    for line in lines:
        parts = line.split(maxsplit=1)
        if len(parts) == 2 and parts[1].lstrip("*").strip().lower() == filename.lower():
            return parts[0].strip().lower()
    first = lines[0].split(maxsplit=1)[0].strip().lower()
    return first if re.fullmatch(r"[0-9a-f]{64}", first) else ""


def _exe_path() -> Path | None:
    """打包模式返回当前 exe 路径，源码模式返回 None。"""
    if not getattr(sys, "frozen", False):
        return None
    executable = Path(sys.executable).resolve()
    if executable.suffix.lower() != ".exe":
        return None
    return executable

def download_update(release: dict[str, Any] | None = None, progress: Callable[[int, int], None] | None = None) -> dict[str, Any]:
    """下载并校验更新，写入 ``<exe>.new``；返回状态字典。

    源码运行时仅报告无法替换；打包模式下不会立即覆盖当前 exe。
    """
    exe_path = _exe_path()
    if exe_path is None:
        return {"ok": False, "error": "SOURCE_MODE", "message": "源码运行模式不支持自动替换 exe"}
    release = release or _latest_release()
    url, digest_url = _select_asset(release)
    filename = url.rsplit("/", 1)[-1]
    target = exe_path.with_name(exe_path.name + ".new")

    headers = {"Accept": "application/octet-stream"}
    if target.exists():
        try:
            offset = target.stat().st_size
        except OSError:
            offset = 0
        if 0 < offset < 512 * 1024 * 1024:
            headers["Range"] = f"bytes={offset}-"
    else:
        offset = 0

    try:
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, **headers})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=DOWNLOAD_TIMEOUT) as response:
            status = getattr(response, "status", 200)
            if headers.get("Range") and status == 200:
                offset = 0
            total = int(response.headers.get("Content-Length", 0) or 0) + offset
            mode = "ab" if offset and status == 206 else "wb"
            if mode == "wb":
                offset = 0
            written = offset
            with target.open(mode) as handle:
                while True:
                    chunk = response.read(256 * 1024)
                    if not chunk:
                        break
                    handle.write(chunk)
                    written += len(chunk)
                    if progress and total:
                        progress(written, total)
    except (urllib.error.URLError, OSError) as exc:
        raise UpdateError(f"下载 exe 失败：{exc}") from exc

    if target.stat().st_size < 1024 * 1024:
        target.unlink(missing_ok=True)
        raise UpdateError("下载的文件异常小，已取消更新")

    if digest_url:
        try:
            raw, _ = _request(digest_url, timeout=HTTP_TIMEOUT)
        except (urllib.error.URLError, OSError) as exc:
            target.unlink(missing_ok=True)
            raise UpdateError(f"下载校验文件失败：{exc}") from exc
        expected = _parse_digest(raw.decode("utf-8", errors="replace"), filename)
    else:
        expected = ""

    actual = _sha256(target.read_bytes())
    if expected and actual != expected:
        target.unlink(missing_ok=True)
        raise UpdateError("SHA-256 校验失败，已删除损坏的下载文件")

    latest = str(release.get("tag_name") or "").lstrip("vV")
    return {
        "ok": True,
        "pending": True,
        "message": f"新版本 {latest} 已下载并校验，退出程序后自动安装",
        "new_file": str(target),
        "size": target.stat().st_size,
        "sha256": actual,
    }

_PS_REPLACE = r"""param([string]$Old, [string]$New, [string]$Log)
$ErrorActionPreference = 'Stop'
function Write-Log($msg) {
  try { Add-Content -LiteralPath $Log -Value ("[{0}] {1}" -f (Get-Date -Format s), $msg) -Encoding UTF8 } catch {}
}
try {
  Write-Log "updater start"
  for ($i = 0; $i -lt 60; $i++) {
    try { $f = [System.IO.File]::Open($Old, 'Open', 'ReadWrite', 'None'); $f.Close(); break }
    catch { Start-Sleep -Milliseconds 250 }
  }
  $backup = $Old + '.old'
  if (Test-Path -LiteralPath $backup) { Remove-Item -LiteralPath $backup -Force }
  Move-Item -LiteralPath $Old -Destination $backup -Force
  Move-Item -LiteralPath $New -Destination $Old -Force
  Write-Log "updater done"
  Remove-Item -LiteralPath $backup -Force -ErrorAction SilentlyContinue
} catch {
  Write-Log ("updater failed: " + $_.Exception.Message)
  if (Test-Path -LiteralPath $backup) {
    try { Move-Item -LiteralPath $backup -Destination $Old -Force; Write-Log "updater rollback" } catch {}
  }
}
try { Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue } catch {}
"""

def apply_update() -> dict[str, Any]:
    """安排安装已下载的 ``.new`` 文件；当前进程退出后由 PowerShell 替换。"""
    exe_path = _exe_path()
    if exe_path is None:
        return {"ok": False, "error": "SOURCE_MODE", "message": "源码运行模式不支持自动替换 exe"}
    new_file = exe_path.with_name(exe_path.name + ".new")
    if not new_file.is_file():
        return {"ok": False, "error": "NO_PENDING", "message": "没有待安装的更新"}
    log_path = exe_path.parent / ".data" / "updater.log"
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_path = exe_path.parent / "updater.log"
    script = exe_path.parent / ".data" / f"apply-update-{os.getpid()}.ps1"
    try:
        script.parent.mkdir(parents=True, exist_ok=True)
        script.write_text(_PS_REPLACE, encoding="utf-8")
        subprocess.Popen(
            [
                "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                "-WindowStyle", "Hidden", "-File", str(script),
                "-Old", str(exe_path), "-New", str(new_file), "-Log", str(log_path),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError as exc:
        return {"ok": False, "error": "APPLY_FAILED", "message": f"启动更新程序失败：{exc}"}
    return {"ok": True, "pending_install": True, "message": "更新将在程序退出后自动完成"}

class UpdateManager:
    """后台更新管理器（线程安全，供 Web 服务轮询）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state: dict[str, Any] = {
            "current": current_version(),
            "status": "idle",
            "latest": "",
            "available": False,
            "message": "尚未检查更新",
            "url": RELEASE_PAGE,
            "bytes_downloaded": 0,
            "bytes_total": 0,
            "pending": False,
        }
        self._thread: threading.Thread | None = None

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            exe_path = _exe_path()
            pending = exe_path is not None and exe_path.with_name(exe_path.name + ".new").is_file()
            data = dict(self._state)
            data["pending"] = pending
            data["frozen"] = exe_path is not None
            return data

    def _set(self, **fields: Any) -> None:
        with self._lock:
            self._state.update(fields)

    def _progress(self, downloaded: int, total: int) -> None:
        self._set(bytes_downloaded=downloaded, bytes_total=total)

    def check(self, *, auto_download: bool = False, wait: bool = False, wait_timeout: float = 30.0) -> None:
        """后台检查（可选自动下载）。

        :param wait: 为 True 时阻塞到本次检查结束（或超时），保证调用方拿到的
            snapshot 是最新结果。之前不等待会导致前端第一次点击「重新检查」
            时读到的仍是旧状态，需要再点一次才能看到结果。
        :param wait_timeout: wait=True 时的最长等待秒数。
        """
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                thread = threading.Thread(
                    target=self._run,
                    args=(auto_download,),
                    name="syucu-updater",
                    daemon=True,
                )
                self._thread = thread
                thread.start()
        if wait:
            thread.join(timeout=wait_timeout)

    def _run(self, auto_download: bool) -> None:
        self._set(status="checking", message="正在检查最新版本…", bytes_downloaded=0, bytes_total=0)
        try:
            result = check_update()
            self._set(
                status="done",
                latest=result.get("latest", ""),
                available=bool(result.get("available")),
                message=str(result.get("message") or ""),
                url=str(result.get("url") or ""),
                notes=str(result.get("notes") or "")[:2000],
                has_asset=bool(result.get("has_asset")),
            )
            if auto_download and result.get("available") and result.get("has_asset"):
                self.download()
        except UpdateError as exc:
            self._set(status="error", message=str(exc))
        except Exception as exc:  # noqa: BLE001 - 后台任务不能影响主程序
            self._set(status="error", message=f"检查更新失败：{exc}")

    def download(self) -> None:
        """后台下载并校验更新。"""
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._download_run, name="syucu-downloader", daemon=True)
            self._thread.start()

    def _download_run(self) -> None:
        self._set(status="downloading", message="正在下载更新…", bytes_downloaded=0, bytes_total=0)
        try:
            result = download_update(progress=self._progress)
            self._set(
                status="done",
                pending=True,
                message=str(result.get("message") or "更新已下载"),
            )
        except UpdateError as exc:
            self._set(status="error", message=str(exc))
        except Exception as exc:  # noqa: BLE001
            self._set(status="error", message=f"下载更新失败：{exc}")

    def install(self) -> dict[str, Any]:
        """安排安装已下载的 exe；虚拟环境下拒绝操作。"""
        return apply_update()
