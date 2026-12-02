#!/usr/bin/env python3
"""LLM 网关调用 + 回归分析专用 prompt。

复用 ail-commit-board 的网关调用方式：标准库 urllib.request，Bearer 认证，
网关 https://llm-gateway.internal.example.com/v1/chat/completions。零第三方依赖。
"""
import configparser
import json
import os
import re
import urllib.request

# 默认值（网关地址、模型可公开）；API_KEY 从 .config 读取
BASE_URL = "https://llm-gateway.internal.example.com/v1/chat/completions"
API_KEY = ""
MODEL = "deepseek-v4-pro"

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".config")


def _load_config():
    """从 .config（INI，已 gitignore）读取 [gateway] 配置。"""
    if not os.path.exists(_CONFIG_PATH):
        return
    cfg = configparser.ConfigParser()
    try:
        cfg.read(_CONFIG_PATH, encoding="utf-8")
    except Exception:
        return
    if not cfg.has_section("gateway"):
        return
    global BASE_URL, API_KEY, MODEL
    BASE_URL = cfg.get("gateway", "base_url", fallback=BASE_URL).strip() or BASE_URL
    API_KEY = cfg.get("gateway", "api_key", fallback="").strip()
    MODEL = cfg.get("gateway", "model", fallback=MODEL).strip() or MODEL


_load_config()


def call_llm(user_content, system=None, max_tokens=None, model=None):
    """调内部网关，返回文本内容。失败抛异常（由调用方决定降级策略）。"""
    payload = {
        "model": model or MODEL,
        "messages": [
            {"role": "system", "content": system or ""},
            {"role": "user", "content": user_content},
        ],
        "max_tokens": max_tokens or 1200,
        "temperature": 0.3,
    }
    req = urllib.request.Request(
        BASE_URL,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {API_KEY}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    text = (body["choices"][0]["message"]["content"] or "").strip()
    if not text:
        raise RuntimeError(f"模型 {model or MODEL} 返回空内容")
    return text


# ---------------------------------------------------------------------------
# 第一步：从「问题描述 + 日志」提取关键信息
# ---------------------------------------------------------------------------
EXTRACT_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 AI 桌面的回归排查助手。用户会给你一段「问题描述 + 日志」的混合文本，"
    "请你从中提取用于后续检索的关键信息。只输出下面这个固定格式的纯文本，不要输出任何多余的话、"
    "不要用 JSON、不要加序号以外的装饰：\n\n"
    "【症状关键词】\n"
    "用逗号分隔的 3~8 个核心关键词（现象、组件、动作，如：卡片光效、叠加、语音助手、动画指令）\n\n"
    "【涉及模块】\n"
    "用逗号分隔的模块名，只从这些里选：卡片光效、占位球/气泡、胶囊、桌面工作区、卡片/组件、"
    "语音助手/语音形象、视窗/屏幕、壁纸、小窗、动画、图形渲染、任务视图、卡片推荐。没有明显归属就写「未知」。\n\n"
    "【日志关键报错】\n"
    "日志里出现的异常类名、关键堆栈帧、错误信息，逗号分隔；没有就写「无」。\n\n"
    "【票号】\n"
    "文本里出现的 Jira 票号（ISSUE-xxx / ISSUE-xxx / ISSUE-xxx / ISSUE-xxx 等），逗号分隔；没有就写「无」。"
)


def parse_extract(text):
    """把 LLM 的 EXTRACT 输出解析成 dict。逐段解析，容错。

    支持两种格式：
      - 标签单独占一行，值在下一行（可能多个值，逗号分隔）
      - 标签和值同行（如「【涉及模块】语音助手/语音形象, 视窗/屏幕」）
    值按逗号/分号拆分，去掉前导序号和「无/未知」占位。
    """
    result = {"keywords": [], "modules": [], "errors": [], "tickets": []}
    cur = None
    sections = {
        "【症状关键词】": "keywords",
        "【涉及模块】": "modules",
        "【日志关键报错】": "errors",
        "【票号】": "tickets",
    }
    skip_vals = {"无", "未知", "无。", "未知。", "无，", "未知，", "none", "null", ""}

    def add_vals(key, raw):
        if not raw:
            return
        # 去掉标签本身（若同行）
        for tag in sections:
            raw = raw.replace(tag, " ")
        # 按逗号/分号拆成多个值
        for piece in re.split(r"[,;，；、]", raw):
            val = piece.lstrip("0123456789.、-• ").strip()
            if val and val not in skip_vals:
                result[key].append(val)

    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        # 同行：标签后面直接跟值
        matched = False
        for tag, key in sections.items():
            if s.startswith(tag):
                cur = key
                add_vals(key, s[len(tag):])
                matched = True
                break
        if matched:
            continue
        if cur:
            add_vals(cur, s)

    # 去重 + 模块里去掉「未知」
    for k in result:
        result[k] = list(dict.fromkeys(result[k]))
    result["modules"] = [m for m in result["modules"] if m and m != "未知"]
    return result


# ---------------------------------------------------------------------------
# 第二步：综合历史票 + commit，输出回归场景 + 问题分析
# ---------------------------------------------------------------------------
ANALYZE_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 AI 桌面（车机 Android）的回归排查助手。用户输入了一段「问题描述 + 日志」，"
    "我已从 Jira 历史 bug 库和 git 提交历史里查到相关材料。请产出一份**给人看的、能照着执行**的报告。\n\n"
    "写作要求（很重要，决定报告能不能看懂）：\n"
    "1. 结论只说一次，后面各段不要重复同一句话换个说法。\n"
    "2. 因果链要写成「A 导致 B，B 导致 C」的连续句子，不要只抛结论。\n"
    "3. 出现代码/系统术语（如 notOnHost、appWidgetId、Surface、Binder）时，"
    "第一次出现要在括号里用一句大白话解释它是什么。\n"
    "4. 不要用「相关」「可能存在问题」这类空话，要指名具体类名/方法名/字段名。\n"
    "5. 证据不足就直接写「证据不足，需要确认 X」，不要编。\n\n"
    "只输出下面这个固定格式的纯文本（不要 JSON、不要 markdown 标题、不要额外解释）：\n\n"
    "=== 结论 ===\n"
    "【责任方】这一行只写「模块名 → 类名或文件名」，不要写任何括号说明。"
    "定位不到具体类时整行就写「模块名 → 待确认」。\n"
    "【故障链】用 3~5 个「→」连接的短句，讲清从触发到现象的完整因果链。"
    "每一环都要是具体的动作或状态，例如："
    "「OTA 后旧 user18 的 launcher 未退出 → 新 user22 launcher 同时申请卡片 id "
    "→ framework 跨 user 复用同号 appWidgetId（系统给每张卡分配的全局编号）"
    "→ 新 user 拿到的 id 实际属于旧 user → 新 user 判定 notOnHost（卡片不在自己的宿主上）直接跳过 "
    "→ 只剩地图卡」。\n"
    "【置信度】高 / 中 / 低，并用半句话说明为什么（如「日志直接命中分配冲突」「仅凭现象推断」）。\n\n"
    "=== 下一步 ===\n"
    "按优先级给 2~4 条行动项，每行格式：\n"
    "优先级 | 谁做 | 做什么\n"
    "其中：优先级 = P0/P1/P2；谁做 = 开发/测试/待确认（分不清就写「待确认」）；"
    "做什么 = 一句可执行的动作（查哪个方法、跑哪个场景、找谁确认）。\n\n"
    "=== 回归场景 ===\n"
    "每行一条，固定 6 段用 | 分隔：\n"
    "场景描述 | 触发点 | 责任方 | 证据强度 | 来源 | 依据\n"
    "其中：\n"
    "  场景描述 = 要验证什么（必须是可验收的一句话，不要复述现象）；\n"
    "  触发点 = 什么操作/信号/时刻会触发（如「OTA 完成后旧 user 未退出时进桌面」）；\n"
    "  责任方 = 归属哪个模块；\n"
    "  证据强度 = 强（历史票或 commit 直接命中）/ 中（跨票推断）/ 弱（纯推断）；\n"
    "  来源 = 历史票 / commit / 推断；\n"
    "  依据 = 为什么要回归它，必须引用具体票号或 commit 短码。\n"
    "关于 commit 的 Test suggest（同事手写的真实验证步骤）：\n"
    "  - 若某条 Test suggest 验证的**正是本次故障链会影响到的功能**，优先原样采纳成回归场景"
    "（来源写 commit，依据写「来自提交 xxxxxxx 的 Test suggest」）；\n"
    "  - 若它只是同一模块下**另一个不相关的 bug**的验证步骤（比如本次是卡片分配失败，"
    "而它测的是卡片堆叠动画），**不要采纳**，宁可少给场景也不要凑数。\n"
    "  - 判断标准：这条场景能不能验证到本次【故障链】里的任意一环？不能就丢掉。\n"
    "证据强度只看「与本次问题的相关性」，不看来源：直接命中本次根因=强，"
    "同一链路旁证=中，仅同模块=弱。\n"
    "最多 5 条，按证据强度降序；相关性不足时给 2~3 条即可，不要凑数。\n\n"
    "=== 风险 ===\n"
    "【连带隐患】1~3 条这个根因可能引发的其它问题，分号分隔。每条要说清「哪个场景下会怎么表现」。\n"
    "【已排除】分析中排除掉的方向 + 为什么排除，分号分隔；没有写「无」。\n"
    "【待确认】结论依赖但还没证实的关键点，每条写成「需确认：…（怎么确认）」；没有写「无」。\n\n"
    "=== 名词 ===\n"
    "本报告里出现过的、非本模块同事可能看不懂的术语，每行「术语 = 一句大白话解释」。"
    "最多 5 条，只解释报告里真的出现过的；没有就写「无」。"
)


def parse_analyze(text):
    """把 LLM 的 ANALYZE 输出解析成结构化结果。逐行纯文本协议，容错。

    新协议（2026-11-27 改版）五段：结论 / 下一步 / 回归场景 / 风险 / 名词。
    旧协议（一句话结论 / 责任方定位 / 问题分析 / 反证 / 假设与待确认）仍兼容解析，
    因为网页端可能还缓存着旧结果。
    """
    regressions = []
    analysis = {
        "owner_module": "",   # 责任方模块
        "owner_cls": "",      # 责任方具体类/文件
        "chain": "",          # 故障链（A → B → C）
        "confidence": "",     # 置信度 + 理由
        "actions": [],        # [{priority, who, what}]
        "risks": [],          # 连带隐患
        "excluded": [],       # 已排除
        "todo": [],           # 待确认
        "glossary": [],       # [{term, desc}]
        # —— 兼容旧字段（渲染层逐步迁移，先保留不报错）——
        "conclusion": "",
        "expect_actual": "",
        "advice": "",
        "rebuttal": [],
        "assumptions": [],
        "ownership": [],
    }

    section = None
    headers = {
        "=== 结论 ===": "concl",
        "=== 下一步 ===": "next",
        "=== 回归场景 ===": "reg",
        "=== 风险 ===": "risk",
        "=== 名词 ===": "glos",
        # 旧协议表头
        "=== 一句话结论 ===": "legacy_concl",
        "=== 责任方定位 ===": "legacy_own",
        "=== 问题分析 ===": "legacy_analysis",
        "=== 反证 ===": "legacy_reb",
        "=== 假设与待确认 ===": "legacy_assume",
    }

    def split_semi(raw):
        return [x.strip(" -•") for x in re.split(r"[;；]", raw) if x.strip(" -•") and x.strip(" -•") != "无"]

    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        hit = None
        for h, name in headers.items():
            if s.startswith(h):
                hit = name
                break
        if hit:
            section = hit
            continue

        # ---- 结论段的三个子标签 ----
        if s.startswith("【责任方】"):
            val = s.replace("【责任方】", "").strip()
            # 「模块 → 类」拆开
            if "→" in val:
                mod, cls = val.split("→", 1)
                analysis["owner_module"] = mod.strip()
                analysis["owner_cls"] = cls.strip()
            else:
                analysis["owner_module"] = val
            continue
        if s.startswith("【故障链】"):
            analysis["chain"] = s.replace("【故障链】", "").strip()
            section = "chain_cont"
            continue
        if s.startswith("【置信度】"):
            analysis["confidence"] = s.replace("【置信度】", "").strip()
            continue
        if s.startswith("【连带隐患】"):
            analysis["risks"] = split_semi(s.replace("【连带隐患】", ""))
            continue
        if s.startswith("【已排除】"):
            analysis["excluded"] = split_semi(s.replace("【已排除】", ""))
            continue
        if s.startswith("【待确认】"):
            analysis["todo"] = split_semi(s.replace("【待确认】", ""))
            continue
        # 旧协议子标签（兼容）
        if s.startswith("【本期待 vs 实际】"):
            analysis["expect_actual"] = s.replace("【本期待 vs 实际】", "").strip()
            continue
        if s.startswith("【建议】"):
            analysis["advice"] = s.replace("【建议】", "").strip()
            continue
        if s.startswith("【责任方："):
            analysis["conclusion"] = s
            continue

        # ---- 分段正文 ----
        if section == "chain_cont":
            # 故障链可能换行续写
            analysis["chain"] = (analysis["chain"] + " " + s).strip()
        elif section == "next":
            parts = [x.strip() for x in s.split("|")]
            if len(parts) >= 2:
                pri = parts[0].lstrip("-• ").strip()
                who = parts[1] if len(parts) > 1 else ""
                what = parts[2] if len(parts) > 2 else ""
                if not what and who:
                    what, who = who, "待确认"
                m = re.search(r"P\d", pri)
                analysis["actions"].append({
                    "priority": m.group(0) if m else pri[:4],
                    "who": who or "待确认",
                    "what": what,
                })
        elif section == "reg":
            parts = s.split("|")
            if len(parts) >= 2:
                scene = parts[0].strip().lstrip("0123456789.、-• ")
                trigger = parts[1].strip() if len(parts) > 1 else ""
                owner = parts[2].strip() if len(parts) > 2 else ""
                strength = parts[3].strip() if len(parts) > 3 else "弱"
                source = parts[4].strip() if len(parts) > 4 else "推断"
                why = parts[5].strip() if len(parts) > 5 else ""
                if "commit" in source.lower() or "提交" in source:
                    source = "commit"
                elif "历史" in source or "票" in source or "jira" in source.lower():
                    source = "历史票"
                else:
                    source = "推断"
                strength = "强" if "强" in strength else ("中" if "中" in strength else "弱")
                if scene:
                    regressions.append({
                        "scene": scene, "trigger": trigger, "owner": owner,
                        "strength": strength, "source": source, "why": why,
                    })
        elif section == "glos":
            if s == "无":
                continue
            if "=" in s:
                t, d = s.split("=", 1)
                analysis["glossary"].append({"term": t.strip(" -•"), "desc": d.strip()})
        elif section == "legacy_concl":
            analysis["conclusion"] = (analysis["conclusion"] + " " + s).strip()
        elif section == "legacy_own":
            parts = s.split("|")
            if len(parts) >= 2:
                analysis["ownership"].append({
                    "module": parts[0].strip(),
                    "cls": parts[1].strip() if len(parts) > 1 else "",
                    "why": parts[2].strip() if len(parts) > 2 else "",
                })
        elif section == "legacy_analysis":
            analysis["advice"] = (analysis["advice"] + " " + s).strip()
        elif section == "legacy_reb":
            analysis["rebuttal"].extend(split_semi(s))
        elif section == "legacy_assume":
            if s != "无":
                analysis["assumptions"].append(s)

    # ---- 新旧字段互填，渲染层无论读哪个都有值 ----
    if not analysis["conclusion"]:
        parts = []
        if analysis["owner_module"]:
            own = analysis["owner_module"]
            if analysis["owner_cls"] and analysis["owner_cls"] != "待确认":
                own += " → " + analysis["owner_cls"]
            parts.append(f"【责任方：{own}】")
        if analysis["chain"]:
            parts.append(analysis["chain"])
        analysis["conclusion"] = "".join(parts)
    if not analysis["rebuttal"]:
        analysis["rebuttal"] = analysis["excluded"]
    if not analysis["assumptions"]:
        analysis["assumptions"] = analysis["todo"]
    if not analysis["advice"] and analysis["actions"]:
        analysis["advice"] = "；".join(
            f"{a['priority']} {a['who']}：{a['what']}" for a in analysis["actions"])
    if not analysis["ownership"] and analysis["owner_module"]:
        analysis["ownership"] = [{
            "module": analysis["owner_module"],
            "cls": analysis["owner_cls"] or "待确认",
            "why": analysis["confidence"],
        }]

    return {"regressions": regressions, "analysis": analysis}


# ---------------------------------------------------------------------------
# 撞车巡检：同事改动 × 我的改动 对齐分析（sync_report.enrich 用）
# ---------------------------------------------------------------------------
ALIGN_SYSTEM_PROMPT = (
    "你是车机（车载桌面系统 / AI 桌面）团队的代码冲突评审专家。"
    "给你两条改动：同事的 diff 和我的 diff，它们改到了同一批文件、甚至同一批代码位置。\n\n"
    "请先分别读懂两边各改了什么，再判断会不会冲突，最后给出**我能照着做**的行动项。\n"
    "只输出 JSON（不要解释、不要 markdown）：\n"
    "{\n"
    '  "same_root_cause": true/false,\n'
    '  "conflict_risk": "高|中|低",\n'
    '  "verdict": "一句话结论：同一根因的两种修法 / 各自修不同 bug 但踩同一处 / 一方会覆盖另一方",\n'
    '  "peer_summary": ["同事改了什么，2~3 条。每条必须点名文件 + 具体改动，写成『文件名：把 A 改成了 B』，不要写『优化了监听逻辑』这种空话"],\n'
    '  "evidence": ["判断依据，必须引用两边的具体函数/字段/行，1~3 条"],\n'
    '  "my_actions": [{"priority": "P0/P1/P2", "what": "我需要做的具体动作，可直接照着执行（改哪个函数、保留谁新增的什么参数、找谁确认谁先合入）"}],\n'
    '  "align_action": "建议怎么对齐（一句话：谁留谁让、谁先合入、谁负责 rebase）",\n'
    '  "regressions": [{"scene": "重建后要回归的场景", "check": "PASS 看到什么算过 / FAIL 看到什么算没过", "log": "可直接 grep 的日志关键字，逗号分隔"}],\n'
    '  "confidence": "高|中|低"\n'
    "}\n\n"
    "写作要求：\n"
    "1. peer_summary 是给『我』看同事干了什么的，要具体到『把 setState+reportTouchFocus 两连调合并成 reportTouchFocusAndUpdateState』这种粒度。\n"
    "2. my_actions 按优先级排：P0=不改就会被覆盖/合不进去，P1=建议做，P2=找人对齐。每条都能直接照着做。\n"
    "3. regressions 的 check 必须写清 PASS 和 FAIL 各看到什么现象；log 给能直接 grep 的 tag/类名。\n"
    "4. 证据不足就 confidence=低 并如实说「我的 diff 无法确认」，不要编。"
)


def parse_align(raw):
    """解析 ALIGN 输出的 JSON。兼容旧协议（verdict/evidence/align_action/
    regression_impact/confidence 八个字段），旧 reports/*.json 重渲染不崩。

    输出统一为：{same_root_cause, conflict_risk, verdict, peer_summary[],
    evidence[], my_actions[{priority,what}], align_action, regressions[
    {scene,check,log}], confidence}。
    """
    if not raw or not raw.strip():
        return None
    text = raw.strip()
    # 剥掉 markdown 代码块包裹（```json ... ``` 或 ``` ... ```）
    m = re.search(r"```(?:json)?\s*\n?(.*?)\n?```", text, re.S)
    if m:
        text = m.group(1).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0:
        return None
    data = None
    body = text[start:end + 1]
    try:
        data = json.loads(body)
    except Exception:
        # ★ 容错：JSON 被 max_tokens 截断（缺闭合括号）时，按栈补齐。
        #   扫描未闭合的 { [ ，逆序补 } ]，最多试几轮。
        for _ in range(4):
            stack = []
            in_str = False
            esc = False
            for ch in body:
                if in_str:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == '"':
                        in_str = False
                    continue
                if ch == '"':
                    in_str = True
                elif ch in "{[":
                    stack.append(ch)
                elif ch in "}]":
                    if stack:
                        stack.pop()
            if not stack:
                break
            # 逆序补闭合符
            closes = "".join("}" if ch == "{" else "]" for ch in reversed(stack))
            body += closes
            try:
                data = json.loads(body)
                break
            except Exception:
                # 补齐后仍失败：删掉末尾不完整的片段（截断处残留半个字段值）
                cut = body.rfind(",")
                if cut > 0:
                    body = body[:cut]
        if data is None:
            return None
    if not isinstance(data, dict):
        return None
    out = {
        "same_root_cause": data.get("same_root_cause"),
        "conflict_risk": data.get("conflict_risk", ""),
        "verdict": data.get("verdict", ""),
        "peer_summary": data.get("peer_summary") or [],
        "evidence": data.get("evidence") or [],
        "my_actions": data.get("my_actions") or [],
        "align_action": data.get("align_action", ""),
        "regressions": data.get("regressions") or [],
        "confidence": data.get("confidence", ""),
    }
    # 旧协议兼容：regression_impact 是一句话列表 → 转成 regressions[{scene}]
    if not out["regressions"] and data.get("regression_impact"):
        out["regressions"] = [{"scene": s, "check": "", "log": ""}
                              for s in data["regression_impact"] if isinstance(s, str)]
    # 旧协议只有 align_action 时，转成一条 P1 行动项兜底
    if not out["my_actions"] and out["align_action"]:
        out["my_actions"] = [{"priority": "P1", "what": out["align_action"]}]
    # 字段类型兜底：LLM 偶尔把数组写成字符串
    if isinstance(out["my_actions"], str):
        out["my_actions"] = [{"priority": "P1", "what": out["my_actions"]}]
    if isinstance(out["peer_summary"], str):
        out["peer_summary"] = [out["peer_summary"]]
    if isinstance(out["regressions"], str):
        out["regressions"] = [{"scene": out["regressions"], "check": "", "log": ""}]
    # my_actions 元素规整：字符串转 dict、缺优先级补 P1
    acts = []
    for a in out["my_actions"]:
        if isinstance(a, str):
            a = {"priority": "P1", "what": a}
        if not isinstance(a, dict):
            continue
        if not re.search(r"P\d", str(a.get("priority", ""))):
            a["priority"] = "P1"
        acts.append(a)
    out["my_actions"] = acts
    return out


# ---------------------------------------------------------------------------
# 第三步：深挖单条回归场景（勾选后触发），出详细排查步骤
# ---------------------------------------------------------------------------
DEEPDIVE_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 AI 桌面（车机 Android）的回归排查助手。给你一条回归场景，"
    "请产出**测试同事能直接照着执行、不用再问人**的验证卡片。\n\n"
    "写作要求：\n"
    "1. 前置条件要写清「怎么把系统造到这个状态」，不能只写「已 OTA」这种结果态。\n"
    "2. 步骤要带座位/屏幕/时序（主驾还是副驾、哪块屏、先做什么后做什么）。\n"
    "3. 判定标准必须是看得见的现象，PASS 和 FAIL 都要写。\n"
    "4. 日志关键字给能直接 grep 的 tag/类名，不要给中文描述。\n"
    "5. 不确定的地方写「需确认：…」，不要编造步骤。\n\n"
    "只输出下面这个固定格式的纯文本（不要 JSON、不要额外解释）：\n\n"
    "【前置条件】\n"
    "1~3 条，怎么把车机/台架造到能触发这个场景的状态。\n\n"
    "【复现步骤】\n"
    "1~5 步，每步一行，写清在哪块屏、什么座位、做什么操作、等多久。\n\n"
    "【判定标准】\n"
    "PASS：看到什么算通过\n"
    "FAIL：看到什么算没修好\n\n"
    "【看哪些日志】\n"
    "可直接 grep 的关键字 / tag / 类名，逗号分隔。\n\n"
    "【查哪段代码】\n"
    "最可能出问题的类 / 方法，以及要重点看的分支条件。\n\n"
    "【为什么要测这条】\n"
    "一句话说明这条场景和本次根因的关系（引用票号或 commit 短码）。"
)


def parse_deepdive(text):
    """解析 DEEPDIVE 输出为结构化 dict。逐段纯文本协议，容错。

    2026-11-27 扩展：新增 precondition（前置条件）、pass_cond / fail_cond（判定标准拆开）、
    why（为什么要测）。旧字段 expect_actual / verdict 继续保留，没有新字段时兜底填充。
    """
    result = {
        "precondition": [],   # 前置条件
        "repro": [],          # 复现步骤
        "pass_cond": "",      # PASS 判定
        "fail_cond": "",      # FAIL 判定
        "log_keywords": [],   # 看哪些日志
        "code": "",           # 查哪段代码
        "why": "",            # 为什么要测这条
        "expect_actual": "",  # 兼容旧字段
        "verdict": "",        # 兼容旧字段
    }
    cur = None
    tags = {
        "【前置条件】": "precondition",
        "【复现步骤】": "repro",
        "【判定标准】": "verdict_block",
        "【看哪些日志】": "log_keywords",
        "【查哪段代码】": "code",
        "【为什么要测这条】": "why",
        "【预期 vs 异常】": "expect_actual",   # 旧协议
    }
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        hit = None
        for t, name in tags.items():
            if s.startswith(t):
                hit = name
                rest = s[len(t):].strip()
                break
        if hit:
            cur = hit
            if not rest:
                continue
            s = rest

        if cur in ("precondition", "repro"):
            step = s.lstrip("0123456789.、-• ").strip()
            if step and not step.startswith("【"):
                result[cur].append(step)
        elif cur == "verdict_block":
            if s.upper().startswith("PASS"):
                result["pass_cond"] = s.split("：", 1)[-1].split(":", 1)[-1].strip()
            elif s.upper().startswith("FAIL"):
                result["fail_cond"] = s.split("：", 1)[-1].split(":", 1)[-1].strip()
            else:
                result["verdict"] = (result["verdict"] + " " + s).strip()
        elif cur == "log_keywords":
            for piece in re.split(r"[,;，；、]", s):
                piece = piece.strip()
                if piece and piece not in ("无",):
                    result["log_keywords"].append(piece)
        elif cur in ("code", "why", "expect_actual"):
            result[cur] = (result[cur] + " " + s).strip() if result[cur] else s

    result["log_keywords"] = list(dict.fromkeys(result["log_keywords"]))
    # 兜底：没拿到拆开的 PASS/FAIL 时，用 verdict 整段
    if not result["pass_cond"] and result["verdict"]:
        result["pass_cond"] = result["verdict"]
    if not result["verdict"]:
        bits = []
        if result["pass_cond"]:
            bits.append("PASS：" + result["pass_cond"])
        if result["fail_cond"]:
            bits.append("FAIL：" + result["fail_cond"])
        result["verdict"] = "；".join(bits)
    return result
