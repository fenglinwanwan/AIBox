#!/usr/bin/env python3
"""飞书交互式卡片：发送 / 更新 / 构建进度卡与结果卡（零第三方依赖）。

用自建应用（app_id/app_secret）换 tenant_access_token，再调 im/v1/messages
发卡片、im/v1/messages/{message_id} patch 更新卡片，实现「实时进度刷新」。

复用 .config 的 [feishu_bot] 段。
"""
import configparser
import json
import os
import time
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
FEISHU_HOST = "https://open.feishu.cn"

_CONFIG_PATH = os.path.join(BASE, ".config")


def _load_bot():
    cfg = configparser.ConfigParser()
    if os.path.exists(_CONFIG_PATH):
        try:
            cfg.read(_CONFIG_PATH, encoding="utf-8")
        except Exception:
            pass
    app_id = cfg.get("feishu_bot", "app_id", fallback="").strip() if cfg.has_section("feishu_bot") else ""
    app_secret = cfg.get("feishu_bot", "app_secret", fallback="").strip() if cfg.has_section("feishu_bot") else ""
    return app_id, app_secret


_token_cache = {"token": "", "expire": 0.0}


def _tenant_token() -> str:
    now = time.time()
    if _token_cache["token"] and _token_cache["expire"] > now + 60:
        return _token_cache["token"]
    app_id, app_secret = _load_bot()
    if not app_id or not app_secret:
        raise RuntimeError("未配置 feishu_bot.app_id / app_secret")
    url = f"{FEISHU_HOST}/open-apis/auth/v3/tenant_access_token/internal"
    payload = json.dumps({"app_id": app_id, "app_secret": app_secret}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(f"获取 tenant_access_token 失败：{data}")
    _token_cache["token"] = data["tenant_access_token"]
    _token_cache["expire"] = now + int(data.get("expire", 7200))
    return _token_cache["token"]


def _post(url, payload):
    token = _tenant_token()
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json; charset=utf-8",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def send_card(chat_id, card_json, uuid=None) -> str:
    """发一张交互式卡片到群，返回 message_id（用于后续 patch）。"""
    url = f"{FEISHU_HOST}/open-apis/im/v1/messages?receive_id_type=chat_id"
    payload = {
        "receive_id": chat_id,
        "msg_type": "interactive",
        "content": json.dumps(card_json, ensure_ascii=False),
    }
    if uuid:
        payload["uuid"] = uuid
    data = _post(url, payload)
    if data.get("code") != 0:
        raise RuntimeError(f"发卡片失败：{data}")
    return data["data"]["message_id"]


def patch_card(message_id, card_json) -> None:
    """用同一 message_id 覆盖更新卡片。"""
    url = f"{FEISHU_HOST}/open-apis/im/v1/messages/{message_id}"
    req = urllib.request.Request(
        url,
        data=json.dumps({"content": json.dumps(card_json, ensure_ascii=False)}, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {_tenant_token()}",
            "Content-Type": "application/json; charset=utf-8",
        },
        method="PATCH",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0:
        raise RuntimeError(f"更新卡片失败：{data}")


# ---------------------------------------------------------------------------
# 卡片构建
# ---------------------------------------------------------------------------
STEP_NAMES = [
    "1. LLM 提取关键信息",
    "2. 模块/票号兜底命中",
    "3. 提取日志证据锚点",
    "4. 查 Jira 历史相似票",
    "5. 查 git 相关提交",
    "6. LLM 综合分析",
    "7. 补关联链接",
]


def _md(text):
    """飞书卡片里的 markdown 文本块。"""
    return {"tag": "markdown", "content": str(text)}


def build_progress_card(ticket_key, summary, steps_done, total=7, note=""):
    """构建进度卡：已完成步骤显示工具/模型/命中/耗时，未完成置灰。"""
    elements = []
    elements.append(_md(f"🩺 **Jira Bug 智能初诊** · {ticket_key}"))
    elements.append(_md(f"**{summary or ''}**"))
    elements.append({"tag": "hr"})

    for i in range(1, total + 1):
        step = steps_done.get(i)
        name = STEP_NAMES[i - 1]
        if step:
            model = f" · 模型 {step['model']}" if step.get("model") else ""
            hits = f" · 命中 {step['hits']}" if step.get("hits") is not None else ""
            line = f"✅ {name}  →  {step['tool']}{model}{hits}  ·  {step['elapsed_ms']}ms"
        else:
            line = f"⬜ {name}"
        elements.append(_md(line))

    if note:
        elements.append(_md(note))
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"{ticket_key} 初诊中…"},
            "template": "blue",
        },
        "elements": elements,
    }


def build_result_card(ticket_key, summary, result):
    """构建完整结果卡。

    ★ 2026-11-27：改为委托统一渲染层 render.to_feishu_card()，与文本报告/网页同源，
      不会再出现「网页有某字段、卡片没有」的不一致。
    """
    import render
    return render.to_feishu_card(ticket_key, summary, result)


def build_error_card(ticket_key, err):
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"{ticket_key} 初诊失败"},
            "template": "red",
        },
        "elements": [_md(f"分析出错：{err}")],
    }
