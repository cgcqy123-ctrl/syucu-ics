"""双端 Release 同步发布工具。

用法：
    python tools/sync_release.py v1.6.2 --title "标题" [--notes "说明"] [--dry-run]

把 dist/ 下的附件同时发布到：
    1. CNB    https://cnb.cool/{CNB_ORG}/syucu-ics/-/releases
    2. GitHub https://github.com/cgcqy123-ctrl/syucu-ics/releases（通过 gh CLI）

凭证（不写入本文件）：
    CNB_ORG / CNB_TOKEN  环境变量
    GitHub token          git credential fill github.com（或 gh CLI 已登录）

注意：git-sync 流水线只同步分支/tag/提交，不同步 Release 元数据，
所以每次发版需要运行本脚本一次，两边 Release 才会一致。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path

import requests

REPO = "syucu-ics"
ORG = ""
CNB_API = "https://api.cnb.cool"
CNB_PAGE = "https://cnb.cool"
ACCEPT = "application/vnd.cnb.api+json"
USER_AGENT = "syucu-ics-sync/1.0"
ROOT = Path(__file__).resolve().parent.parent

ASSETS = [
    ROOT / "dist" / "syucu-ics.exe",
    ROOT / "dist" / "syucu-ics.exe.sha256",
    ROOT / "USAGE.txt",
]


def log(msg: str) -> None:
    print("[sync] " + msg, flush=True)


def _open(req, timeout: int = 600):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    return opener.open(req, timeout=timeout)


def http_json(url, method="GET", payload=None, headers=None, token=None, timeout=60):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=body, method=method)
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", ACCEPT)
    if token:
        req.add_header("Authorization", "Bearer " + token)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    for key, value in (headers or {}).items():
        req.add_header(key, value)
    try:
        with _open(req, timeout) as resp:
            raw = resp.read()
            try:
                return resp.status, (json.loads(raw.decode("utf-8")) if raw else None)
            except ValueError:
                return resp.status, raw
    except urllib.error.HTTPError as exc:
        # GitHub 查询不存在的 Release 会返回 404；按状态码交给调用方判断。
        raw = exc.read()
        try:
            return exc.code, (json.loads(raw.decode("utf-8")) if raw else None)
        except ValueError:
            return exc.code, raw


def github_token() -> str:
    env = os.environ.get("GITHUB_TOKEN", "").strip()
    if env:
        return env
    out = subprocess.run(
        ["git", "credential", "fill"],
        input="protocol=https\nhost=github.com\n\n",
        capture_output=True, text=True, timeout=30, check=True,
    ).stdout
    for line in out.splitlines():
        if line.startswith("password="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("git credential 中没有 GitHub token")


def cnb_token() -> str:
    token = os.environ.get("CNB_TOKEN", "").strip()
    if not token:
        raise SystemExit("缺少环境变量 CNB_TOKEN")
    return token


def cnb_release_id(tag: str, token: str):
    status, data = http_json(f"{CNB_API}/{ORG}/{REPO}/-/releases?page=1&page_size=50", token=token)
    if status == 200 and isinstance(data, list):
        for item in data:
            if str(item.get("tag_name") or "") == tag:
                return str(item.get("id"))
    return None


def cnb_create_release(tag, title, notes, token) -> str:
    status, data = http_json(
        f"{CNB_API}/{ORG}/{REPO}/-/releases",
        method="POST",
        payload={
            "tag_name": tag, "name": title, "body": notes,
            "draft": False, "prerelease": False, "make_latest": "true",
        },
        token=token,
    )
    if status not in (200, 201) or not isinstance(data, dict):
        raise SystemExit(f"CNB 创建 Release 失败：{status} {str(data)[:300]}")
    return str(data.get("id"))


def cnb_upload_asset(release_id: str, path: Path, token: str) -> None:
    size = path.stat().st_size
    status, data = http_json(
        f"{CNB_API}/{ORG}/{REPO}/-/releases/{release_id}/asset-upload-url",
        method="POST",
        payload={"asset_name": path.name, "size": size, "overwrite": True, "ttl": 0},
        token=token,
    )
    if status not in (200, 201) or not isinstance(data, dict) or not data.get("upload_url"):
        raise SystemExit(f"CNB 获取上传地址失败：{status} {str(data)[:300]}")
    upload_url = data["upload_url"]
    last_error = ""
    for attempt in range(1, 3):
        try:
            with path.open("rb") as handle:
                resp = requests.put(
                    upload_url,
                    data=handle,
                    headers={
                        "Content-Type": "application/octet-stream",
                        "Content-Length": str(size),
                    },
                    timeout=(30, 900),
                )
        except requests.RequestException as exc:
            last_error = str(exc)
            log(f"CNB 上传 {path.name} 第 {attempt} 次失败：{last_error}")
            continue
        if resp.status_code in (200, 201, 204):
            break
        last_error = f"HTTP {resp.status_code} {resp.text[:200]}"
        log(f"CNB 上传 {path.name} 第 {attempt} 次失败：{last_error}")
    else:
        raise SystemExit(f"CNB 上传 {path.name} 失败：{last_error}")
    status, _ = http_json(data["verify_url"], method="POST", token=token)
    if status not in (200, 201):
        raise SystemExit(f"CNB 确认上传失败：{status}")


def gh_release_exists(tag: str, token: str) -> bool:
    status, _ = http_json(
        f"https://api.github.com/repos/cgcqy123-ctrl/{REPO}/releases/tags/{tag}",
        headers={"Accept": "application/vnd.github+json"},
        token=token,
    )
    return status == 200


def gh_create_release(tag, title, notes, files, token) -> None:
    gh = r"C:\Program Files\GitHub CLI\gh.exe"
    if not Path(gh).is_file():
        gh = "gh"
    env = {**os.environ, "GH_TOKEN": token, "GCM_INTERACTIVE": "never"}
    cmd = [
        gh, "release", "create", tag,
        *[str(f) for f in files],
        "--repo", f"cgcqy123-ctrl/{REPO}",
        "--title", title,
        "--notes", notes,
        "--latest",
    ]
    result = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=900)
    if result.returncode != 0:
        raise SystemExit("GitHub 创建 Release 失败：" + (result.stdout + result.stderr)[:500])


def main() -> int:
    global ORG
    parser = argparse.ArgumentParser(description="把同一版本 Release 同步发布到 CNB 与 GitHub")
    parser.add_argument("tag", help="版本标签，例如 v1.6.2")
    parser.add_argument("--title", default=None, help="Release 标题（默认同标签）")
    parser.add_argument("--notes", default="", help="Release 说明")
    parser.add_argument("--dry-run", action="store_true", help="只检查不发布")
    args = parser.parse_args()

    ORG = os.environ.get("CNB_ORG", "").strip()
    if not ORG:
        raise SystemExit("缺少环境变量 CNB_ORG")
    missing = [str(f) for f in ASSETS if not f.is_file()]
    if missing:
        raise SystemExit("缺少附件文件：" + ", ".join(missing))

    title = args.title or args.tag
    notes = args.notes or args.tag
    gh_t = github_token()
    cnb_t = cnb_token()

    rid = cnb_release_id(args.tag, cnb_t)
    gh_has = gh_release_exists(args.tag, gh_t)
    log(f"CNB Release 已存在: {rid is not None} | GitHub Release 已存在: {gh_has}")
    if args.dry_run:
        log("dry-run 结束（未做任何修改）")
        return 0

    if rid is None:
        rid = cnb_create_release(args.tag, title, notes, cnb_t)
        log("CNB Release 已创建: " + rid)
    else:
        log("CNB Release 已存在，跳过创建")
    for path in ASSETS:
        cnb_upload_asset(rid, path, cnb_t)
        log("CNB 附件完成: " + path.name)

    if not gh_has:
        gh_create_release(args.tag, title, notes, ASSETS, gh_t)
        log("GitHub Release 已创建并上传附件")
    else:
        log("GitHub Release 已存在，跳过")
    log("完成：CNB 与 GitHub Release 已同步")
    return 0


if __name__ == "__main__":
    sys.exit(main())
