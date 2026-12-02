#!/usr/bin/env python3
"""精简的 Jira 拉票（零第三方依赖，标准库 urllib）。

只做两件事：
  1. 按 JQL 搜票：GET /rest/api/2/search?jql=...
  2. 拉单张票：GET /rest/api/2/issue/{key}

认证：Bearer PAT，内网自签证书用 ssl._create_unverified_context() 跳过校验。
"""
import configparser
import json
import os
import ssl
import urllib.parse
import urllib.request

BASE_URL = "https://jira.internal.example.com"
PAT = ""
VERIFY_SSL = False
TIMEOUT = 30

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".config")

# 检索需要的字段（含自定义字段：问题所属模块/变更影响/验证说明/文件路径）
SEARCH_FIELDS = (
    "key,summary,status,issuetype,created,description,components,labels,"
    "customfield_12047,customfield_10387,customfield_11113,"
    "customfield_10447,customfield_10597,customfield_11042,customfield_10445"
)


def _load_config():
    global BASE_URL, PAT, VERIFY_SSL, TIMEOUT
    if not os.path.exists(_CONFIG_PATH):
        return
    cfg = configparser.ConfigParser()
    try:
        cfg.read(_CONFIG_PATH, encoding="utf-8")
    except Exception:
        return
    if not cfg.has_section("jira"):
        return
    BASE_URL = cfg.get("jira", "base_url", fallback=BASE_URL).strip().rstrip("/") or BASE_URL
    PAT = cfg.get("jira", "pat", fallback="").strip()
    VERIFY_SSL = cfg.getboolean("jira", "verify_ssl", fallback=False)
    TIMEOUT = cfg.getint("jira", "timeout", fallback=30)


_load_config()


def _context():
    if VERIFY_SSL:
        return None
    return ssl._create_unverified_context()


def _get(path, params=None):
    """GET 请求，返回解析后的 JSON dict。失败抛异常。"""
    url = BASE_URL + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {PAT}",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=TIMEOUT, context=_context()) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search(jql, max_results=20, fields=None):
    """按 JQL 搜票，返回 [{key, summary, description, ...}, ...] 精简后的列表。"""
    params = {
        "jql": jql,
        "maxResults": max_results,
        "fields": fields or SEARCH_FIELDS,
    }
    data = _get("/rest/api/2/search", params)
    out = []
    for it in data.get("issues", []):
        f = it.get("fields", {})
        out.append({
            "key": it.get("key"),
            "summary": f.get("summary") or "",
            "status": (f.get("status") or {}).get("name") if isinstance(f.get("status"), dict) else "",
            "description": _strip_wiki(f.get("description")),
            "components": [c.get("name") for c in (f.get("components") or []) if isinstance(c, dict)],
            "labels": f.get("labels") or [],
            "module": _opt_value(f.get("customfield_12047")),
            "impact": _opt_value(f.get("customfield_10387")) or _opt_value(f.get("customfield_11113")),
            "verify_note": _opt_value(f.get("customfield_10447")),
            "verify_result": _opt_value(f.get("customfield_10597")),
            "file_path": _opt_value(f.get("customfield_11042")),
            "gerrit_patch": _opt_value(f.get("customfield_10445")),
        })
    return out


def get_issue(key):
    """拉单张票的全部字段（精简版）。"""
    data = _get(f"/rest/api/2/issue/{key}", {"fields": SEARCH_FIELDS})
    f = data.get("fields", {})
    return {
        "key": data.get("key"),
        "summary": f.get("summary") or "",
        "status": (f.get("status") or {}).get("name") if isinstance(f.get("status"), dict) else "",
        "description": _strip_wiki(f.get("description")),
        "components": [c.get("name") for c in (f.get("components") or []) if isinstance(c, dict)],
        "labels": f.get("labels") or [],
        "module": _opt_value(f.get("customfield_12047")),
        "impact": _opt_value(f.get("customfield_10387")) or _opt_value(f.get("customfield_11113")),
        "verify_note": _opt_value(f.get("customfield_10447")),
        "verify_result": _opt_value(f.get("customfield_10597")),
        "file_path": _opt_value(f.get("customfield_11042")),
        "gerrit_patch": _opt_value(f.get("customfield_10445")),
    }


def _opt_value(v):
    """把 Jira 自定义字段的值规整成字符串。支持 dict(value)/list/str。"""
    if v is None:
        return ""
    if isinstance(v, dict):
        return v.get("value") or v.get("name") or ""
    if isinstance(v, list):
        parts = []
        for x in v:
            if isinstance(x, dict):
                parts.append(x.get("value") or x.get("name") or "")
            else:
                parts.append(str(x))
        return ", ".join(p for p in parts if p)
    return str(v)


def _strip_wiki(text):
    """去掉 Jira wiki 标记（{color:...}、换行符号等），保留可读文本。"""
    if not text:
        return ""
    import re
    t = re.sub(r"\{color:[^}]*\}", "", text)
    t = re.sub(r"\{[^}]*\}", "", t)  # 去掉其它 {xxx} 标记
    t = t.replace("\\n", "\n").replace("\\\\", "\\")
    return t.strip()
