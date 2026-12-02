#!/usr/bin/env python3
"""轻量撞车告警（每小时一次，10:00~20:00）。

与定时完整巡检（sync_report.py，09:30/14:00/18:00）互补：
- 只做 git 规则判定（SYNC_NO_REVIEW=1），零 token，单次 ~8 秒。
- 发现 L3（改到同一段代码）真撞车时，**调 AI 做详细分析**并推飞书卡片。
- **按提交时间去重**：同一批提交（peer.ct 落在同一时间窗口）造成的撞车，
  只做一次详细分析、只推一次。避免同事连推几个 patchset 时刷屏。

关键设计：
- dry_run=True 跑，不污染 .sync-state.json 的 last_run_ts / ledger（不影响定时巡检增量）。
- 去重键用「提交时间戳」而非撞车内容，实现「同一次提交只分析一次」。
"""
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

BASE = os.path.dirname(os.path.abspath(__file__))

# 只认最强的撞车信号（改到同一段代码），L1/L2 留给定时完整巡检
MIN_LEVEL = 3

# 「同一次提交」的时间窗口（秒）：peer.ct 相差在此窗口内的视为同一批提交，合并处理
SAME_BATCH_WINDOW = 3600  # 1 小时


def _alert_batch_key(c):
    """按提交时间分组：用 peer 提交时间戳（落到小时）作为批次键。

    「同一次提交」的判定：同一批新出现的、提交时间在同一小时内的撞车，
    合并成一次详细分析 + 一次推送。
    """
    ct = c["peer"].get("ct", 0)
    # 落到小时的桶：同小时内算同一批
    return int(ct // SAME_BATCH_WINDOW)


def main():
    dry = "--dry-run" in sys.argv
    import sync_watch as sw
    import sync_report as sr
    import render

    os.environ["SYNC_NO_REVIEW"] = "1"
    finding = sw.run(dry_run=True)

    if finding.get("error"):
        print(f"[轻量告警] 巡检失败：{finding['error']}", file=sys.stderr)
        return 2

    collisions = finding.get("collisions") or []
    real = [c for c in collisions if c.get("level", 0) >= MIN_LEVEL]
    if not real:
        print(f"[轻量告警] 无 L{MIN_LEVEL} 真撞车（候选 {len(collisions)} 处），静默")
        return 0

    # 按「提交时间批次」去重：同一批次的撞车合并成一次
    state = sw.load_state()
    ledger = state.setdefault("ledger", {})
    # 已告警过的批次（去重键存在 ledger 里）
    batches = {}
    for c in real:
        bk = _alert_batch_key(c)
        batches.setdefault(bk, []).append(c)

    fresh_batches = {}
    for bk, items in batches.items():
        dedup_key = f"ALERTBATCH:{bk}"
        if ledger.get(dedup_key):
            continue
        fresh_batches[bk] = items

    if not fresh_batches:
        print(f"[轻量告警] {len(real)} 处 L{MIN_LEVEL} 撞车均属已告警过的批次，静默")
        return 0

    # 对每个新批次，做详细分析（调 AI），推一次卡片
    # 全局编号：所有新批次的总撞车数，用 offset 让每张卡片标「第 M~N 处 / 共 total 处」
    repo = sw.load_cfg()[1]
    all_fresh = [c for items in fresh_batches.values() for c in items]
    total_all = len(all_fresh)
    pushed_count = 0
    for bk, items in fresh_batches.items():
        batch_finding = dict(finding)
        batch_finding["collisions"] = items
        offset = pushed_count

        if dry:
            print(f"[轻量告警 dry-run] 批次 {bk}：{len(items)} 处 L{MIN_LEVEL} 撞车，"
                  f"会调 AI 详细分析后推卡片（第 {offset+1}~{offset+len(items)} 处 / 共 {total_all}）")
            pushed_count += len(items)
            continue

        try:
            verdicts = sr.enrich(repo, batch_finding, max_items=len(items))
        except Exception as e:
            print(f"[轻量告警] 批次 {bk} AI 分析失败：{e}", file=sys.stderr)
            continue

        if verdicts and all((v or {}).get("conflict_risk") == "待人工" for v in verdicts.values()):
            print(f"[轻量告警] 批次 {bk} AI 分析全部失败，不推", file=sys.stderr)
            continue

        card = sr.build_card(batch_finding, verdicts, repo, offset=offset, total=total_all)
        try:
            sr.push(card)
            pushed_count += len(items)
            print(f"[轻量告警] 批次 {bk}：已推第 {offset+1}~{offset+len(items)} 处（共 {total_all} 处）L{MIN_LEVEL} 撞车详细分析")
        except Exception as e:
            print(f"[轻量告警] 批次 {bk} 推送失败：{e}", file=sys.stderr)
            continue

        ledger[f"ALERTBATCH:{bk}"] = {
            "first_seen": int(time.time()),
            "count": len(items),
        }

    if not dry:
        state["ledger"] = ledger
        sw.save_state(state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
