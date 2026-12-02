#!/usr/bin/env python3
"""回归排查看板 —— 飞书可交互机器人回调服务。

用户在飞书群里 @机器人 + 问题描述（可附带日志文件），本服务收到
im.message.receive_v1 事件后，复用 server.analyze() 内核做分析，再把结果
回贴到群里。

纯标准库实现，零第三方依赖。加密策略未启用（明文回调 + 验签）。

用法：
  python3 feishu_bot.py              # 默认 0.0.0.0:8802
  python3 feishu_bot.py --port 8802
  python3 feishu_bot.py --dry-run    # 只打印解析与渲染结果，不真回贴

配置在 .config 的 [feishu_bot] 段：
  app_id / app_secret / verify_token / port
"""
import configparser
import hashlib
import json
import os
import re
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

# 让本目录的 server / llm / jira / modules 可被 import
BASE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, BASE)

import server as server_mod  # noqa: E402

# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
APP_ID = ""
APP_SECRET = ""
VERIFY_TOKEN = ""
PORT = 8802
DRY_RUN = False

# 飞书开放平台 API 根地址
FEISHU_HOST = "https://open.feishu.cn"

_CONFIG_PATH = os.path.join(BASE, ".config")


def _load_config():
    global APP_ID, APP_SECRET, VERIFY_TOKEN, PORT
    if not os.path.exists(_CONFIG_PATH):
        return
    cfg = configparser.ConfigParser()
    try:
        cfg.read(_CONFIG_PATH, encoding="utf-8")
    except Exception:
        return
    if not cfg.has_section("feishu_bot"):
        return
    APP_ID = cfg.get("feishu_bot", "app_id", fallback="").strip()
    APP_SECRET = cfg.get("feishu_bot", "app_secret", fallback="").strip()
    VERIFY_TOKEN = cfg.get("feishu_bot", "verify_token", fallback="").strip()
    try:
        PORT = int(cfg.get("feishu_bot", "port", fallback=str(PORT)).strip())
    except (ValueError, TypeError):
        pass


# ---------------------------------------------------------------------------
# 飞书 API 基础调用
# ---------------------------------------------------------------------------
_token_cache = {"token": "", "expire": 0.0}


def _get_tenant_token() -> str:
    """获取并缓存 tenant_access_token（约 2 小时有效）。"""
    now = time.time()
    if _token_cache["token"] and _token_cache["expire"] > now + 60:
        return _token_cache["token"]
    if not APP_ID or not APP_SECRET:
        raise RuntimeError("未配置 feishu_bot.app_id / app_secret")
    url = f"{FEISHU_HOST}/open-apis/auth/v3/tenant_access_token/internal"
    payload = json.dumps({"app_id": APP_ID, "app_secret": APP_SECRET}).encode("utf-8")
    req = urllib.request.Request(
        url, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(f"获取 tenant_access_token 失败：{data}")
    _token_cache["token"] = data["tenant_access_token"]
    _token_cache["expire"] = now + int(data.get("expire", 7200))
    return _token_cache["token"]


def _reply_message(message_id: str, text: str) -> None:
    """回复一条文本消息到群/单聊（reply 到原 message_id）。"""
    token = _get_tenant_token()
    url = f"{FEISHU_HOST}/open-apis/im/v1/messages/{message_id}/reply"
    # 飞书 text 消息 content 是 JSON 字符串
    content = json.dumps({"text": text}, ensure_ascii=False)
    payload = json.dumps({"msg_type": "text", "content": content}).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(f"回贴消息失败：{data}")


def _download_file(message_id: str, file_key: str) -> bytes:
    """下载用户上传的日志文件原始内容。"""
    token = _get_tenant_token()
    url = (
        f"{FEISHU_HOST}/open-apis/im/v1/messages/{message_id}/resources/"
        f"{urllib.parse.quote(file_key, safe='')}?type=file"
    )
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read()


# ---------------------------------------------------------------------------
# 验签
# ---------------------------------------------------------------------------
def _verify_signature(timestamp: str, nonce: str, signature: str, body: bytes) -> bool:
    """飞书验签：SHA256(timestamp + nonce + encryptKey + body)，encryptKey 为空。"""
    if not timestamp or not nonce or not signature:
        return False
    raw = (timestamp + nonce + "" + body.decode("utf-8", errors="replace")).encode("utf-8")
    expect = hashlib.sha256(raw).hexdigest()
    return hmac_compare(expect, signature)


def hmac_compare(a: str, b: str) -> bool:
    """常量时间字符串比较，避免时序侧信道。"""
    if len(a) != len(b):
        return False
    result = 0
    for x, y in zip(a, b):
        result |= ord(x) ^ ord(y)
    return result == 0


# ---------------------------------------------------------------------------
# 事件解析
# ---------------------------------------------------------------------------
def _parse_message_event(body: dict):
    """从 im.message.receive_v1 事件体里解析出 message_id / chat_id / 文本 / file_key。"""
    event = body.get("event", {}) or {}
    message = event.get("message", {}) or {}
    message_id = message.get("message_id", "")
    chat_id = message.get("chat_id", "")
    message_type = message.get("message_type", "")
    file_key = message.get("file_key", "") or ""

    text = ""
    if message_type == "text":
        # content 是 JSON 字符串
        try:
            content = json.loads(message.get("content", "{}") or "{}")
            text = content.get("text", "") or ""
        except Exception:
            text = message.get("content", "") or ""

    return {
        "message_id": message_id,
        "chat_id": chat_id,
        "message_type": message_type,
        "text": text,
        "file_key": file_key,
    }


def _strip_mentions(text: str) -> str:
    """去掉 @机器人 之类的 @ 提及，只留正文。"""
    # 飞书 text 里 @ 通常表现为 @_user_1 或 @所有人 之类的占位，这里保守去空白
    text = re.sub(r"@\S+", "", text)
    return text.strip()


# ---------------------------------------------------------------------------
# 结果渲染成飞书文本
# ---------------------------------------------------------------------------
MAX_REPLY_CHARS = 4000  # 单条回复可读性上限；超长报告按块拆成多条连续回复


def render_result(result: dict, orig_len: int, key: str = "", max_chars: int = 0) -> str:
    """把 analyze() 的结构化结果渲染成飞书文本消息。

    ★ 2026-11-27：改为委托统一渲染层 render.to_text()，与网页/卡片同源。
    max_chars=0 表示不截断（超长由调用方按块拆成多条回复）。
    """
    import render
    tickets = (result.get("extract") or {}).get("tickets") or []
    key = key or (tickets[0] if tickets else "分析结果")
    return render.to_text(key, "", result, max_chars=max_chars)


def _split_blocks(text: str, limit: int):
    """按报告块分隔线切分，每条 ≤ limit；单个块仍超长时按行硬切。

    ★ 2026-11-27：此前超过 4000 字直接截断，证据/名词段被切掉；现在拆成
    多条连续回复，不丢内容。
    """
    parts = []
    cur = ""
    for para in text.split("\n" + "─" * 30 + "\n"):
        if not para.strip():
            continue
        if cur and len(cur) + len(para) > limit:
            parts.append(cur.rstrip())
            cur = para
        else:
            cur = cur + ("\n" + "─" * 30 + "\n") + para if cur else para
    if cur.strip():
        parts.append(cur.rstrip())
    out = []
    for p in parts:
        if len(p) <= limit:
            out.append(p)
            continue
        tmp = ""
        for line in p.split("\n"):
            if tmp and len(tmp) + len(line) + 1 > limit:
                out.append(tmp)
                tmp = line
            else:
                tmp = (tmp + "\n" + line) if tmp else line
        if tmp:
            out.append(tmp)
    return out


# ---------------------------------------------------------------------------
# 事件处理
# ---------------------------------------------------------------------------
def handle_event(body: dict) -> None:
    """后台线程：解析事件 → 调 analyze → 回贴。"""
    msg = _parse_message_event(body)
    message_id = msg["message_id"]
    text = _strip_mentions(msg["text"])

    # 有文件：下载并拼到文本里
    log_text = ""
    if msg["file_key"]:
        try:
            raw = _download_file(message_id, msg["file_key"])
            log_text = raw.decode("utf-8", errors="replace")
        except Exception as e:
            print(f"[下载文件失败] {e}", file=sys.stderr)
            log_text = f"\n（日志文件下载失败：{e}）"

    full_text = (text + "\n\n【日志】\n" + log_text).strip()
    if not text and not log_text:
        _reply_message(message_id, "请 @我 并附上问题描述（可再上传日志文件），我来做回归排查分析。")
        return

    # 先回一条「分析中」，避免群里长时间没反应
    try:
        _reply_message(message_id, "收到，正在查询 Jira 历史库 + git 提交库并综合分析，请稍候…")
    except Exception as e:
        print(f"[占位回贴失败] {e}", file=sys.stderr)

    try:
        result = server_mod.analyze(full_text)
    except Exception as e:
        print(f"[分析失败] {e}", file=sys.stderr)
        _reply_message(message_id, f"分析过程中出错：{e}")
        return

    if isinstance(result, dict) and result.get("error"):
        _reply_message(message_id, f"分析失败：{result['error']}")
        return

    rendered = render_result(result, len(full_text))
    chunks = _split_blocks(rendered, MAX_REPLY_CHARS)
    for i, chunk in enumerate(chunks, 1):
        piece = f"（{i}/{len(chunks)}）\n{chunk}" if len(chunks) > 1 else chunk
        try:
            _reply_message(message_id, piece)
        except Exception as e:
            print(f"[结果回贴失败 {i}/{len(chunks)}] {e}", file=sys.stderr)


# ---------------------------------------------------------------------------
# HTTP 回调服务
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def _send(self, body: bytes, status: int = 200, ctype: str = "application/json"):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw = self.rfile.read(length)

        # 验签（encryptKey 为空）
        timestamp = self.headers.get("X-Lark-Request-Timestamp", "")
        nonce = self.headers.get("X-Lark-Request-Nonce", "")
        signature = self.headers.get("X-Lark-Signature", "")
        if signature and not _verify_signature(timestamp, nonce, signature, raw):
            self._send(b'{"error":"invalid signature"}', status=401)
            return

        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:
            body = {}

        # URL 验证：必须 1 秒内原样返回 challenge
        if body.get("type") == "url_verification":
            challenge = body.get("challenge", "")
            self._send(json.dumps({"challenge": challenge}).encode("utf-8"))
            return

        # 只处理收消息事件
        header_type = self.headers.get("X-Lark-Event-Type", "")
        if body.get("header", {}).get("event_type") == "im.message.receive_v1" or \
           header_type == "im.message.receive_v1":
            if DRY_RUN:
                msg = _parse_message_event(body)
                text = _strip_mentions(msg["text"])
                print(f"[dry-run] 收到消息 message_id={msg['message_id']} "
                      f"type={msg['message_type']} text={text!r} file_key={msg['file_key']!r}")
                # 假分析，只看渲染
                fake = {"regressions": [], "analysis": {"conclusion": "（dry-run）", "advice": ""},
                        "issues": [], "commits": []}
                print(render_result(fake, len(text)))
            else:
                # 立刻回 200，后台线程做耗时分析
                threading.Thread(target=handle_event, args=(body,), daemon=True).start()
            self._send(b'{"code":0}')
            return

        self._send(b'{"error":"unsupported event"}', status=400)

    def log_message(self, *args):
        pass  # 静默访问日志


def main():
    global DRY_RUN
    args = sys.argv[1:]
    if "--dry-run" in args:
        DRY_RUN = True
        args.remove("--dry-run")
    for i, a in enumerate(args):
        if a == "--port" and i + 1 < len(args):
            try:
                PORT = int(args[i + 1])
            except ValueError:
                pass
        elif a.isdigit():
            try:
                PORT = int(a)
            except ValueError:
                pass

    _load_config()

    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"回归排查看板飞书机器人已启动: 0.0.0.0:{PORT}")
    print(f"app_id 已配置: {'是' if APP_ID else '否'}")
    print(f"加密策略: 未启用（明文回调）")
    if DRY_RUN:
        print("DRY-RUN 模式：只打印，不真回贴")
    server.serve_forever()


if __name__ == "__main__":
    main()
