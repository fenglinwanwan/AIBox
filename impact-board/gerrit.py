#!/usr/bin/env python3
"""Gerrit REST 客户端（零第三方依赖）：拉「待合入的评审」和它们的改动文件。

只看 open change（status:open）：同事 review 里还没合入的改动，才是最能提前对齐的。

配置（.config）：
  [gerrit]
  host      = https://gerrit.internal.example.com     # 站点根地址
  project   = app/CarLauncher
  username  = <gerrit-username>
  password  = ******          # HTTP 密码 / access token
  verify_ssl = false

坑：
  - 必须走 /a/ 前缀（authenticated REST），用 Basic 认证；匿名访问会返回 []（不是报错，很容易误判成「没有评审」）。
  - 响应体带 XSSI 前缀 `)]}'`，要去掉再 parse。
  - server 端不认「本地 commit hash」，只认 change number / Change-Id。
"""
import base64
import configparser
import json
import os
import ssl
import sys
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
_CFG = os.path.join(BASE, ".config")

HOST = ""
PROJECT = ""
USERNAME = ""
PASSWORD = ""
VERIFY = False


def _load():
    global HOST, PROJECT, USERNAME, PASSWORD, VERIFY
    cfg = configparser.ConfigParser()
    cfg.read(_CFG, encoding="utf-8")
    if cfg.has_section("gerrit"):
        HOST = cfg.get("gerrit", "host", fallback="").strip().rstrip("/")
        PROJECT = cfg.get("gerrit", "project", fallback="").strip()
        USERNAME = cfg.get("gerrit", "username", fallback="").strip()
        PASSWORD = cfg.get("gerrit", "password", fallback="").strip()
        VERIFY = cfg.getboolean("gerrit", "verify_ssl", fallback=False)
    if not HOST and cfg.has_section("greet"):
        # 兼容旧配置：[greet] url 是仓库页地址，截到站点根
        u = cfg.get("greet", "url", fallback="").strip()
        if u:
            HOST = u.split("/a/")[0].rstrip("/")
            PROJECT = PROJECT or "app/CarLauncher"
        USERNAME = USERNAME or cfg.get("greet", "username", fallback="").strip()
        PASSWORD = PASSWORD or cfg.get("greet", "password", fallback="").strip()


_load()


def enabled():
    return bool(HOST and USERNAME and PASSWORD)


def _get(path, timeout=25):
    url = HOST + path
    token = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + token})
    ctx = None if VERIFY else ssl._create_unverified_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read().decode("utf-8", "replace")
    if raw.startswith(")]}'"):
        raw = raw.split("\n", 1)[-1] if "\n" in raw else raw[4:]
    return json.loads(raw)


def _get_raw(path, timeout=25):
    """取原始文本（如 patch 内容）。"""
    url = HOST + path
    token = base64.b64encode(f"{USERNAME}:{PASSWORD}".encode()).decode()
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + token})
    ctx = None if VERIFY else ssl._create_unverified_context()
    with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
        raw = r.read().decode("utf-8", "replace")
    if raw.startswith(")]}'"):
        raw = raw.split("\n", 1)[-1]
    # patch 接口返回 base64（Gerrit 的 MagicPrefix 规则），解一下
    try:
        import base64 as _b64
        if raw.strip() and all(c in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=\n\r" for c in raw[:200]):
            return _b64.b64decode(raw).decode("utf-8", "replace")
    except Exception:
        pass
    return raw


def _changes(status, max_n=50, options=("CURRENT_REVISION", "CURRENT_FILES", "DETAILED_ACCOUNTS")):
    """按 status 拉评审（open / merged / abandoned），含当前 patchset 文件列表。"""
    if not enabled():
        raise RuntimeError("Gerrit 未配置（.config [gerrit] host/project/username/password）")
    q = f"project:{PROJECT} status:{status}"
    path = "/a/changes/?q=" + urllib.parse.quote(q) + f"&n={max_n}" + "".join("&o=" + o for o in options)
    data = _get(path)
    out = []
    for c in data or []:
        rev = (c.get("revisions") or {}).get(c.get("current_revision") or "") or {}
        files = {}
        for f, meta in (rev.get("files") or {}).items():
            if f.startswith("/") or f == "/COMMIT_MSG":
                continue
            files[f] = meta.get("status") or "M"
        out.append({
            "number": c.get("_number"),
            "subject": c.get("subject") or "",
            "branch": c.get("branch") or "",
            "owner": (c.get("owner") or {}).get("name") or (c.get("owner") or {}).get("username") or "",
            "owner_username": (c.get("owner") or {}).get("username") or "",
            "owner_email": (c.get("owner") or {}).get("email") or "",
            "updated": c.get("updated") or "",
            "created": c.get("created") or "",
            "insertions": c.get("insertions"),
            "deletions": c.get("deletions"),
            "unresolved": c.get("unresolved_comment_count", 0),
            "status": c.get("status") or "",   # NEW / MERGED / ABANDONED
            "url": f"{HOST}/c/{PROJECT}/+/{c.get('_number')}",
            "revision": c.get("current_revision") or "",
            "files": files,
            "wip": bool(c.get("work_in_progress")),
        })
    return out


def open_changes(max_n=50, options=("CURRENT_REVISION", "CURRENT_FILES", "DETAILED_ACCOUNTS")):
    """拉「待合入」的评审（status:open）。"""
    return _changes("open", max_n=max_n, options=options)


def merged_changes(max_n=50, options=("CURRENT_REVISION", "CURRENT_FILES", "DETAILED_ACCOUNTS")):
    """拉「已合入」的评审（status:merged），用于判断某条改动是否已合入。"""
    return _changes("merged", max_n=max_n, options=options)


def change_number_for_sha(sha):
    """按 commit SHA 查对应的变更号（change number）。

    ★ 为什么需要：Gerrit 里「已合入」的 commit，用 +/<SHA> 在 web 端点开会 404
      （合入后 ref 变了），只有 +/<变更号> 能点开。此函数拿 SHA 换变更号。
    返回 int 变更号；查不到返回 None。
    """
    if not enabled() or not sha:
        return None
    try:
        q = f"project:{PROJECT} commit:{sha}"
        path = "/a/changes/?q=" + urllib.parse.quote(q) + "&n=1"
        data = _get(path)
        for c in data or []:
            return c.get("_number")
    except Exception:
        return None
    return None


def change_meta(change):
    """把 Gerrit change 规整成和 git commit 同构的元数据，方便复用撞车判定。"""
    return {
        "hash": change["revision"],
        "subject": change["subject"],
        "author": change["owner"],
        "author_email": change.get("owner_email") or "",
        "committer": change["owner"],
        "committer_email": change.get("owner_email") or "",
        "ct": _ts(change.get("updated")),
        "parents": [],
        "change": change,
    }


def _ts(s):
    """Gerrit 时间 '2026-11-27 03:09:55.000000000' 转时间戳（近似，按 UTC+0）。"""
    import datetime as dt
    try:
        s = s.split(".")[0]
        d = dt.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")
        return int(d.replace(tzinfo=dt.timezone.utc).timestamp()) + 8 * 3600
    except Exception:
        return 0


if __name__ == "__main__":
    if not enabled():
        print("Gerrit 未配置", file=sys.stderr)
        sys.exit(2)
    ch = open_changes()
    print(f"{PROJECT} 待合入评审 {len(ch)} 个")
    for c in ch:
        print(f"  #{c['number']} {c['owner']} [{c['branch']}] {c['subject'][:50]} ({len(c['files'])} 文件, {c['updated'][:16]})")
