#!/usr/bin/env python3
"""同事改动 × 我的改动 撞车巡检：AI 对齐分析 + 推送飞书群。

流程：sync_watch.run()（纯 git）→ 无撞车：09:30 推「同事动态」纯列表，其余轮次静默
     → 有撞车则逐条调 LLM（喂双方 diff）判断「是否同一根因 / 会不会互相影响」→ 推飞书卡片。

用法：
  python3 sync_report.py               # 正式跑（分析 + 推送）
  python3 sync_report.py --dry-run     # 只打印，不调 AI、不推送
  python3 sync_report.py --no-push     # 调 AI，但不推飞书
  python3 sync_report.py --max 5       # 最多分析前 N 条（默认 6）

退出码：0 正常；1 有撞车但推送失败；2 运行出错。

★ 2026-11-27 第二轮改版（撞车报告可读性）：
  1. enrich() 把「我的 diff」也喂给 LLM（本地 git show / 我的 Gerrit 评审 patch），
     此前 AI 只能看到同事的 diff、靠我的提交标题猜，结论里满是「很可能」。
  2. ALIGN 协议从 8 字段扩为 11 字段（llm.ALIGN_SYSTEM_PROMPT + llm.parse_align）：
     peer_summary（同事改了什么）/ my_actions（P0/P1/P2 我需要做什么）/
     regressions（场景 + PASS/FAIL + 日志关键字）。
  3. 卡片改由 render.to_sync_card 渲染（倒金字塔：①冲突结论 ②同事改了什么
     ③你需要做什么 ④回归清单 ⑤证据），前 6 条展开、其余折叠一行。
  4. 无撞车时每天 09:30 推一条纯列表「同事动态」（git 新提交 + Gerrit 待合入
     评审，不调 AI），其余轮次静默——对同事在改什么有感知，又不打扰。
"""
import json
import os
import re
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "reports")


# ---------------------------------------------------------------------------
# 飞书推送（app 模式优先，webhook 兜底）
# ---------------------------------------------------------------------------
def _load_cfg():
    import configparser
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(BASE, ".config"), encoding="utf-8")
    return cfg


def _webhook_send(url, card):
    """自定义机器人 webhook 推交互式卡片（免 token）。"""
    payload = {"msg_type": "interactive", "card": card}
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=20) as r:
        out = json.loads(r.read().decode("utf-8"))
    # 自定义机器人成功返回 {"code":0,...} 或旧版 {"StatusCode":0}
    if out.get("code") not in (0, None) or out.get("StatusCode") not in (0, None):
        raise RuntimeError(f"webhook 推送失败：{out}")
    return out


def push(card):
    """推送到飞书。chat_id 优先用 app 机器人，否则用 webhook。"""
    cfg = _load_cfg()
    chat_id = cfg.get("sync", "chat_id", fallback="").strip() if cfg.has_section("sync") else ""
    if chat_id:
        try:
            import feishu_card
            return "app:" + feishu_card.send_card(chat_id, card, uuid=None)
        except Exception as e:
            print(f"[app 推送失败，回退 webhook] {e}", file=sys.stderr)
    hook = cfg.get("feishu", "webhook", fallback="").strip() if cfg.has_section("feishu") else ""
    if not hook:
        raise RuntimeError("未配置 [sync] chat_id 或 [feishu] webhook")
    _webhook_send(hook, card)
    return "webhook"


def _md(t):
    return {"tag": "markdown", "content": str(t)}


def _short_file(p):
    return p.split("/java/")[-1] if "/java/" in p else p.split("/")[-1]


def build_card(finding, verdicts, repo, offset=0, total=None):
    """撞车巡检卡片。★ 2026-11-27：委托统一渲染层 render.to_sync_card()。"""
    import render
    return render.to_sync_card(finding, verdicts, repo, offset=offset, total=total)


# ---------------------------------------------------------------------------
# 无撞车时的「同事动态」摘要（每天 09:30 推一次纯列表，不调 AI）
# ---------------------------------------------------------------------------
def build_digest_card(finding, repo):
    w = finding["window"]
    g = finding.get("gerrit") or {}
    peers = finding.get("peers") or []
    gl = g.get("peer_list") or []
    elements = [_md(
        f"**同事动态** · {time.strftime('%Y-%m-%d')} 早间巡检  \n"
        f"今日同事新提交 {len(peers)} 条 · 待合入评审 {len(gl)} 个，与我的修复暂无同处改动，无需对齐。"
    )]
    lines = []
    for p in peers[:15]:
        br = (p.get("branches") or ["?"])[0]
        lines.append(f"- {p['author']}：{p['subject'][:48]}（{br}）")
    if len(peers) > 15:
        lines.append(f"- …其余 {len(peers) - 15} 条")
    if lines:
        elements.append(_md("**git 新提交**\n" + "\n".join(lines)))
    glines = []
    for c in gl[:10]:
        url = c.get("url") or ""
        seg = f"[#{c['number']}]({url})" if url else f"#{c['number']}"
        wip = " · WIP" if c.get("wip") else ""
        glines.append(f"- {c['owner']} {seg}：{c['subject'][:44]}（{c.get('branch','')}{wip}）")
    if glines:
        elements.append(_md("**Gerrit 待合入评审**\n" + "\n".join(glines)))
    elements.append(_md(
        f"<font color='grey'>仓库 {os.path.basename(repo)} · 每天 09:30 只推一次"
        f" · 发现撞车时按撞车报告推送</font>"
    ))
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "📰 同事动态 · 无撞车"},
            "template": "green",
        },
        "elements": elements,
    }


def _maybe_digest(finding, repo, state, no_push=False):
    """无撞车时的「同事动态」摘要推送：只在 09:30 那轮、每天一次、不调 AI。"""
    hour = time.localtime().tm_hour
    today = time.strftime("%Y-%m-%d")
    if hour != 9:
        print(f"[摘要] 当前 {hour} 点非 09:30 巡检，跳过同事动态推送", file=sys.stderr)
        return 0
    if state.get("last_digest_date") == today:
        print("[摘要] 今天已推过，跳过", file=sys.stderr)
        return 0
    peers = finding.get("peers") or []
    gl = (finding.get("gerrit") or {}).get("peer_list") or []
    if not peers and not gl:
        print("[摘要] 没有同事新提交，跳过", file=sys.stderr)
        return 0
    card = build_digest_card(finding, repo)
    if no_push:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0
    try:
        how = push(card)
        print(f"[摘要推送成功] {how}")
        state["last_digest_date"] = today
        import sync_watch as sw
        sw.save_state(state)
    except Exception as e:
        print(f"[摘要推送失败] {e}", file=sys.stderr)
        return 1
    return 0


# ---------------------------------------------------------------------------
# AI 对齐分析
# ---------------------------------------------------------------------------
def _commit_brief(repo, c):
    import sync_watch as sw
    files = sw.changed_files(repo, c["hash"], sw.commit_meta(repo, c["hash"])["parents"])
    diff = sw.git(repo, "show", "--unified=1", "--format=", c["hash"], "--", *files[:3])[:3000]
    return files, diff


def _review_diff(change_number):
    """拉 Gerrit 评审的当前 patchset diff（只取前 N 行，够 AI 判断就行）。"""
    import gerrit as g
    try:
        path = f"/a/changes/{change_number}/revisions/current/patch"
        return g._get_raw(path)[:2500]
    except Exception as e:
        return f"（评审 diff 拉取失败：{e}）"


def _diff_lines(patch, max_lines=6):
    """从 unified diff 里抽增/删行（带文件短名），供卡片「同事改了什么」直接展示。"""
    out = []
    cur = ""
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:].strip()
            continue
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---")):
            body = line[1:].strip()
            if not body or body.startswith("@@"):
                continue
            out.append((line[0], _short_file(cur) if cur else "", body[:80]))
            if len(out) >= max_lines:
                break
    return out


def _call_align(prompt):
    """调 ALIGN 分析，带退避重试（网关 429 限流通常几十秒恢复）。"""
    import llm
    last = None
    for attempt in range(3):
        try:
            # ★ max_tokens=1100 太小：ALIGN 协议 9 个字段（peer_summary/evidence/
            #   my_actions/regressions 都是数组），1100 常装不下导致 JSON 截断 → 解析失败。
            #   提到 2500 给足空间。
            raw = llm.call_llm(prompt, system=llm.ALIGN_SYSTEM_PROMPT, max_tokens=2500)
            v = llm.parse_align(raw)
            if v is None:
                raise ValueError("ALIGN 输出解析失败")
            return v
        except Exception as e:
            last = e
            if attempt < 2:
                print(f"[ALIGN 重试 {attempt + 1}/2] {e}", file=sys.stderr)
                time.sleep(20 * (attempt + 1))
    raise last


def enrich(repo, finding, max_items=6):
    """逐条调 LLM 对齐分析。★ 2026-11-27：双方 diff 都喂，AI 不再靠标题猜。"""
    verdicts = {}
    for c in finding["collisions"][:max_items]:
        peer, mine = c["peer"], c["mine"]
        vkey = c.get("key") or peer["hash"]
        try:
            pg = c.get("peer_gerrit") or {}
            if pg:
                peer_diff = _review_diff(pg["number"])
            else:
                _, peer_diff = _commit_brief(repo, peer)
            mg = c.get("mine_gerrit") or {}
            if mg.get("number"):
                mine_diff = _review_diff(mg["number"])
            else:
                _, mine_diff = _commit_brief(repo, mine)
            mine_meta = c.get("mine_meta") or {}
            prompt = (
                f"【同事的改动】\n作者：{peer['author']}\n提交：{peer['subject']}\n"
                f"共同文件：{', '.join(c['common_files']) or '（无共同文件）'}\n"
                f"同一处关键词：{', '.join(c['common_sig']) or '（无）'}\n"
                f"diff（节选）：\n{peer_diff[:2500]}\n\n"
                f"【我的改动】\n提交：{mine['subject']}\n"
                + (f"Root cause：{mine_meta.get('root_cause') or '（提交信息未写）'}\n"
                   f"Solution：{mine_meta.get('solution') or '（提交信息未写）'}\n" if mine_meta else "")
                + f"diff（节选）：\n{mine_diff[:2500] or '（未能拉取我的 diff）'}\n"
            )
            v = _call_align(prompt)
            verdicts[vkey] = v
            # diff 节选行留在 collision 上，卡片直接给读者看「同事改了什么」
            c["_peer_diff_lines"] = _diff_lines(peer_diff)
        except Exception as e:
            print(f"[AI 分析失败 {peer['hash'][:8]}] {e}", file=sys.stderr)
            verdicts[vkey] = {"conflict_risk": "待人工", "verdict": f"AI 分析失败：{e}"}
    return verdicts


def main():
    dry = "--dry-run" in sys.argv
    no_push = "--no-push" in sys.argv or dry
    force = "--force" in sys.argv
    max_items = 6
    for i, a in enumerate(sys.argv):
        if a == "--max" and i + 1 < len(sys.argv):
            max_items = int(sys.argv[i + 1])

    import sync_watch as sw
    if dry:
        # dry-run 必须不碰真实状态（否则会推进增量窗口，正式跑时漏数据）
        sw.STATE_PATH = os.path.join(BASE, ".sync-state.dry.json")
    finding = sw.run(dry_run=dry, force=force)
    if finding.get("error"):
        print(f"[巡检失败] {finding['error']}", file=sys.stderr)
        return 2
    repo = sw.load_cfg()[1]
    cols = finding["collisions"]
    print(f"[巡检] 我的提交 {finding['window']['mine_count']}，同事提交 {finding['window']['peer_count']}，撞车 {len(cols)} 处")
    if dry:
        print(json.dumps(finding, ensure_ascii=False, indent=2))
        if not cols:
            # 无撞车时把摘要卡也打出来预览（dry-run 不推进状态）
            print(json.dumps(build_digest_card(finding, repo), ensure_ascii=False, indent=2))
        return 0

    if not cols:
        # 无撞车：09:30 推「同事动态」纯列表（不调 AI），其余轮次静默
        return _maybe_digest(finding, repo, sw.load_state(), no_push=no_push)

    verdicts = enrich(repo, finding, max_items)
    # AI 分析全部失败（如网关 429/故障）时不推送：既避免推「待人工」空卡，
    # 也不登记 ledger——否则这些撞车以后再也不会被 AI 分析。
    if verdicts and all((v or {}).get("conflict_risk") == "待人工" for v in verdicts.values()):
        print("[AI 分析全部失败，本轮不推送，等下一轮巡检重试]", file=sys.stderr)
        return 1
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M")
    with open(os.path.join(OUT_DIR, f"sync-{stamp}.json"), "w", encoding="utf-8") as f:
        json.dump({"finding": finding, "verdicts": verdicts}, f, ensure_ascii=False, indent=2, default=str)

    card = build_card(finding, verdicts, repo)
    if no_push:
        print(json.dumps(card, ensure_ascii=False, indent=2))
        return 0
    try:
        how = push(card)
        print(f"[推送成功] {how}")
        # 登记「已告警」：同一对 (同事, 我) 以后不再重复推送
        state = sw.load_state()
        ledger = state.setdefault("ledger", {})
        now = int(time.time())
        for c in cols:
            subj = re.sub(r"\s+", " ", c["mine"]["subject"])[:80]
            pk = "K:" + subj + " || " + ",".join(c["common_sig"][:4]) + "|" + ",".join(
                f.rsplit("/", 1)[-1] for f in c["common_files"][:2])
            entry = ledger.setdefault(pk, {"first_seen": now, "peer": c["peer"]["hash"],
                                           "mine": c["mine"]["hash"], "author": c["peer"]["author"]})
            entry["reported_ts"] = now
        state["last_pushed_ts"] = now
        sw.save_state(state)
    except Exception as e:
        print(f"[推送失败] {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
