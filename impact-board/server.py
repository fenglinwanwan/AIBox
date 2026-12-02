#!/usr/bin/env python3
"""回归影响面分析看板 —— 轻量 Web 服务。

输入「问题描述 + 日志」，连 Jira 历史 bug 库 + git commit 库查询，
返回「回归要注意哪些场景」+「问题分析」。

纯标准库实现，零第三方依赖。

用法：
  python3 server.py            # 默认 0.0.0.0:8801
  python3 server.py --port 8801
"""
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jira as jira_mod  # noqa: E402
import jira_ext as jira_ext  # noqa: E402
import llm as llm_mod  # noqa: E402
import modules as modules_mod  # noqa: E402
from llm import call_llm, EXTRACT_SYSTEM_PROMPT, ANALYZE_SYSTEM_PROMPT, DEEPDIVE_SYSTEM_PROMPT, parse_extract, parse_analyze, parse_deepdive  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
REPO = "/path/to/CarLauncher"
PORT = 8801

# 从 .config 读仓库路径
import configparser as _cp
def _load_repo():
    global REPO
    cfg_path = os.path.join(BASE, ".config")
    if not os.path.exists(cfg_path):
        return
    cfg = _cp.ConfigParser()
    try:
        cfg.read(cfg_path, encoding="utf-8")
    except Exception:
        return
    if cfg.has_section("repo"):
        p = cfg.get("repo", "path", fallback="").strip()
        if p:
            REPO = p


_load_repo()

# 跳转链接的 base URL（Jira 票页 + Gerrit commit 页）
JIRA_BASE = getattr(jira_mod, "BASE_URL", "https://jira.internal.example.com").rstrip("/")
GERRIT_BASE = "https://gerrit.internal.example.com/a/app/CarLauncher"
GERRIT_PROJECT = "app/CarLauncher"   # 用于拼可点击的 web 链接


def _load_link_bases():
    global GERRIT_BASE, GERRIT_PROJECT
    cfg_path = os.path.join(BASE, ".config")
    if not os.path.exists(cfg_path):
        return
    cfg = _cp.ConfigParser()
    try:
        cfg.read(cfg_path, encoding="utf-8")
    except Exception:
        return
    # Gerrit 地址存 [greet] section 的 url（历史遗留字段，正好是 Gerrit 仓库地址）
    for sec in ("greet", "gerrit"):
        if cfg.has_section(sec):
            u = cfg.get(sec, "url", fallback="").strip().rstrip("/")
            if u:
                GERRIT_BASE = u
                break


_load_link_bases()


def git(*args):
    """git -C REPO 封装，失败静默返回空串。"""
    try:
        return subprocess.run(
            ["git", "-C", REPO, *args],
            capture_output=True, text=True, timeout=60,
        ).stdout
    except Exception:
        return ""


def _parse_commit_message(msg):
    """解析 commit message，提取 Root cause / Solution / Test suggest / 票号。

    票号同时从 subject（如 FIX ISSUE-6011 [ISSUE-4634][ISSUE-76957]）和 body 提取。
    """
    root_cause = ""
    solution = ""
    test_suggest = ""
    for line in msg.splitlines():
        s = line.strip()
        if s.lower().startswith("root cause"):
            root_cause = s.split(":", 1)[-1].strip()
        elif s.lower().startswith("solution"):
            solution = s.split(":", 1)[-1].strip()
        elif s.lower().startswith("test suggest"):
            test_suggest = s.split(":", 1)[-1].strip()
    # 提取票号（整段 message 里搜，含 subject 的 FIX XXX [YYY] 前缀）
    tickets = re.findall(_TICKET_RE, msg)
    return {
        "root_cause": root_cause,
        "solution": solution,
        "test_suggest": test_suggest,
        "tickets": list(dict.fromkeys(tickets)),
    }


# 票号项目前缀（与 _parse_commit_message 保持一致）
_TICKET_RE = r"ISSUE-\d+"


def _gerrit_web_url(sha):
    """生成浏览器可点击的 Gerrit 提交页链接。

    ★ 坑：.config [greet] url 是 REST 地址 https://host/a/app/CarLauncher，
      直接拼 /+/{sha} 会得到 /a/.../+/sha —— 浏览器打开 401（/a/ 是 API 前缀）。
      正确 web 链接是 https://host/c/<project>/+/<sha>。
    """
    host = GERRIT_BASE
    if "/a/" in host:
        host = host.split("/a/")[0]
    return f"{host}/c/{GERRIT_PROJECT}/+/{sha}"


def _extract_refs(why, commits=None):
    """从回归场景的「依据」文本里提取票号 + commit 短码，生成跳转链接。

    返回 {tickets: [{key, url}], commits: [{sha, url}]}。
    - 票号：ISSUE-xxx / ISSUE-xxx / ISSUE-xxx / ISSUE-xxx，跳 Jira browse 页。
    - commit：优先匹配 commit 列表里真实出现的 short hash（前 8 位），
      再兜底匹配文本里的 7~40 位十六进制串，跳 Gerrit /+/<sha> 页。
    """
    why = why or ""
    tickets = []
    for key in dict.fromkeys(re.findall(_TICKET_RE, why)):
        tickets.append({"key": key, "url": f"{JIRA_BASE}/browse/{key}"})

    commit_refs = []
    # 1) 优先用真实 commit 列表里的 short hash 精确匹配（避免误把普通数字当 commit），
    #    并顺带把该 commit 自带的票号也补进 tickets（LLM 未必在 why 里写出票号）。
    for c in (commits or []):
        short = c.get("short", "")
        full = c.get("hash", "")  # 完整 40 位 SHA（%H）
        if short and short.lower() in why.lower():
            # ★ 链接必须用完整 SHA，8 位短码 Gerrit 会 404
            link_sha = full if len(full) >= 40 else short
            commit_refs.append({"sha": short, "url": _gerrit_web_url(link_sha)})
            for key in c.get("tickets", []):
                t = {"key": key, "url": f"{JIRA_BASE}/browse/{key}"}
                if t not in tickets:
                    tickets.append(t)
    # 2) 兜底：文本里独立的 7~40 位 hex 串（排除纯数字），可能是 LLM 直接引用的 hash
    for h in re.findall(r"\b[0-9a-f]{7,40}\b", why):
        if re.fullmatch(r"[0-9]+", h):
            continue  # 纯数字串不是 git hash
        if any(h == c["sha"] for c in commit_refs):
            continue
        commit_refs.append({"sha": h, "url": _gerrit_web_url(h)})

    return {"tickets": tickets, "commits": commit_refs}


def _expand_search_terms(keywords, modules):
    """把 LLM 提取的关键词/模块，扩充成适合 git --grep 精确匹配的检索词。

    LLM 常输出「主驾小卡点击」这类长短语，但 commit message 里不会原样出现，
    所以需要：拆长短语成短词 + 补模块对应的英文/中文关键词。
    """
    terms = []
    for kw in keywords:
        kw = kw.strip("、，。 ")
        if not kw or kw in ("无", "未知"):
            continue
        terms.append(kw)
        # 长短语按「顿号/空格/下划线」拆短，拆出的子词也作为检索词
        for sub in re.split(r"[、，。 ,_]+", kw):
            sub = sub.strip()
            if len(sub) >= 2 and sub not in terms:
                terms.append(sub)
    # 模块 → 英文/中文关键词（MODULE_KEYWORDS 里的词，比中文模块名更可能在 commit 里出现）
    for m in modules:
        for k in modules_mod.MODULE_KEYWORDS.get(m, []):
            if k not in terms:
                terms.append(k)
    # 去重保序
    return list(dict.fromkeys(terms))


def _commit_changed_files(hash_):
    """拉取某个 commit 改动的文件列表（相对路径，去掉公共前缀）。"""
    stat = git("show", "--stat", "--format=", "--name-only", hash_)
    files = []
    for line in stat.splitlines():
        line = line.strip()
        if not line or line.startswith(("commit", "Author", "Date", "Merge")):
            continue
        files.append(line)
    return files


def _commit_diff(hash_, max_lines=40):
    """拉取某个 commit 的关键 diff（限制行数，避免大 diff 爆内存）。"""
    diff = git("show", "--format=", "--unified=1", hash_)
    lines = diff.splitlines()
    # 只保留增删行（+/- 开头）和 @@ 行号，去掉纯上下文噪声；截断到 max_lines
    keep = [l for l in lines if l.startswith(("+", "-", "@@")) and not l.startswith(("+++", "---"))]
    return "\n".join(keep[:max_lines])


def search_commits(keywords, modules=None):
    """用关键词在 commit 历史里搜，返回相关的 commit 信息。"""
    terms = _expand_search_terms(keywords, modules or [])
    out = []
    for kw in terms[:16]:
        if not kw:
            continue
        # git log --grep 默认区分大小写，加 -i 忽略（commit 里 语音助手/语音助手 混用）
        log = git("log", "--all", "-i", f"--grep={kw}", "--format=%H%x00%s%x00%b%x1e", "-n", "10")
        for block in log.split("\x1e"):
            if not block.strip():
                continue
            parts = block.split("\x00")
            if len(parts) < 3:
                continue
            h, subj, body = parts[0].strip(), parts[1].strip(), parts[2].strip()
            if not h:
                continue
            parsed = _parse_commit_message(subj + "\n" + body)
            out.append({
                "hash": h,
                "short": h[:8],
                "subject": subj,
                "root_cause": parsed["root_cause"],
                "solution": parsed["solution"],
                "test_suggest": parsed["test_suggest"],
                "tickets": parsed["tickets"],
            })
    # 去重（按 hash）
    seen = set()
    uniq = []
    for c in out:
        if c["hash"] not in seen:
            seen.add(c["hash"])
            uniq.append(c)
    uniq = uniq[:15]

    # 对每个 commit 拉改动文件列表 + 关键 diff（前 8 个拉 diff，避免太慢）
    for i, c in enumerate(uniq):
        c["files"] = _commit_changed_files(c["hash"])
        if i < 8:
            c["diff"] = _commit_diff(c["hash"])
        else:
            c["diff"] = ""
    return uniq


# 宽泛到无检索价值的标签：ISSUE 项目里几乎每张票都挂着，用它们检索等于全表扫
_BROAD_JIRA_TERMS = {"语音", "语音助手", "超级语音助手2.0", "车控", "卡片", "桌面", "主屏", "widget"}


def search_jira(keywords, modules, tickets=None, max_results=15):
    """用关键词/模块搜 Jira 历史相似票，并按相关性打分截断。

    ★ 改版原因（2026-11-27）：原来把模块名翻译成 labels 检索（labels="语音" 等），
      而 ISSUE 项目里「语音」「语音助手」「卡片」这些标签几乎人人都挂，
      结果 15 张票全是语音车控类的无关票（实测 ISSUE-4793 一条相关的都没有）。
    现在的策略：
      1. 文本里出现的票号直接拉（最强相关，必进结果）；
      2. 关键词做 summary/description 全文检索——长关键词优先，太短的（<3 字）丢掉；
      3. labels 只用「窄标签」（过滤掉 _BROAD_JIRA_TERMS）；
      4. 拉回后按「关键词命中数」打分，低于阈值的丢掉，避免无关票塞进报告。
    """
    issues = []
    seen = set()

    # 1) 票号直连：文本里提到的票一定相关
    for key in (tickets or [])[:6]:
        if not re.fullmatch(_TICKET_RE, key or ""):
            continue
        try:
            it = jira_mod.get_issue(key)
            if it and it.get("key") and it["key"] not in seen:
                it["_hit"] = ["票号直连"]
                it["_score"] = 100
                seen.add(it["key"])
                issues.append(it)
        except Exception as e:
            print(f"[jira 票号直连失败 {key}] {e}", file=sys.stderr)

    # 2) 关键词全文检索（只用够长、够具体的词）
    good_kw = []
    for kw in keywords:
        kw = (kw or "").strip("、，。 ")
        if len(kw) >= 3 and kw not in ("无", "未知") and kw not in _BROAD_JIRA_TERMS:
            good_kw.append(kw)
    clauses = [f'summary ~ "{kw}" OR description ~ "{kw}"' for kw in good_kw[:5]]

    # 3) 模块标签：只用窄标签
    for m in modules[:3]:
        for term in modules_mod.MODULE_JIRA_TERMS.get(m, []):
            if term not in _BROAD_JIRA_TERMS:
                clauses.append(f'labels = "{term}"')

    if clauses:
        jql = "(" + " OR ".join(clauses) + ") AND project = ISSUE ORDER BY updated DESC"
        try:
            for it in jira_mod.search(jql, max_results=max_results * 2):
                if it.get("key") and it["key"] not in seen:
                    seen.add(it["key"])
                    issues.append(it)
        except Exception as e:
            print(f"[jira 搜索失败] {e}", file=sys.stderr)

    # 4) 相关性打分：标题/描述里命中了几个关键词
    scored = []
    for it in issues:
        if it.get("_score") == 100:
            scored.append(it)
            continue
        blob = ((it.get("summary") or "") + " " + (it.get("description") or ""))[:3000]
        hits = [kw for kw in good_kw if kw and kw in blob]
        # 模块词也算半分（命中业务模块说明至少在同一块代码里）
        mod_hits = [m for m in modules if m and m in blob]
        score = len(hits) * 10 + len(mod_hits) * 3
        it["_hit"] = hits + [f"模块:{m}" for m in mod_hits]
        it["_score"] = score
        if score >= 10:       # 至少命中一个具体关键词才算相关
            scored.append(it)

    scored.sort(key=lambda x: -x.get("_score", 0))
    dropped = len(issues) - len(scored)
    if dropped > 0:
        print(f"[jira] 检索到 {len(issues)} 张，按相关性丢弃 {dropped} 张无关票", file=sys.stderr)
    return scored[:max_results]


def _fmt_issues(issues):
    """把历史票列表格式化成给 LLM 的文本（带相关性命中，让 LLM 知道哪条更可信）。"""
    if not issues:
        return "（未查到相关历史票）"
    lines = []
    for it in issues[:10]:
        seg = [f"{it['key']} {it['summary'][:70]}"]
        if it.get("_hit"):
            seg.append("命中:" + ",".join(it["_hit"][:4]))
        if it.get("module"):
            seg.append(f"模块:{it['module']}")
        if it.get("impact"):
            seg.append(f"变更影响:{it['impact'][:80]}")
        if it.get("verify_note"):
            seg.append(f"★验证说明:{it['verify_note'][:150]}")
        if it.get("verify_result"):
            seg.append(f"验证结果:{it['verify_result'][:80]}")
        if it.get("description"):
            desc = it["description"].replace("\n", " ")[:180]
            seg.append(f"描述:{desc}")
        lines.append(" | ".join(seg))
    return "\n".join(lines)


def _rank_commits(commits, keywords, modules):
    """按相关性给 commit 排序：带 Test suggest 的优先，关键词命中多的优先。

    ★ 改版原因（2026-11-27）：实测 15 条 commit 里 13 条带 Test suggest（同事手写的
      真实验证步骤，是最高质量的回归场景来源），但原来按 git log 返回顺序喂给 LLM，
      LLM 最后一条 commit 来源的场景都没产出。现在把它们排到最前面。
    """
    for c in commits:
        blob = " ".join([
            c.get("subject") or "", c.get("root_cause") or "",
            c.get("solution") or "", c.get("test_suggest") or "",
        ])
        hits = [kw for kw in keywords if kw and len(kw) >= 2 and kw in blob]
        mod_hits = [m for m in modules if m and m in blob]
        c["_hit"] = hits + [f"模块:{m}" for m in mod_hits]
        c["_score"] = (
            len(hits) * 10
            + len(mod_hits) * 3
            + (8 if c.get("test_suggest") else 0)      # 有验证步骤：直接加权
            + (4 if c.get("root_cause") else 0)        # 有根因说明：加权
        )
    commits.sort(key=lambda x: -x.get("_score", 0))
    # 同一改动常被推多次（apply 补丁 / 各分支 squash），主题+根因一样的只留分数最高那条，
    # 否则报告里会出现 2f4fc581 和 b036f3ca 这种「同一条提交列两遍」。
    uniq, seen = [], set()
    for c in commits:
        k = (c.get("subject") or "")[:60] + "|" + (c.get("root_cause") or "")[:40]
        if k in seen:
            continue
        seen.add(k)
        uniq.append(c)
    return uniq


def _fmt_commits(commits):
    """把 commit 列表格式化成给 LLM 的文本。

    Test suggest 单独拎出来强调——它是同事手写的真实验证步骤，
    prompt 里要求 LLM 必须优先把它转成回归场景。
    """
    if not commits:
        return "（未查到相关提交）"
    lines = []
    for c in commits[:10]:
        seg = [f"{c['short']} {c['subject'][:60]}"]
        if c.get("root_cause"):
            seg.append(f"根因:{c['root_cause'][:120]}")
        if c.get("solution"):
            seg.append(f"方案:{c['solution'][:100]}")
        if c.get("files"):
            seg.append("改动文件:" + ";".join(f.rsplit("/", 1)[-1] for f in c["files"][:4]))
        lines.append(" | ".join(seg))
        # Test suggest 独占一行并标注，提高 LLM 采纳率
        if c.get("test_suggest"):
            lines.append(f"    ★Test suggest（同事手写的验证步骤，优先转成回归场景）：{c['test_suggest'][:200]}")
    return "\n".join(lines)


def _extract_log_anchors(text, errors=None):
    """从用户输入里提取「关键日志行」作为证据锚点。

    ★ 改版原因（2026-11-27）：原来只认 FATAL/Exception/Error/at 堆栈，
      但车机这类问题的命门往往是**普通 I/D 级业务日志**，例如
        LauncherWidgetAllocator: onAllocateRequested: reuse(fallback) MapNaviWidget 2
        LauncherWidgetAllocator: bind deferred until old user stopped
      实测 ISSUE-4793 这票抓到 0 条锚点，而这两行正是根因证据。

    现在三路并行抓：
      1. 崩溃类（FATAL/Exception/Error/ANR/堆栈）—— 原有逻辑，优先级最高；
      2. LLM 提取出的关键字（errors 参数，如类名/方法名/错误短语）回捞原文行；
      3. 本仓库已知的业务日志 tag（Allocator/Coordinator/Manager/Cache 等）。
    """
    anchors = []
    seen = set()

    def push(line, why):
        s = line.strip()
        if len(s) < 8:
            return
        key = s[:80]
        if key in seen:
            return
        seen.add(key)
        anchors.append({"line": s[:220], "why": why})

    lines = [l.strip() for l in text.splitlines() if l.strip()]

    # 1) 崩溃类
    for s0 in lines:
        if re.search(r"(FATAL|Exception|Caused by|ANR|崩溃|报错)", s0, re.I):
            push(s0, "崩溃/异常")
        elif re.search(r"at\s+(?:com\.carmaker|android\.|java\.)[\w\.$]+\(", s0):
            push(s0, "堆栈帧")

    # 2) LLM 提取的关键字回捞原文（最有价值：它已经判断过这是关键信息）
    for kw in (errors or [])[:10]:
        kw = (kw or "").strip()
        if len(kw) < 4:
            continue
        for s0 in lines:
            if kw in s0:
                push(s0, f"命中关键字「{kw}」")
                break          # 每个关键字只取第一条，避免同一关键字刷屏

    # 3) 业务日志 tag（本仓库常见的组件日志，带时间戳/PID 的行优先）
    for s0 in lines:
        if len(anchors) >= 10:
            break
        if re.search(r"\b[A-Z][A-Za-z]{4,}(?:Allocator|Coordinator|Manager|Cache|Controller|"
                     r"ViewModel|Fragment|HostView|Helper|Scene|Engine|Rule)\b\s*:", s0):
            push(s0, "业务日志")

    return anchors[:10]


DEEPDIVE_TOP_N = 3      # 证据最强的前 N 条回归场景自动展开（前置/步骤/判定/日志）


def analyze(text, progress_callback=None, deepdive_top=DEEPDIVE_TOP_N):
    """核心分析流程。输入「问题+日志」文本，返回结构化结果。

    progress_callback(step_no, detail) 可选：每完成一步调用一次，
    detail 含 step/tool/model/hits/elapsed_ms，用于飞书卡片实时进度。
    不传则行为与原来完全一致。

    若输入里含 Jira 票号（如 ISSUE-4793），先拉该票的描述+评论拼成
    问题文本，再继续分析（即「按票号查单」）。
    """
    text = (text or "").strip()
    if not text:
        return {"error": "输入为空"}

    # 按票号查单：识别到票号时，拉取该票描述+评论，替换/扩充输入
    ticket_match = re.search(r"\bISSUE-\d+\b", text)
    if ticket_match:
        tkey = ticket_match.group(0)
        try:
            issue = jira_mod.get_issue(tkey)
            comments = jira_ext.get_comments(tkey)
            parts = [f"【工单】{issue.get('key')} {issue.get('summary') or ''}"]
            if issue.get("module"):
                parts.append(f"【所属模块】{issue['module']}")
            if issue.get("description"):
                parts.append(f"【问题描述】\n{issue['description']}")
            for c in comments:
                parts.append(f"【评论 {c['author']}】\n{c['body']}")
            # 保留用户原输入里除票号外的补充文字（若有）
            extra = text.replace(ticket_match.group(0), "", 1).strip()
            if extra:
                parts.append(f"【用户补充】\n{extra}")
            text = "\n\n".join(parts)
        except Exception as e:
            print(f"[按票号拉取失败 {tkey}] {e}", file=sys.stderr)

    MODEL = getattr(llm_mod, "MODEL", "deepseek-v4-pro")
    _t0 = time.time()

    def _emit(step_no, step, tool, hits=None, model=None):
        if not progress_callback:
            return
        try:
            progress_callback(step_no, {
                "step": step,
                "tool": tool,
                "model": model,
                "hits": hits,
                "elapsed_ms": int((time.time() - _t0) * 1000),
            })
        except Exception:
            pass

    result = {
        "extract": {},
        "regressions": [],
        "analysis": {
            "conclusion": "",
            "expect_actual": "",
            "risks": [],
            "advice": "",
            "rebuttal": [],
            "assumptions": [],
        },
        "issues": [],
        "commits": [],
        "modules": [],
        "log_anchors": [],   # 日志证据锚点（从输入日志里提取的关键报错行）
    }

    # 1. LLM 提取关键信息
    try:
        raw_extract = call_llm(text, system=EXTRACT_SYSTEM_PROMPT, max_tokens=400)
        extract = parse_extract(raw_extract)
    except Exception as e:
        print(f"[提取失败] {e}", file=sys.stderr)
        extract = {"keywords": [], "modules": [], "errors": [], "tickets": []}
    _emit(1, "LLM 提取关键信息", "call_llm(EXTRACT)", hits=len(extract.get("keywords", [])), model=MODEL)

    # 本地兜底：用模块映射表从文本直接命中模块，补充 LLM 可能漏掉的
    local_modules = modules_mod.detect_modules_in_text(text)
    extract["modules"] = list(dict.fromkeys(extract.get("modules", []) + local_modules))
    # 本地兜底：正则提取票号
    local_tickets = re.findall(r"ISSUE-\d+", text)
    extract["tickets"] = list(dict.fromkeys(extract.get("tickets", []) + local_tickets))
    # 本地兜底：从日志错误里提取类名（Java 全限定名）
    if not extract.get("errors"):
        cls = re.findall(r"(?:at\s+)?(?:com\.carmaker[\w\.$]+)", text)
        extract["errors"] = list(dict.fromkeys(cls))[:8]
    _emit(2, "模块/票号兜底命中", "detect_modules_in_text", hits=len(extract.get("modules", [])))

    # 日志证据锚点：从输入里提取「关键报错行」（含异常/FATAL/Error/堆栈 at 的行），
    # 作为问题分析里「日志证据」的锚点，供前端展示可回溯的原始日志行。
    result["log_anchors"] = _extract_log_anchors(text, extract.get("errors"))
    _emit(3, "提取日志证据锚点", "_extract_log_anchors", hits=len(result["log_anchors"]))

    keywords = extract.get("keywords", [])
    modules = extract.get("modules", [])
    result["extract"] = extract
    result["modules"] = modules

    # 2. 查 Jira 库
    issues = search_jira(keywords, modules, tickets=extract.get("tickets"))
    result["issues"] = issues
    _emit(4, "查 Jira 历史相似票", "search_jira", hits=len(issues))

    # 3. 查 commit 库
    # 检索词 = LLM 关键词 + 本地模块对应的英文/中文关键词 + 票号（在 search_commits 内部扩充）
    search_terms = list(keywords) + extract.get("tickets", [])
    commits = search_commits(search_terms, modules)
    commits = _rank_commits(commits, keywords, modules)
    result["commits"] = commits
    _emit(5, "查 git 相关提交", "git log --grep", hits=len(commits))

    # 4. LLM 综合分析
    analyze_input = (
        f"【用户输入的问题 + 日志】\n{text[:4000]}\n\n"
        f"【从 Jira 历史库查到的相似票】\n{_fmt_issues(issues)}\n\n"
        f"【从 git 提交历史查到的相关提交】\n{_fmt_commits(commits)}\n\n"
        f"【本次命中的模块】{', '.join(modules) if modules else '未知'}\n"
        f"【模块边界参考】{', '.join(modules_mod.all_module_names())}"
    )
    try:
        raw_analyze = call_llm(analyze_input, system=ANALYZE_SYSTEM_PROMPT, max_tokens=1500)
        parsed = parse_analyze(raw_analyze)
        result["regressions"] = parsed["regressions"]
        result["analysis"] = parsed["analysis"]
    except Exception as e:
        print(f"[分析失败] {e}", file=sys.stderr)
        # 降级：直接用历史票的验证说明 + commit 的 Test suggest 当回归场景
        for it in issues[:5]:
            if it.get("verify_note"):
                result["regressions"].append({
                    "scene": it["verify_note"],
                    "trigger": "",
                    "owner": it.get("module") or "",
                    "strength": "强",
                    "source": "历史票",
                    "why": f"来自 {it['key']} 的验证说明",
                })
        for c in commits[:5]:
            if c.get("test_suggest"):
                result["regressions"].append({
                    "scene": c["test_suggest"],
                    "trigger": "",
                    "owner": "",
                    "strength": "强",
                    "source": "commit",
                    "why": f"来自提交 {c['short']} 的 Test suggest",
                })
        result["analysis"]["conclusion"] = "（LLM 分析失败，以下为历史票/提交里已有的验证建议，供参考）"
        result["analysis"]["advice"] = "请重新运行分析，或检查 LLM 网关配置。"
        result["analysis"]["rebuttal"] = ["LLM 分析失败，未做反证排查"]
        result["analysis"]["assumptions"] = ["结论未经过 LLM 综合，仅为历史数据直出"]
    _emit(6, "LLM 综合分析", "call_llm(ANALYZE)", hits=len(result["regressions"]), model=MODEL)

    # 5. 为每条回归场景补「关联票号 + 修复提交」的可点击链接（从依据文本里提取）
    for r in result["regressions"]:
        r["refs"] = _extract_refs(r.get("why", ""), commits)
    _emit(7, "补关联链接", "_extract_refs", hits=len(result["regressions"]))

    # 6. 归因总结：汇总回归场景的 owner，判断是哪方（业务模块）原因导致
    result["attribution"] = _summarize_attribution(result)

    # 7. 只在报告里真正引用到的证据（避免把 15 张无关票全列出来）
    result["cited"] = _collect_cited(result)
    _emit(8, "筛出被引用的证据", "_collect_cited",
          hits=len(result["cited"]["issues"]) + len(result["cited"]["commits"]))

    # 8. 证据最强的前 N 条场景自动深挖（前置条件 / 步骤 / PASS-FAIL / 看哪些日志）
    #    为什么自动做：原来只有网页能手动点「深挖」，飞书报告里的场景只有一句话、
    #    测试同事拿到也不知道怎么执行。前 N 条自动展开，其余保持简略以控成本。
    if deepdive_top > 0 and result["regressions"]:
        order = {"强": 0, "中": 1, "弱": 2}
        ranked = sorted(
            range(len(result["regressions"])),
            key=lambda i: order.get(result["regressions"][i].get("strength"), 3),
        )[:deepdive_top]
        for n, idx in enumerate(ranked, 1):
            r = result["regressions"][idx]
            try:
                dd = deepdive(r.get("scene", ""), text, commits)
                if not dd.get("error"):
                    r["detail"] = dd
            except Exception as e:
                print(f"[自动深挖失败] {e}", file=sys.stderr)
            _emit(8 + n, f"展开场景 {n}/{len(ranked)}", "deepdive", model=MODEL)

    return result


def _collect_cited(result):
    """从回归场景的 refs / 依据文本里，反查「真正被引用到的」票和提交。

    ★ 改版原因（2026-11-27）：报告底部原来无脑列出检索到的全部 15 张票 + 15 条提交，
      里面大半是无关的（实测 ISSUE-4793 的 15 张票全是语音车控类），
      读者分不清哪条才是真依据。现在只列被结论/场景引用到的。
    """
    issues = result.get("issues", []) or []
    commits = result.get("commits", []) or []
    analysis = result.get("analysis", {}) or {}

    # 收集「支持结论」的文本里出现的票号/短码。
    # ★ 注意不要收 analysis["excluded"]（已排除）——那里提到的 commit 是被明确否掉的方向，
    #   收进来会把「与本问题无关」的提交当成证据列出（实测会多列 3 条无关提交）。
    blob = " ".join([
        analysis.get("chain") or "", analysis.get("conclusion") or "",
        analysis.get("confidence") or "", analysis.get("advice") or "",
        " ".join(analysis.get("risks") or []),
        " ".join(analysis.get("todo") or []),
        " ".join(a.get("what", "") for a in (analysis.get("actions") or [])),
        " ".join((r.get("why") or "") + " " + (r.get("scene") or "")
                 for r in result.get("regressions", []) or []),
    ])
    # 被明确排除的短码：即使在别处也出现过，也不当作支持性证据
    excluded_blob = " ".join(analysis.get("excluded") or [])
    excluded_shas = set(re.findall(r"\b[0-9a-f]{7,40}\b", excluded_blob))
    excluded_tickets = set(re.findall(_TICKET_RE, excluded_blob))
    cited_tickets = set(re.findall(_TICKET_RE, blob))
    cited_shas = set(re.findall(r"\b[0-9a-f]{7,40}\b", blob))

    # refs 里已经解析好的也算
    for r in result.get("regressions", []) or []:
        refs = r.get("refs") or {}
        for t in refs.get("tickets") or []:
            if t.get("key"):
                cited_tickets.add(t["key"])
        for c in refs.get("commits") or []:
            if c.get("sha"):
                cited_shas.add(c["sha"])

    cited_shas -= excluded_shas
    cited_tickets -= excluded_tickets

    out_issues = [it for it in issues if it.get("key") in cited_tickets]
    out_commits = [c for c in commits
                   if any(c["hash"].startswith(x) or x.startswith(c["short"]) for x in cited_shas)]

    # 给证据补可点击链接（jira.search / search_commits 返回的对象本身没有 url 字段，
    # 只有 refs 里有 url，渲染层拿不到就点不了）
    for it in out_issues:
        it = dict(it) if not isinstance(it, dict) else it
        if not it.get("url"):
            it["url"] = f"{JIRA_BASE}/browse/{it['key']}"
    out_issues = [dict(it) if not it.get("url") else it for it in out_issues]
    out_commits = [dict(c) for c in out_commits]
    for c in out_commits:
        if not c.get("url") and not c.get("gerrit_url"):
            c["url"] = _gerrit_web_url(c["short"])

    # 一条都没引用到时的兜底：只列「确有相关性」的（票号直连，或关键词命中够多的），
    # 绝不无脑取前 3 条——否则会把「卡片堆叠动画」这种无关提交当成本票证据列出来。
    fallback = False
    if not out_issues and not out_commits:
        fallback = True
        out_issues = [it for it in issues if it.get("_score", 0) >= 20][:3]
        out_commits = [c for c in commits if c.get("_score", 0) >= 20][:3]

    return {
        "issues": out_issues,
        "commits": out_commits,
        "fallback": fallback,
        "searched": {"issues": len(issues), "commits": len(commits)},
    }


def _summarize_attribution(result):
    """基于回归场景清单 + 责任方定位，输出详细归因总结（业务模块 + 类/文件级）。

    返回 dict：
      {
        "owners": [{"module": "卡片/组件", "count": 5}, ...],   # 按出现次数降序
        "ownership": [{"module", "cls", "why"}, ...],          # 责任方定位（类/文件级）
        "summary": "主要责任方为「卡片/组件」（5/5 条回归场景），其次…",
      }
    """
    regs = result.get("regressions", []) or []
    analysis = result.get("analysis", {}) or {}
    ownership = analysis.get("ownership", []) or []

    # 统计 owner 出现次数（忽略空 owner）
    counter = {}
    for r in regs:
        owner = (r.get("owner") or "").strip()
        if not owner or owner in ("未知", "无"):
            continue
        counter[owner] = counter.get(owner, 0) + 1

    owners = [{"module": k, "count": v} for k, v in
              sorted(counter.items(), key=lambda x: (-x[1], x[0]))]

    total = len(regs)
    if not owners:
        summary = "未能从回归场景中归纳出明确责任方（场景未标注责任模块）。"
    elif len(owners) == 1:
        m = owners[0]
        summary = f"主要责任方为「{m['module']}」（{m['count']}/{total} 条回归场景指向该模块）。"
    else:
        top = owners[0]
        rest = "、".join(f"「{o['module']}」{o['count']}条" for o in owners[1:4])
        summary = (f"主要责任方为「{top['module']}」（{top['count']}/{total} 条回归场景），"
                   f"其次 {rest}。")

    # 责任方定位（类/文件级）补充
    if ownership:
        lines = []
        for o in ownership:
            seg = f"「{o['module']}」"
            if o.get("cls") and o["cls"] != "待确认":
                seg += f" → {o['cls']}"
            if o.get("why"):
                seg += f"：{o['why']}"
            lines.append(seg)
        summary += "\n\n责任方定位：\n" + "\n".join(f"- {ln}" for ln in lines)

    # 与一句话结论里的责任方对齐（若结论里有更明确的责任方标注，补一句）
    concl = analysis.get("conclusion") or ""
    m = re.search(r"责任方[:：]\s*([^】\]]+)", concl)
    if m and m.group(1).strip() and not any(o["module"] == m.group(1).strip() for o in owners):
        summary += f"（一句话结论标注责任方为「{m.group(1).strip()}」）"

    return {"owners": owners, "ownership": ownership, "summary": summary}


def deepdive(scene, original_text, commits=None):
    """深挖单条回归场景：给出详细排查步骤（复现/日志/代码/预期/判定）。"""
    scene = (scene or "").strip()
    original_text = (original_text or "").strip()
    if not scene:
        return {"error": "场景为空"}

    # 拼相关 commit 的实际改动代码（diff），让 LLM 能引用真实代码而非凭空推断
    code_ctx = ""
    for c in (commits or [])[:6]:
        seg = f"[{c.get('short','')}] {c.get('subject','')[:50]}"
        if c.get("files"):
            seg += "\n改动文件: " + "; ".join(c["files"][:5])
        if c.get("diff"):
            seg += "\n关键 diff:\n" + c["diff"][:800]
        code_ctx += seg + "\n\n"
    if code_ctx:
        code_ctx = "【相关 commit 的实际改动代码（可引用）】\n" + code_ctx

    prompt = (
        f"【要深挖的回归场景】\n{scene}\n\n"
        f"【原始问题描述 + 日志（供参考背景）】\n{original_text[:3000]}\n\n"
        f"{code_ctx}"
    )
    try:
        raw = call_llm(prompt, system=DEEPDIVE_SYSTEM_PROMPT, max_tokens=800)
        return parse_deepdive(raw)
    except Exception as e:
        print(f"[深挖失败] {e}", file=sys.stderr)
        return {
            "repro": [],
            "log_keywords": [],
            "code": "",
            "expect_actual": "",
            "verdict": "",
            "error": f"深挖失败：{e}",
        }


# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------
class Handler(BaseHTTPRequestHandler):
    def _send(self, body, ctype="application/json; charset=utf-8", status=200):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            with open(os.path.join(BASE, "index.html"), "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        else:
            self._send({"error": "not found"}, status=404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path in ("/api/analyze", "/api/deepdive"):
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                data = json.loads(body or "{}")
            except Exception:
                data = {}
            if path == "/api/analyze":
                text = data.get("text", "")
                result = analyze(text)
            else:
                scene = data.get("scene", "")
                original = data.get("original_text", "")
                commits = data.get("commits", [])
                result = deepdive(scene, original, commits)
            self._send(result)
        else:
            self._send({"error": "not found"}, status=404)

    def log_message(self, *args):
        pass  # 静默访问日志


def main():
    global PORT
    for a in sys.argv[1:]:
        if a == "--port":
            pass
        elif a.isdigit():
            PORT = int(a)
        elif a.startswith("--repo="):
            global REPO
            REPO = a.split("=", 1)[1]
    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"回归排查看板已启动: http://localhost:{PORT}")
    print(f"仓库: {REPO}")
    server.serve_forever()


if __name__ == "__main__":
    main()
