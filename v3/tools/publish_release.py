"""发布到 GitHub Release，并更新仓库里的 channels.json（stable/beta/dev）。

前置：环境变量 GITHUB_TOKEN（repo 权限）。
用法：
    python tools/publish_release.py --channel stable [--prerelease] [--notes "说明"]
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.updater import APP_VERSION, BRANCH_ENC, REPO, REPO_BRANCH  # noqa: E402
from tools.pack_release import OUT_DIR, build_zip, manifest_entry  # noqa: E402

API = "https://api.github.com"
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()


def _req(method: str, url: str, data=None, raw: bytes | None = None,
         content_type: str = "application/json", timeout: float = 120.0):
    headers = {
        "Authorization": "Bearer " + TOKEN,
        "Accept": "application/vnd.github+json",
        "User-Agent": "ClassCaller-Release/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    body = None
    if data is not None:
        body = json.dumps(data).encode("utf-8")
        headers["Content-Type"] = content_type
    elif raw is not None:
        body = raw
        headers["Content-Type"] = content_type
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            text = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(text) if text.strip() else {})
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        try:
            return e.code, json.loads(text)
        except Exception:  # noqa: BLE001
            return e.code, {"message": text[:400]}


def check_token() -> dict:
    st, me = _req("GET", API + "/user")
    if st != 200:
        raise SystemExit("token 无效：%s" % me.get("message"))
    st, repo = _req("GET", "%s/repos/%s" % (API, REPO))
    if st != 200:
        raise SystemExit("仓库不可访问：%s" % repo.get("message"))
    perms = repo.get("permissions") or {}
    if not perms.get("push"):
        raise SystemExit("这个 token 对 %s 没有写权限（permissions=%s）" % (REPO, perms))
    return {"login": me.get("login"), "repo": repo.get("full_name")}


def ensure_release(tag: str, name: str, notes: str, prerelease: bool) -> dict:
    st, rel = _req("GET", "%s/repos/%s/releases/tags/%s" % (API, REPO, tag))
    if st == 200:
        print("已有 Release：", rel.get("html_url"))
        return rel
    payload = {
        "tag_name": tag,
        "target_commitish": "main",
        "name": name,
        "body": notes,
        "draft": False,
        "prerelease": prerelease,
    }
    st, rel = _req("POST", "%s/repos/%s/releases" % (API, REPO), payload)
    if st not in (200, 201):
        raise SystemExit("创建 Release 失败：%s" % rel.get("message"))
    print("已创建 Release：", rel.get("html_url"))
    return rel


def upload_asset(release: dict, zip_path: Path) -> str:
    name = zip_path.name
    for asset in release.get("assets") or []:
        if asset.get("name") == name:
            _req("DELETE", "%s/repos/%s/releases/assets/%d" % (API, REPO, asset["id"]))
            print("  覆盖旧资产：", name)
    upload_url = str(release["upload_url"]).split("{")[0]
    url = "%s?name=%s" % (upload_url, urllib.parse.quote(name))
    st, asset = _req("POST", url, raw=zip_path.read_bytes(),
                     content_type="application/zip", timeout=300)
    if st not in (200, 201):
        raise SystemExit("上传资产失败：%s" % asset.get("message"))
    print("  已上传：", asset.get("browser_download_url"))
    return asset["browser_download_url"]


def update_channels(channel: str, entry: dict) -> None:
    path = "channels.json"
    st, cur = _req("GET", "%s/repos/%s/contents/%s?ref=%s" % (API, REPO, path, BRANCH_ENC))
    data, sha = {}, None
    if st == 200:
        sha = cur.get("sha")
        try:
            data = json.loads(base64.b64decode(cur.get("content", "")).decode("utf-8"))
        except Exception:  # noqa: BLE001
            data = {}
    if not isinstance(data, dict):
        data = {}
    data[channel] = entry
    content = base64.b64encode(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
    payload = {"message": "release: %s %s" % (channel, entry.get("version")),
               "content": content.decode("ascii"), "branch": REPO_BRANCH}
    if sha:
        payload["sha"] = sha
    st, res = _req("PUT", "%s/repos/%s/contents/%s" % (API, REPO, path), payload)
    if st not in (200, 201):
        raise SystemExit("更新 channels.json 失败：%s" % res.get("message"))
    print("已更新 channels.json（%s → %s）" % (channel, entry.get("version")))


def main() -> int:
    if not TOKEN:
        raise SystemExit("请先设置环境变量 GITHUB_TOKEN")
    channel = "stable"
    prerelease = False
    notes = ""
    for arg in sys.argv[1:]:
        if arg.startswith("--channel="):
            channel = arg.split("=", 1)[1]
        elif arg.startswith("--notes="):
            notes = arg.split("=", 1)[1]
        elif arg == "--prerelease":
            prerelease = True

    who = check_token()
    print("账号 %s，仓库 %s" % (who["login"], who["repo"]))

    zip_path = build_zip(APP_VERSION)
    tag = "v" + APP_VERSION
    rel = ensure_release(tag, "班级叫号器 %s" % APP_VERSION,
                         notes or "班级叫号器 %s（%s 通道）" % (APP_VERSION, channel),
                         prerelease or channel != "stable")
    url = upload_asset(rel, zip_path)
    entry = manifest_entry(APP_VERSION, url, channel=channel, notes=notes)
    update_channels(channel, entry)
    print(json.dumps(entry, ensure_ascii=False, indent=2))
    print("\n完成。老版本客户端下次检查更新时就能看到 %s。" % APP_VERSION)
    return 0


if __name__ == "__main__":
    sys.exit(main())
