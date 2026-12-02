#!/usr/bin/env python3
"""Jira Bug 代码级根因初诊 —— 备料脚本（半自动最小闭环）。

三件事：
  diagnose.py scan                    # 扫 In Progress 票，打印清单 + 每票上下文摘要
  diagnose.py fetch ISSUE-4793      # 拉单票完整上下文 → 落盘 reports/ticket_<KEY>.md
  diagnose.py push  ISSUE-4793      # 把 reports/report_<KEY>.md 推送到飞书群

读码分析（出报告）由 Claude Code 智能体手动完成：读 reports/ticket_<KEY>.md +
本地源码工程 + git 历史，产出 reports/report_<KEY>.md，再 push。

零第三方依赖。JQL 默认扫 ISSUE 项目 In Progress 票，可用 --jql 覆盖。
"""
import argparse
import configparser
import json
import os
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jira as jira_mod            # noqa: E402
import jira_ext as je              # noqa: E402
import server as server_mod        # noqa: E402
import feishu_card as fc           # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
REPORTS_DIR = os.path.join(BASE, "reports")

# 默认 JQL：ISSUE 项目 In Progress 状态的 bug
DEFAULT_JQL = 'project = ISSUE AND status = "In Progress" ORDER BY updated DESC'

# 飞书文本消息单条安全上限（飞书实际约 150KB，这里保守）
FEISHU_MAX_CHARS = 8000


def _load_feishu_webhook():
    cfg = configparser.ConfigParser()
    cfg_path = os.path.join(BASE, ".config")
    if os.path.exists(cfg_path):
        try:
            cfg.read(cfg_path, encoding="utf-8")
        except Exception:
            pass
    if cfg.has_section("feishu"):
        return cfg.get("feishu", "webhook", fallback="").strip()
    return ""


def _fmt_ticket_md(issue, comments, attachments) -> str:
    """把票 + 评论 + 附件拼成一份供智能体读的素材 Markdown。"""
    lines = []
    lines.append(f"# 工单 {issue.get('key')}")
    lines.append("")
    lines.append(f"- **标题**：{issue.get('summary') or ''}")
    lines.append(f"- **状态**：{issue.get('status') or ''}")
    if issue.get("components"):
        lines.append(f"- **组件**：{', '.join(issue['components'])}")
    if issue.get("module"):
        lines.append(f"- **所属模块**：{issue['module']}")
    if issue.get("labels"):
        lines.append(f"- **标签**：{', '.join(issue['labels'])}")
    lines.append("")
    lines.append("## 描述")
    lines.append("")
    lines.append(issue.get("description") or "（无描述）")
    lines.append("")
    lines.append(f"## 评论（{len(comments)} 条）")
    lines.append("")
    if not comments:
        lines.append("（无评论）")
    for c in comments:
        lines.append(f"### {c['author']}（{c['created']}）")
        lines.append("")
        lines.append(c["body"])
        lines.append("")
    lines.append(f"## 附件（{len(attachments)} 个）")
    lines.append("")
    if not attachments:
        lines.append("（无附件）")
    for a in attachments:
        lines.append(
            f"- {a['filename']}（{a['mimeType']}，{je.human_size(a['size'])}）"
        )
    lines.append("")
    return "\n".join(lines)


def cmd_scan(jql):
    print(f"== 扫描：{jql} ==\n")
    issues = jira_mod.search(jql, max_results=50)
    if not issues:
        print("（无 In Progress 票）")
        return
    for it in issues:
        key = it.get("key")
        summary = (it.get("summary") or "")[:60]
        print(f"● {key}  [{it.get('status')}]  {summary}")


def cmd_fetch(key, download_txt=False):
    os.makedirs(REPORTS_DIR, exist_ok=True)
    issue = jira_mod.get_issue(key)
    if not issue.get("key"):
        print(f"拉取失败：{key}", file=sys.stderr)
        return 1
    comments = je.get_comments(key)
    attachments = je.get_attachments(key)

    md = _fmt_ticket_md(issue, comments, attachments)
    out_path = os.path.join(REPORTS_DIR, f"ticket_{key}.md")
    with open(out_path, "w", encoding="utf-8") as fp:
        fp.write(md)
    print(f"已落盘素材：{out_path}")
    print(f"  描述 {len(issue.get('description') or '')} 字 · 评论 {len(comments)} 条 · 附件 {len(attachments)} 个")
    for a in attachments:
        print(f"    - {a['filename']}（{je.human_size(a['size'])}）")

    # 可选：下载 txt 类附件（日志切片）到本地，方便智能体直接读
    if download_txt:
        for a in attachments:
            name = a["filename"]
            if name.lower().endswith((".txt", ".log", ".zip", ".gz")):
                dest = os.path.join(REPORTS_DIR, f"att_{key}_{name}")
                try:
                    n = je.download_attachment(a["content_url"], dest)
                    print(f"    已下载：{dest}（{je.human_size(n)}）")
                except Exception as e:
                    print(f"    下载失败 {name}：{e}", file=sys.stderr)
    return 0


def cmd_push(key):
    report_path = os.path.join(REPORTS_DIR, f"report_{key}.md")
    if not os.path.exists(report_path):
        print(f"找不到报告：{report_path}（请先产出报告）", file=sys.stderr)
        return 1
    with open(report_path, encoding="utf-8") as fp:
        text = fp.read()

    webhook = _load_feishu_webhook()
    if not webhook:
        print("未配置 [feishu].webhook", file=sys.stderr)
        return 2

    # 分段推送（超长拆成多段）
    chunks = _split_text(text, FEISHU_MAX_CHARS)
    ok = True
    for i, chunk in enumerate(chunks, 1):
        if len(chunks) > 1:
            chunk = f"【{key} 初诊报告 {i}/{len(chunks)}】\n\n{chunk}"
        try:
            _push_text(webhook, chunk)
            print(f"已推送第 {i}/{len(chunks)} 段")
        except Exception as e:
            print(f"推送第 {i} 段失败：{e}", file=sys.stderr)
            ok = False
    return 0 if ok else 1


def _split_text(text, limit):
    """按行切分，尽量在 limit 内；超长单行硬切。"""
    chunks = []
    cur = ""
    for line in text.split("\n"):
        if len(cur) + len(line) + 1 > limit and cur:
            chunks.append(cur)
            cur = line
        else:
            cur = (cur + "\n" + line) if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def _build_analyze_input(key):
    """从 Jira 拉票的描述 + 评论拼成 analyze() 的输入文本。"""
    issue = jira_mod.get_issue(key)
    comments = je.get_comments(key)
    parts = []
    parts.append(f"【工单】{issue.get('key')} {issue.get('summary') or ''}")
    if issue.get("module"):
        parts.append(f"【所属模块】{issue['module']}")
    parts.append("【问题描述】\n" + (issue.get("description") or ""))
    for c in comments:
        parts.append(f"【评论 {c['author']}】\n{c['body']}")
    return "\n\n".join(parts)


def cmd_run(key, chat_id, dry_run=False):
    """完整闭环：拉票 → 发卡 → 实时分析（逐步 patch）→ 结果卡。"""
    try:
        issue = jira_mod.get_issue(key)
        summary = issue.get("summary") or ""
    except Exception as e:
        print(f"拉取票失败：{e}", file=sys.stderr)
        return 1

    input_text = _build_analyze_input(key)
    print(f"输入文本 {len(input_text)} 字，开始分析 {key}…")

    steps_done = {}
    message_id = None

    def on_step(step_no, detail):
        steps_done[step_no] = detail
        hit = f"命中{detail['hits']}" if detail.get("hits") is not None else ""
        model = f" 模型{detail['model']}" if detail.get("model") else ""
        print(f"  [step {step_no}] {detail['step']} · {detail['tool']}{model} {hit} · {detail['elapsed_ms']}ms")
        if not dry_run and message_id:
            try:
                fc.patch_card(message_id, fc.build_progress_card(key, summary, steps_done))
            except Exception as e:
                print(f"  [patch 失败] {e}", file=sys.stderr)

    # 发初始卡
    if not dry_run:
        try:
            card = fc.build_progress_card(key, summary, {})
            message_id = fc.send_card(chat_id, card, uuid=f"diag-{key}-{int(os.times().elapsed*1000)}")
            print(f"已发初始卡 message_id={message_id}")
        except Exception as e:
            print(f"发卡失败：{e}", file=sys.stderr)
            return 1

    # 分析
    try:
        result = server_mod.analyze(input_text, progress_callback=on_step)
    except Exception as e:
        print(f"分析异常：{e}", file=sys.stderr)
        if not dry_run and message_id:
            try:
                fc.patch_card(message_id, fc.build_error_card(key, str(e)))
            except Exception:
                pass
        return 1

    if isinstance(result, dict) and result.get("error"):
        print(f"分析返回错误：{result['error']}", file=sys.stderr)
        return 1

    # 结果卡
    if not dry_run and message_id:
        try:
            fc.patch_card(message_id, fc.build_result_card(key, summary, result))
            print("✅ 结果卡已更新")
        except Exception as e:
            print(f"更新结果卡失败：{e}", file=sys.stderr)
            return 1
    else:
        # dry-run：打印结果卡 JSON 供检查
        print("=== 结果卡 JSON（dry-run）===")
        print(json.dumps(fc.build_result_card(key, summary, result), ensure_ascii=False, indent=2))

    # 顺带落盘结果 JSON，便于后续复查
    out = os.path.join(REPORTS_DIR, f"analyze_{key}.json")
    with open(out, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2)
    print(f"结果已落盘：{out}")
    return 0


def _push_text(webhook, text):
    payload = json.dumps(
        {"msg_type": "text", "content": {"text": text}}, ensure_ascii=False
    ).encode("utf-8")
    req = urllib.request.Request(
        webhook, data=payload, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    if data.get("code") != 0 and data.get("StatusCode") not in (0, None):
        raise RuntimeError(f"飞书返回：{data}")


def _render_text_report(key, summary, result):
    """渲染成纯文本报告（webhook text 消息用）。

    ★ 2026-11-27：改为委托统一渲染层 render.to_text()。
      改版前这里、feishu_card.py、feishu_bot.py、index.html 各写了一遍渲染，
      同一个字段改一次要同步四处（实测 ownership / attribution 就只有网页有）。
    """
    import render
    return render.to_text(key, summary, result, max_chars=FEISHU_MAX_CHARS)


def cmd_run_webhook(key):
    """webhook 版闭环：拉票 → 逐步发进度 → 发完整报告（分步消息，非卡片实时刷新）。"""
    webhook = _load_feishu_webhook()
    if not webhook:
        print("未配置 [feishu].webhook", file=sys.stderr)
        return 2
    try:
        issue = jira_mod.get_issue(key)
        summary = issue.get("summary") or ""
    except Exception as e:
        print(f"拉取票失败：{e}", file=sys.stderr)
        return 1

    input_text = _build_analyze_input(key)
    print(f"输入文本 {len(input_text)} 字，开始分析 {key}…")

    # 先发一条"开始分析"消息
    _push_text(webhook, f"🩺 开始初诊 {key}\n{summary}\n\n分析进行中，将分步推送工具/模型调用…")

    def on_step(step_no, detail):
        model = f" · 模型 {detail['model']}" if detail.get("model") else ""
        hits = f" · 命中 {detail['hits']}" if detail.get("hits") is not None else ""
        line = f"✅ 第{step_no}步 {detail['step']}：{detail['tool']}{model}{hits} · {detail['elapsed_ms']}ms"
        print("  " + line)
        try:
            _push_text(webhook, line)
        except Exception as e:
            print(f"  [推送进度失败] {e}", file=sys.stderr)

    try:
        result = server_mod.analyze(input_text, progress_callback=on_step)
    except Exception as e:
        print(f"分析异常：{e}", file=sys.stderr)
        _push_text(webhook, f"❌ 初诊 {key} 失败：{e}")
        return 1

    if isinstance(result, dict) and result.get("error"):
        _push_text(webhook, f"❌ 初诊 {key} 返回错误：{result['error']}")
        return 1

    report = _render_text_report(key, summary, result)
    chunks = _split_text(report, FEISHU_MAX_CHARS)
    for i, chunk in enumerate(chunks, 1):
        if len(chunks) > 1:
            chunk = f"【{key} 初诊报告 {i}/{len(chunks)}】\n\n{chunk}"
        _push_text(webhook, chunk)
        print(f"已推送报告第 {i}/{len(chunks)} 段")

    # 落盘
    out = os.path.join(REPORTS_DIR, f"analyze_{key}.json")
    with open(out, "w", encoding="utf-8") as fp:
        json.dump(result, fp, ensure_ascii=False, indent=2)
    print(f"✅ 完成，结果已落盘 {out}")
    return 0


def main():
    p = argparse.ArgumentParser(prog="diagnose", description="Jira Bug 根因初诊备料")
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("scan", help="扫 In Progress 票")
    sp.add_argument("--jql", default=DEFAULT_JQL, help="JQL（默认扫 ISSUE In Progress）")

    sp = sub.add_parser("fetch", help="拉单票上下文落盘")
    sp.add_argument("key", help="票号，如 ISSUE-4793")
    sp.add_argument("--download", action="store_true", help="下载 txt/log 附件到本地")

    sp = sub.add_parser("push", help="推送报告到飞书")
    sp.add_argument("key", help="票号")

    sp = sub.add_parser("run", help="完整闭环：拉票→发卡→实时分析→结果卡")
    sp.add_argument("key", help="票号，如 ISSUE-4793")
    sp.add_argument("--chat-id", dest="chat_id", help="飞书群 chat_id（oc_xxx）")
    sp.add_argument("--dry-run", action="store_true", help="不真发卡，只打印卡片 JSON")

    sp = sub.add_parser("runwh", help="webhook 版闭环：分步发进度+完整报告（无需 app 上线）")
    sp.add_argument("key", help="票号，如 ISSUE-4793")

    args = p.parse_args()
    if args.cmd == "scan":
        return cmd_scan(args.jql)
    if args.cmd == "fetch":
        return cmd_fetch(args.key, args.download)
    if args.cmd == "push":
        return cmd_push(args.key)
    if args.cmd == "run":
        if not args.dry_run and not args.chat_id:
            print("请提供 --chat-id（或用 --dry-run 只打印卡片 JSON）", file=sys.stderr)
            return 2
        return cmd_run(args.key, args.chat_id, args.dry_run)
    if args.cmd == "runwh":
        return cmd_run_webhook(args.key)
    return 1


if __name__ == "__main__":
    sys.exit(main())
