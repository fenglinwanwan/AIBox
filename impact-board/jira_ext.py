#!/usr/bin/env python3
"""Jira 扩展：拉取评论、附件（复用 jira.py 的连接与工具函数）。

零第三方依赖，标准库 urllib。认证与证书处理沿用 jira.py（Bearer PAT + 自签证书跳过）。
"""
import json
import os
import re
import urllib.request

from jira import _context, _get, _strip_wiki

# 附件/评论里的 wiki 标记清理（复用 jira._strip_wiki，再补一层）
_WIKI_RE = re.compile(r"\{[^}]*\}")


def clean_body(text):
    """去掉评论/描述里的 Jira wiki 标记，保留可读文本。"""
    if not text:
        return ""
    t = _strip_wiki(text)
    # 去掉残留的 {xxx} 与 h1./h2./h3./h4. 等标记前缀
    t = _WIKI_RE.sub("", t)
    t = re.sub(r"^[hH][1-6]\.\s*", "", t, flags=re.MULTILINE)
    t = re.sub(r"(?m)^\s*[-*]\s+", "- ", t)  # 统一列表符号
    return t.strip()


def get_comments(key):
    """拉单张票的全部评论，返回 [{author, created, body}]。"""
    data = _get(f"/rest/api/2/issue/{key}/comment")
    out = []
    for c in data.get("comments", []) or []:
        author = (c.get("author") or {}).get("displayName") or ""
        created = c.get("created") or ""
        out.append({
            "author": author,
            "created": created,
            "body": clean_body(c.get("body") or ""),
        })
    return out


def get_attachments(key):
    """拉单张票的附件清单，返回 [{filename, mimeType, size, content_url}]。"""
    data = _get(f"/rest/api/2/issue/{key}", {"fields": "attachment"})
    files = (data.get("fields") or {}).get("attachment") or []
    out = []
    for f in files:
        out.append({
            "filename": f.get("filename") or "",
            "mimeType": f.get("mimeType") or "",
            "size": f.get("size") or 0,
            "content_url": f.get("content") or "",
        })
    return out


def download_attachment(content_url, dest):
    """下载单个附件到本地 dest 路径。返回写入的字节数。"""
    req = urllib.request.Request(
        content_url,
        headers={
            "Authorization": f"Bearer {__import__('jira').PAT}",
            "Accept": "*/*",
        },
    )
    with urllib.request.urlopen(req, timeout=120, context=_context()) as resp:
        data = resp.read()
    os.makedirs(os.path.dirname(dest), exist_ok=True) if os.path.dirname(dest) else None
    with open(dest, "wb") as fp:
        fp.write(data)
    return len(data)


def human_size(n):
    """字节数转可读字符串。"""
    try:
        n = int(n)
    except (TypeError, ValueError):
        return str(n)
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}" if unit != "B" else f"{n}B"
        n /= 1024
    return f"{n}B"
