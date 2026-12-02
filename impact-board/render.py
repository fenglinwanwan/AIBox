#!/usr/bin/env python3
"""统一报告渲染层 —— 一份数据，三种输出（飞书卡片 / 纯文本 / Markdown）。

★ 为什么要有这个文件（2026-11-27）：
  改版前「网页版（index.html）/ 飞书交互卡片（feishu_card.py）/ 飞书文本（diagnose.py、
  feishu_bot.py）」各写了一遍渲染，同一个字段改一次要同步四处，极易漏改。
  现在统一在这里组装「报告块」，各渲染器只负责把块翻译成自己的格式。

报告结构（倒金字塔）：
  ① 结论  ② 下一步  ③ 回归清单  ④ 风险  ⑤ 证据  ⑥ 名词

★ 2026-11-30 加链接 + 排版优化：
  - 票号 / commit 短码在报告里任何位置出现都渲染成可点击链接（结论/行动项/依据/证据）。
  - commit 用 Gerrit /c/ web 前缀（/a/ 是 REST 前缀，浏览器打开 401）。
  - 场景加分隔线、编号、标签层级；日志用 ``` 代码块包裹防止天然方括号被误解析。
"""
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modules as modules_mod  # noqa: E402

STRENGTH_ICON = {"强": "🟢", "中": "🟡", "弱": "⚪"}
CONF_ICON = {"高": "🟢", "中": "🟡", "低": "⚪"}

_TICKET_RE = r"\bISSUE-\d+\b"

# 票/提交对象的 url 字段可能缺失（jira.search / search_commits 返回的对象只有 key/short），
# 渲染时兜底现拼；commit 用 Gerrit 的 /c/ web 前缀。
_JIRA_BASE = "https://jira.internal.example.com"
_GERRIT_HOST = "https://gerrit.internal.example.com"
_GERRIT_PROJECT = "app/CarLauncher"


def _ticket_url(it):
    u = it.get("url") or ""
    if u:
        return u
    key = it.get("key") or ""
    return f"{_JIRA_BASE}/browse/{key}" if key else ""


def _commit_url(c):
    u = c.get("url") or c.get("gerrit_url") or ""
    if u:
        return u
    # Gerrit 的 +/<sha> 必须用完整 40 位 SHA，8 位短码会 404
    sha = c.get("hash") or c.get("full") or ""
    if len(sha) >= 40:
        return f"{_GERRIT_HOST}/c/{_GERRIT_PROJECT}/+/{sha}"
    # 只有短码时无法生成可靠链接：返回空（调用方降级为纯文本显示）
    return ""


def _linkify(text, issues=None, commits=None):
    """把文本里的票号 / commit 短码替换成 markdown 链接。

    ★ 坑（2026-11-30 两连修）：
      1. 日志代码块（``` 内）的天然方括号（results=[MapNaviWidget ...]）会被误当成链接
         → 先按 ``` 切分，只处理代码块之外的部分。
      2. url 里含 short 本身（…/+/2f5bc7f7），直接 replace 会把 url 里的 short 再包一层
         → 占位符两步法：先换占位符，最后统一换回链接，绝不二次替换。
    """
    if not text:
        return text
    parts = re.split(r"(```[^`]*```)", text)
    tokens = []  # [(placeholder, markdown_link)]
    for idx, part in enumerate(parts):
        if part.startswith("```"):
            continue
        seg = part
        # commit 短码
        for c in (commits or []):
            short = c.get("short") or ""
            url = _commit_url(c)
            if not short or not url:
                continue
            ph = f"\u0000{len(tokens)}\u0000"
            tokens.append((ph, f"[{short}]({url})"))
            seg = re.sub(
                rf"(?<!\w)(?<![\[()]){re.escape(short)}(?!\w)", ph, seg)
        # 票号
        for key in set(re.findall(_TICKET_RE, seg)):
            url = ""
            for it in (issues or []):
                if it.get("key") == key:
                    url = _ticket_url(it)
                    break
            if url:
                ph = f"\u0000{len(tokens)}\u0000"
                tokens.append((ph, f"[{key}]({url})"))
                seg = re.sub(
                    rf"(?<!\w)(?<![\[()]){re.escape(key)}(?!\w)", ph, seg)
        parts[idx] = seg
    out = "".join(parts)
    for ph, link in tokens:
        out = out.replace(ph, link)
    return out


# ---------------------------------------------------------------------------
# 第一步：把 analyze() 的结果整理成「报告块」
# ---------------------------------------------------------------------------
def build_blocks(key, summary, result):
    analysis = result.get("analysis", {}) or {}
    regs = result.get("regressions", []) or []
    cited = result.get("cited") or {}
    anchors = result.get("log_anchors", []) or []
    blocks = []

    # ---- ① 结论 ----
    owner = analysis.get("owner_module") or ""
    cls = analysis.get("owner_cls") or ""
    if cls and cls != "待确认":
        owner_line = f"{owner} → `{cls}`" if owner else f"`{cls}`"
    else:
        owner_line = owner or "待确认"
    chain = (analysis.get("chain") or "").strip()
    if not chain:
        concl = (analysis.get("conclusion") or "").strip()
        chain = concl.split("】", 1)[-1].strip() if "】" in concl else concl
    conf = (analysis.get("confidence") or "").strip()
    conf_level = "高" if conf.startswith("高") else ("中" if conf.startswith("中") else
                                                   ("低" if conf.startswith("低") else ""))
    blocks.append({
        "id": "conclusion", "kind": "conclusion", "title": "结论",
        "owner": owner_line, "chain": chain,
        "confidence": conf, "confidence_level": conf_level,
    })

    # ---- ② 下一步 ----
    actions = analysis.get("actions") or []
    if not actions and analysis.get("advice"):
        actions = [{"priority": "P1", "who": "待确认", "what": analysis["advice"]}]
    if actions:
        blocks.append({"id": "next", "kind": "actions", "title": "下一步做什么", "actions": actions})

    # ---- ③ 回归清单 ----
    if regs:
        blocks.append({
            "id": "regressions", "kind": "regressions",
            "title": f"回归清单（{len(regs)} 条）", "items": regs,
        })

    # ---- ④ 风险 ----
    risks = analysis.get("risks") or []
    excluded = analysis.get("excluded") or analysis.get("rebuttal") or []
    todo = analysis.get("todo") or analysis.get("assumptions") or []
    if risks or excluded or todo:
        blocks.append({
            "id": "risk", "kind": "risk", "title": "风险与待确认",
            "risks": risks, "excluded": excluded, "todo": todo,
        })

    # ---- ⑤ 证据 ----
    ev_issues = cited.get("issues") or []
    ev_commits = cited.get("commits") or []
    if anchors or ev_issues or ev_commits:
        blocks.append({
            "id": "evidence", "kind": "evidence", "title": "证据",
            "anchors": anchors, "issues": ev_issues, "commits": ev_commits,
            "fallback": cited.get("fallback"), "searched": cited.get("searched") or {},
        })

    # ---- ⑥ 名词 ----
    glos = list(analysis.get("glossary") or [])
    blob = " ".join([
        chain, conf, " ".join(a.get("what", "") for a in actions),
        " ".join((r.get("scene") or "") + (r.get("why") or "") for r in regs),
        " ".join(risks + excluded + todo),
        " ".join(a.get("line", "") if isinstance(a, dict) else str(a) for a in anchors),
    ])
    _TOO_COMMON = {"launcher", "user", "android", "app", "ota", "widget", "card", "卡片",
                   "桌面", "日志", "log", "bug", "id"}
    glos = [g for g in glos if (g.get("term") or "").strip().lower() not in _TOO_COMMON]
    have = {g.get("term", "").lower() for g in glos}
    for g in modules_mod.match_glossary(blob):
        if g["term"].lower() not in have:
            glos.append(g)
            have.add(g["term"].lower())
    if glos:
        blocks.append({"id": "glossary", "kind": "glossary", "title": "名词解释", "items": glos[:6]})

    return blocks


def _short_file(p):
    return p.split("/java/")[-1] if "/java/" in p else p.rsplit("/", 1)[-1]


def _analysis_block(v, c):
    """把一条撞车的 AI 分析结论，格式化成「带编号、加粗、分色」的多行 markdown。

    返回 list[str]，供 to_sync_card 的 lines 拼接。
    结构（从上到下，1~5 编号）：
      ⚖️ 结论（一句话）
      ① 冲突类型
      ② 同事改了什么（peer_summary）
      ③ 我需要做什么（my_actions P0/P1/P2）
      ④ 回归场景（regressions：场景 + PASS/FAIL + grep）
      ⑤ 依据（evidence）
      🤝 对齐动作
    """
    lines = []

    # 结论一句话
    verdict = (v.get("verdict") or "").strip()
    if verdict:
        lines.append(f"⚖️ **判断**：<font color='red'>{verdict}</font>")

    # ① 冲突类型 + 风险 + 置信度 合并成一行 meta
    risk = v.get("conflict_risk") or "?"
    same = v.get("same_root_cause")
    conf = v.get("confidence") or ""
    kind_txt = ""
    if same is True:
        kind_txt = "同一根因"
    elif same is False:
        kind_txt = "各自修不同 bug"
    risk_color = {"高": "red", "中": "orange", "低": "green"}.get(risk, "grey")
    lines.append(f"① **冲突类型**：<font color='{risk_color}'>{kind_txt or '待判'}</font>"
                 f" · 风险 **{risk}**" + (f" · 置信度 {conf}" if conf else ""))

    # ② 同事改了什么
    peer_summary = v.get("peer_summary") or []
    if peer_summary:
        lines.append("② **同事改了什么**：")
        for ps in peer_summary[:3]:
            lines.append(f"　　· {ps}")
    else:
        # 兜底：没有 peer_summary 时，用共同文件/关键词提示
        if c.get("common_files"):
            lines.append("② **同事改了什么**：与我的改动重叠于 "
                         + "、".join(_short_file(f) for f in c["common_files"][:4]))

    # ③ 我需要做什么（my_actions）
    my_actions = v.get("my_actions") or []
    if my_actions:
        lines.append("③ **我需要做什么**：")
        for ma in my_actions[:4]:
            pri = ma.get("priority") or "P?"
            what = ma.get("what") or ""
            color = {"P0": "red", "P1": "orange", "P2": "blue"}.get(pri, "grey")
            lines.append(f"　　· <font color='{color}'>{pri}</font> {what}")

    # ④ 回归场景
    regressions = v.get("regressions") or []
    if regressions:
        lines.append("④ **重建后重点回归**：")
        for i, rg in enumerate(regressions[:3], 1):
            scene = rg.get("scene") or ""
            check = rg.get("check") or ""
            log = rg.get("log") or ""
            seg = f"　　{i}. {scene}"
            if check:
                seg += f"（{check}）"
            lines.append(seg)
            if log:
                lines.append(f"　　　 grep：`{log}`")
    elif v.get("regression_impact"):
        # 旧协议兜底
        lines.append("④ **重建后重点回归**：")
        for i, ri in enumerate((v.get("regression_impact") or [])[:3], 1):
            lines.append(f"　　{i}. {ri}")

    # ⑤ 依据
    evidence = v.get("evidence") or []
    if evidence:
        lines.append("⑤ **判断依据**：")
        for ev in evidence[:3]:
            lines.append(f"　　· {ev}")

    # 对齐动作
    align = (v.get("align_action") or "").strip()
    if align:
        lines.append(f"🤝 **对齐动作**：<font color='orange'>{align}</font>")

    return lines


def _merged_badge(merged):
    """合入状态徽章：已合入 / 待合入。merged 为 None 表示状态未知。"""
    if merged is True:
        return "✅ 已合入"
    if merged is False:
        return "📝 待合入"
    return "❓ 状态未知"


def _anchor_text(a):
    return a.get("line", "") if isinstance(a, dict) else str(a)


def _anchor_why(a):
    return a.get("why", "") if isinstance(a, dict) else ""


def _cited_refs(blocks):
    """取证据块的 issues/commits（供整报告链化用）。"""
    ev = next((b for b in blocks if b["kind"] == "evidence"), None)
    return (ev or {}).get("issues") or [], (ev or {}).get("commits") or []


# ---------------------------------------------------------------------------
# 渲染器 A：纯文本
# ---------------------------------------------------------------------------
def to_text(key, summary, result, max_chars=0, markdown=False):
    blocks = build_blocks(key, summary, result)
    B = "**" if markdown else ""
    out = [f"🩺 回归排查报告 · {key}"]
    if summary:
        out.append(f"{B}{summary}{B}")

    for b in blocks:
        out.append("")
        out.append("─" * 30)
        if b["kind"] == "conclusion":
            icon = CONF_ICON.get(b["confidence_level"], "")
            out.append(f"① {b['title']}  {icon}{b['confidence_level']}")
            out.append("")
            out.append(f"责任方：{b['owner']}")
            if b["chain"]:
                out.append("")
                out.append("怎么坏的：")
                for i, seg in enumerate([x.strip() for x in b["chain"].split("→") if x.strip()], 1):
                    out.append(f"  {i}) {seg}")
            if b["confidence"]:
                out.append("")
                out.append(f"置信度：{b['confidence']}")

        elif b["kind"] == "actions":
            out.append(f"② {b['title']}")
            out.append("")
            for a in b["actions"]:
                out.append(f"  {a.get('priority','')} [{a.get('who','')}] {a.get('what','')}")

        elif b["kind"] == "regressions":
            out.append(f"③ {b['title']}")
            for i, r in enumerate(b["items"], 1):
                out.append("")
                out.append("  " + "─" * 26)
                icon = STRENGTH_ICON.get(r.get("strength"), "⚪")
                out.append(f"  {icon} 场景{i}：{r.get('scene','')}")
                meta = f"证据{r.get('strength','弱')} · 来源{r.get('source','推断')}"
                if r.get("owner"):
                    meta += f" · 归属{r['owner']}"
                out.append(f"     〔{meta}〕")
                if r.get("trigger"):
                    out.append(f"     触发：{r['trigger']}")
                d = r.get("detail") or {}
                if d.get("precondition"):
                    out.append(f"     前置条件：")
                    for pc in d["precondition"][:4]:
                        out.append(f"       - {pc}")
                if d.get("repro"):
                    out.append(f"     复现步骤：")
                    for n, st in enumerate(d["repro"][:5], 1):
                        out.append(f"       {n}. {st}")
                if d.get("pass_cond"):
                    out.append(f"     ✅ PASS：{d['pass_cond']}")
                if d.get("fail_cond"):
                    out.append(f"     ❌ FAIL：{d['fail_cond']}")
                if d.get("log_keywords"):
                    out.append(f"     看日志：grep " + " / ".join(d["log_keywords"][:6]))
                if d.get("code"):
                    out.append(f"     查代码：{d['code'][:160]}")
                if r.get("why"):
                    out.append(f"     依据：{r['why']}")

        elif b["kind"] == "risk":
            out.append(f"④ {b['title']}")
            if b["risks"]:
                out.append("")
                out.append("  连带隐患：")
                for x in b["risks"]:
                    out.append(f"    · {x}")
            if b["excluded"]:
                out.append("")
                out.append("  已排除：")
                for x in b["excluded"]:
                    out.append(f"    · {x}")
            if b["todo"]:
                out.append("")
                out.append("  待确认：")
                for x in b["todo"]:
                    out.append(f"    · {x}")

        elif b["kind"] == "evidence":
            out.append(f"⑤ {b['title']}")
            if b["anchors"]:
                out.append("")
                out.append("  关键日志：")
                for a in b["anchors"][:6]:
                    out.append(f"    ```{_anchor_text(a)[:160]}```")
                    if _anchor_why(a):
                        out.append(f"      ↳ {_anchor_why(a)}")
            if b["issues"]:
                out.append("")
                tag = "（结论未直接点名票号，以下为相关性最高的）" if b.get("fallback") else ""
                out.append(f"  引用的历史票{tag}：")
                for it in b["issues"][:6]:
                    # 裸 key，末尾 _linkify 统一链化（避免 url 里的 short 被二次包）
                    out.append(f"    {it.get('key','')} {(it.get('summary') or '')[:50]}")
                    if it.get("verify_note"):
                        out.append(f"      验证说明：{it['verify_note'][:80]}")
            if b["commits"]:
                out.append("")
                out.append("  引用的提交：")
                for c in b["commits"][:6]:
                    out.append(f"    {c.get('short','')} {(c.get('subject') or '')[:50]}")
                    if c.get("root_cause"):
                        out.append(f"      根因：{c['root_cause'][:80]}")
            sr = b.get("searched") or {}
            if sr:
                out.append("")
                if not b["issues"] and not b["commits"]:
                    out.append(f"  （共检索 {sr.get('issues',0)} 张票 / {sr.get('commits',0)} 条提交，"
                               f"但没有一条与本次根因直接相关——结论主要依据上面的日志）")
                else:
                    out.append(f"  （共检索 {sr.get('issues',0)} 张票 / {sr.get('commits',0)} 条提交，"
                               f"上面只列与本次根因相关的）")

        elif b["kind"] == "glossary":
            out.append(f"⑥ {b['title']}")
            out.append("")
            for g in b["items"]:
                out.append(f"  {g['term']} = {g['desc']}")

    text = "\n".join(out)
    if markdown:
        # 整报告链化：结论/行动项/依据里提到的票号、commit 短码都能点。
        # _linkify 用占位符两步法 + 跳过 ``` 代码块，不会二次包 [[x](url)]。
        issues, commits = _cited_refs(blocks)
        text = _linkify(text, issues, commits)
    if max_chars and len(text) > max_chars:
        cut = text.rfind("\n" + "─" * 30, 0, max_chars - 120)
        if cut < max_chars // 2:
            cut = max_chars - 120
        text = text[:cut] + "\n\n…（内容较长已截断，完整报告见 Web 看板 / reports 目录）"
    return text


def to_markdown(key, summary, result):
    return to_text(key, summary, result, markdown=True)


# ---------------------------------------------------------------------------
# 渲染器 B：飞书交互式卡片
# ---------------------------------------------------------------------------
def _md(t):
    return {"tag": "markdown", "content": str(t)}


def to_feishu_card(key, summary, result):
    blocks = build_blocks(key, summary, result)
    conf = next((b for b in blocks if b["kind"] == "conclusion"), {})
    tmpl = {"高": "green", "中": "orange", "低": "grey"}.get(conf.get("confidence_level"), "blue")
    issues, commits = _cited_refs(blocks)

    elements = []
    if summary:
        elements.append(_md(f"**{summary}**"))

    for b in blocks:
        elements.append({"tag": "hr"})
        if b["kind"] == "conclusion":
            icon = CONF_ICON.get(b["confidence_level"], "")
            lines = [f"**① 结论**　{icon} 置信度{b['confidence_level'] or '未标注'}", "",
                     f"**责任方**：{b['owner']}"]
            if b["chain"]:
                lines.append("")
                lines.append("**怎么坏的**：")
                for i, seg in enumerate([x.strip() for x in b["chain"].split("→") if x.strip()], 1):
                    lines.append(f"{i}. {seg}")
            if b["confidence"]:
                lines.append("")
                lines.append(f"<font color='grey'>依据：{_linkify(b['confidence'], issues, commits)}</font>")
            elements.append(_md("\n".join(lines)))

        elif b["kind"] == "actions":
            lines = [f"**② {b['title']}**", ""]
            for a in b["actions"]:
                lines.append(f"**{a.get('priority','')}** 〔{a.get('who','')}〕{_linkify(a.get('what',''), issues, commits)}")
            elements.append(_md("\n".join(lines)))

        elif b["kind"] == "regressions":
            elements.append(_md(f"**③ {b['title']}**"))
            for i, r in enumerate(b["items"], 1):
                icon = STRENGTH_ICON.get(r.get("strength"), "⚪")
                lines = [f"**场景{i}｜{r.get('scene','')}**",
                         f"{icon} 证据{r.get('strength','弱')} · 来源{r.get('source','推断')}"
                         + (f" · 归属{r['owner']}" if r.get("owner") else "")]
                if r.get("trigger"):
                    lines.append(f"**触发**：{r['trigger']}")
                d = r.get("detail") or {}
                if d.get("precondition"):
                    lines.append("**前置条件**：")
                    for pc in d["precondition"][:4]:
                        lines.append(f"- {pc}")
                if d.get("repro"):
                    lines.append("**步骤**：")
                    for n, st in enumerate(d["repro"][:5], 1):
                        lines.append(f"{n}. {st}")
                if d.get("pass_cond"):
                    lines.append(f"✅ **PASS**：{d['pass_cond']}")
                if d.get("fail_cond"):
                    lines.append(f"❌ **FAIL**：{d['fail_cond']}")
                if d.get("log_keywords"):
                    lines.append("**看日志**：`" + " / ".join(d["log_keywords"][:6]) + "`")
                if d.get("code"):
                    lines.append(f"**查代码**：{d['code'][:150]}")
                if r.get("why"):
                    lines.append(f"<font color='grey'>依据：{_linkify(r['why'], issues, commits)}</font>")
                elements.append(_md("\n".join(lines)))

        elif b["kind"] == "risk":
            lines = [f"**④ {b['title']}**"]
            if b["risks"]:
                lines.append("")
                lines.append("**连带隐患**")
                lines += [f"- {_linkify(x, issues, commits)}" for x in b["risks"]]
            if b["excluded"]:
                lines.append("")
                lines.append("**已排除**")
                lines += [f"- {_linkify(x, issues, commits)}" for x in b["excluded"]]
            if b["todo"]:
                lines.append("")
                lines.append("**待确认**")
                lines += [f"- {_linkify(x, issues, commits)}" for x in b["todo"]]
            elements.append(_md("\n".join(lines)))

        elif b["kind"] == "evidence":
            lines = [f"**⑤ {b['title']}**"]
            if b["anchors"]:
                lines.append("")
                lines.append("**关键日志**")
                for a in b["anchors"][:5]:
                    lines.append(f"```{_anchor_text(a)[:150]}```")
                    if _anchor_why(a):
                        lines.append(f"<font color='grey'>↳ {_anchor_why(a)}</font>")
            if b["issues"]:
                lines.append("")
                lines.append("**引用的历史票**" + ("（无直接引用，列最相关的）" if b.get("fallback") else ""))
                for it in b["issues"][:6]:
                    lines.append(f"- {it.get('key','')} {(it.get('summary') or '')[:40]}")
            if b["commits"]:
                lines.append("")
                lines.append("**引用的提交**")
                for c in b["commits"][:6]:
                    seg = f"- {c.get('short','')} {(c.get('subject') or '')[:40]}"
                    if c.get("root_cause"):
                        seg += f"<font color='grey'>\n根因：{c['root_cause'][:80]}</font>"
                    lines.append(seg)
            sr = b.get("searched") or {}
            if sr:
                lines.append("")
                lines.append(f"<font color='grey'>共检索 {sr.get('issues',0)} 票 / "
                             f"{sr.get('commits',0)} 提交，只列引用到的</font>")
            # 证据块整体链化（裸 key/short → 链接）
            blk = "\n".join(lines)
            blk = _linkify(blk, b.get("issues") or [], b.get("commits") or [])
            elements.append(_md(blk))

        elif b["kind"] == "glossary":
            lines = [f"**⑥ {b['title']}**", ""]
            for g in b["items"]:
                lines.append(f"`{g['term']}` {g['desc']}")
            elements.append(_md("\n".join(lines)))

    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"🩺 {key} 回归排查报告"},
            "template": tmpl,
        },
        "elements": elements,
    }


# ---------------------------------------------------------------------------
# 渲染器 C：撞车巡检卡片（sync_report 定时推送用）
# ---------------------------------------------------------------------------
import time as _time


def to_sync_card(finding, verdicts, repo, offset=0, total=None):
    """撞车巡检卡片。与单票报告同一套原则：倒金字塔、证据只列相关的、链接可点。

    offset/total：当一批撞车被拆成多张卡片推送时（如按提交时间批次），
    用 offset 做全局起始编号、total 标总数，让每张卡片显示「第 M~N 处 / 共 total 处」。
    """
    import os as _os
    w = finding["window"]
    cols = finding["collisions"]
    total = total if total is not None else len(cols)
    high = [c for c in cols if (verdicts.get(c.get("key") or c["peer"]["hash"], {}) or {}).get("conflict_risk") == "高"]
    tmpl = "red" if high else ("orange" if cols else "green")

    elements = []
    g = finding.get("gerrit") or {}
    gtxt = ""
    if g.get("enabled"):
        gtxt = f" · 我的待合入评审 {g.get('mine', 0)} 个 / 同事 {g.get('peer', 0)} 个"
    if total and total > len(cols):
        seg = f"第 {offset + 1} ~ {offset + len(cols)} 处"
        detect = f"**检测到可能撞车**：共 {total} 处（本卡 {seg}）"
    else:
        detect = f"**检测到可能撞车**：{len(cols)} 处"
    elements.append(_md(
        f"**巡检范围**：我的提交 {w['mine_count']} 条 · 同事新提交 {w['peer_count']} 条{gtxt}  \n"
        + detect + (f"（高风险 {len(high)} 处）" if high else "")
    ))
    if w.get("head_note"):
        elements.append(_md(f"<font color='grey'>备注：{w['head_note']}</font>"))
    elements.append({"tag": "hr"})

    for i, c in enumerate(cols, offset + 1):
        v = verdicts.get(c.get("key") or c["peer"]["hash"], {}) or {}
        peer, mine = c["peer"], c["mine"]
        risk = v.get("conflict_risk", "?")
        icon = {"高": "🔴", "中": "🟠", "低": "🟢"}.get(risk, "⚪")
        src = "📝 待合入评审" if c.get("source") == "gerrit" else "🧾 已提交记录"
        title = f"**{i}. {icon} {risk}风险 · {c.get('kind','')} · {src}**"
        pg = c.get("peer_gerrit") or {}
        where = f"#{pg['number']}" if pg else f"`{peer['hash'][:8]}`"
        if pg and pg.get("url"):
            where = f"[#{pg['number']}]({pg['url']})"
        elif not pg:
            # 本地提交：已合入的用变更号链接（+/<SHA> 会 404），待合入的用 SHA
            peer_cn = c.get("peer_change_no")
            if peer_cn:
                where = f"[{peer['hash'][:8]}]({_GERRIT_HOST}/c/{_GERRIT_PROJECT}/+/{peer_cn})"
            else:
                peer_cu = _commit_url({"hash": peer.get("hash", "")})
                if peer_cu:
                    where = f"[{peer['hash'][:8]}]({peer_cu})"
        # 合入状态：优先用显式的 peer_merged 字段；Gerrit 评审看 status；本地提交查 origin
        peer_merged = c.get("peer_merged")
        if peer_merged is None:
            st = (pg.get("status") or "").upper()
            peer_merged = (st == "MERGED") if st else None
        peer_badge = _merged_badge(peer_merged)
        peer_time = _time.strftime('%m-%d %H:%M', _time.localtime(peer['ct']))
        peer_branches = ', '.join(c.get('peer_branches') or []) or '—'
        # 同事侧：分行展示（作者 / 提交链接 / 状态 / 时间·分支）
        lines = [
            title,
            f"👤 **同事 · {peer['author']}**",
            f"　　{peer['subject'][:60]}",
            f"　　**提交**：{where}",
            f"　　**状态**：{peer_badge}",
            f"　　**时间**：{peer_time} · 分支 {peer_branches}",
        ]
        mg = c.get("mine_gerrit") or {}
        mine_where = f"[#{mg['number']}]({mg['url']})" if mg.get("url") else f"`{mine['hash'][:8]}`"
        if not mg and mine.get("hash"):
            # 我侧本地提交：已合入用变更号，待合入用 SHA
            mine_cn = c.get("mine_change_no")
            if mine_cn:
                mine_where = f"[{mine['hash'][:8]}]({_GERRIT_HOST}/c/{_GERRIT_PROJECT}/+/{mine_cn})"
            else:
                mine_cu = _commit_url({"hash": mine.get("hash", "")})
                if mine_cu:
                    mine_where = f"[{mine['hash'][:8]}]({mine_cu})"
        # 我的合入状态：显式 mine_merged 优先，其次 mine_gerrit.status
        mine_merged = c.get("mine_merged")
        if mine_merged is None:
            mst = (mg.get("status") or "").upper()
            mine_merged = (mst == "MERGED") if mst else None
        mine_badge = _merged_badge(mine_merged)
        mine_time = _time.strftime('%m-%d %H:%M', _time.localtime(mine.get('ct', 0))) if mine.get('ct') else '—'
        mine_branches = ', '.join(c.get('mine_branches') or []) or '—'
        # 我侧：分行展示，与同事侧对称（作者/主题/提交/状态/时间·分支）
        lines.append(f"🙋 **我 · {mine.get('view', '')}**")
        lines.append(f"　　{mine['subject'][:60]}")
        lines.append(f"　　**提交**：{mine_where}")
        lines.append(f"　　**状态**：{mine_badge}")
        lines.append(f"　　**时间**：{mine_time} · 分支 {mine_branches}")
        # —— 重叠/共同文件/关键词：作为「证据锚点」紧凑展示（一行，加粗标签）——
        if c.get("overlap_files"):
            lines.append("🎯 **改到了同一段代码**：" + "、".join(_short_file(f) for f in c["overlap_files"][:3]))
        if c["common_files"]:
            lines.append("📄 **共同文件**：" + "、".join(_short_file(f) for f in c["common_files"][:4]))
        if c["common_sig"]:
            lines.append("🧩 **同一处关键词**：" + "、".join(c["common_sig"][:6]))

        # —— AI 分析结论：带编号、加粗、分色（核心可读性改进）——
        rv = c.get("review") or {}
        if not (v.get("verdict") or v.get("peer_summary") or v.get("my_actions") or v.get("regressions")):
            # 没有 AI 深判结论时，退回到内核复核的简要结论
            if rv.get("why"):
                lines.append(f"⚖️ **判断**：<font color='orange'>{rv.get('kind','')} — {rv['why']}</font>")
        else:
            lines.extend(_analysis_block(v, c))
        elements.append(_md("\n".join(lines)))
        elements.append({"tag": "hr"})

    if not cols:
        elements.append(_md("本轮没有发现同事改动与我的修复撞在同一处，无需对齐。"))

    elements.append(_md(
        f"<font color='grey'>仓库 {_os.path.basename(repo)}（本地提交 + Gerrit 待合入评审）· 工作日 09:30 / 14:00 / 18:00 自动巡检"
        f" · 同一对改动只告警一次</font>"
    ))
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"🔀 改动撞车巡检 · {len(cols)} 处需要对齐"},
            "template": tmpl,
        },
        "elements": elements,
    }
