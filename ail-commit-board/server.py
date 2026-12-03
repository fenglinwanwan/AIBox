#!/usr/bin/env python3
"""CarLauncher 团队提交看板 —— 轻量 Web 服务。

纯标准库实现，无需安装第三方依赖。
- GET /           -> 返回 index.html
- GET /api/data   -> 返回合并后的数据（提交 + AI 描述）
- GET /api/refresh-> 重新扫描 git（供"手动刷新"按钮调用）

用法：
  python3 server.py            # 默认 0.0.0.0:8800
  python3 server.py --port 8800
"""
import json
import os
import re
import subprocess
import sys
import threading
import configparser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import urlparse, unquote

# 复用 ai_describe 的网关调用能力（懒加载时按需生成 AI 描述）
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ai_describe import call_llm, SYSTEM_PROMPT  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "data")
COMMITS = os.path.join(DATA, "commits.json")
DESC = os.path.join(DATA, "ai_descriptions.json")
FILES = os.path.join(DATA, "files.json")
REPO = "/home/deploy-user/归档/代码项目/dm/AIL/CarLauncher"
PORT = 8800
_desc_lock = threading.Lock()

def git(*args):
    return subprocess.run(["git", "-C", REPO, *args],
                          capture_output=True, text=True).stdout

# 可切换的模型列表（对齐内部 litellm 网关 / 团队工作台那组）
MODELS = [
    "deepseek-v4-pro",
    "kimi-k3.1-pro",
    "glm-5.3-flash",
    "glm-5.3",
    "qwen3.8-max",
    "deepseek-v4.1-flash",
]

def git(*args):
    return subprocess.run(["git", "-C", REPO, *args],
                          capture_output=True, text=True).stdout

def load_merged():
    with open(COMMITS, encoding="utf-8") as f:
        commits = json.load(f)
    desc = {}
    if os.path.exists(DESC):
        with open(DESC, encoding="utf-8") as f:
            desc = json.load(f)
    for c in commits["commits"]:
        c["ai_desc"] = desc.get(c["hash"], "")
        # 控制体积：只保留前若干文件
        c["files"] = c["files"][:20]
    return commits

def refresh():
    # 先尝试从远程 git fetch（凭据来自 .config 的 [gerrit] 段）
    fetch_ok, fetch_msg = try_fetch_remote()
    # 再扫描本地仓库（fetch 是否成功都继续扫，保证看板总能返回数据）
    subprocess.run([sys.executable, os.path.join(BASE, "scan.py"), REPO],
                   capture_output=True, text=True)
    data = load_merged()
    data["_refresh_note"] = fetch_msg if fetch_ok else ("远程拉取：跳过（" + fetch_msg + "）")
    return data

def try_fetch_remote():
    """git fetch 远程 Gerrit。凭据从 .config 的 [gerrit] 段读取。

    返回 (ok, message)。fetch 失败或未配置凭据时返回 (False, 原因)，不抛异常、不阻断刷新。
    """
    cfg_path = os.path.join(BASE, ".config")
    if not os.path.exists(cfg_path):
        return False, "未找到 .config，无 Gerrit 凭据"
    cfg = configparser.ConfigParser()
    try:
        cfg.read(cfg_path, encoding="utf-8")
    except Exception:
        return False, "读取 .config 失败"
    if not cfg.has_section("gerrit"):
        return False, ".config 无 [gerrit] 段"
    url = cfg.get("gerrit", "url", fallback="").strip()
    username = cfg.get("gerrit", "username", fallback="").strip()
    password = cfg.get("gerrit", "password", fallback="").strip()
    if not url or not username or not password:
        return False, "[gerrit] 段的 url/username/password 未填全"

    # 把账号密码拼进 URL，仅用于本次 fetch（不写回 .config、不落盘到 git config）。
    # 账号/密码里的特殊字符（/ + = @ 等）必须做 URL 编码，否则会破坏 URL 结构。
    from urllib.parse import quote
    username_enc = quote(username, safe="")
    password_enc = quote(password, safe="")
    if "://" in url:
        scheme, rest = url.split("://", 1)
        fetch_url = f"{scheme}://{username_enc}:{password_enc}@{rest}"
    else:
        fetch_url = f"{username_enc}:{password_enc}@{url}"

    r = subprocess.run(
        ["git", "-C", REPO, "fetch", fetch_url, "+refs/heads/*:refs/remotes/origin/*"],
        capture_output=True, text=True, timeout=120,
    )
    if r.returncode != 0:
        err = (r.stderr or "").strip().splitlines()
        msg = err[-1] if err else "未知错误"
        return False, msg[:200]
    return True, "已从远程 Gerrit 拉取最新提交"

def _load_desc():
    if os.path.exists(DESC):
        with open(DESC, encoding="utf-8") as f:
            return json.load(f)
    return {}

def _save_desc(desc):
    os.makedirs(DATA, exist_ok=True)
    with open(DESC, "w", encoding="utf-8") as f:
        json.dump(desc, f, ensure_ascii=False, indent=1)

def get_or_generate_desc(h, c, model=None, force=False):
    """懒加载：优先取缓存，没有则实时调网关生成并缓存。

    model: 指定模型重新生成（不指定则用 ai_describe 里的默认 MODEL）。
    force: 为 True 时忽略缓存，强制用 model 重新生成并覆盖缓存。
    """
    desc = _load_desc()
    if not force and h in desc and desc[h].strip():
        return desc[h]
    # 生成
    try:
        diff = git("show", "--format=", "--unified=2", h)
        if len(diff) > 6000:
            diff = diff[:6000] + "\n...[diff 过长，已截断]..."
        user = (
            f"提交：{c['subject']}\n作者：{c['author']}\n"
            f"改动文件（{len(c['files'])} 个，增{c['stat']['add']}删{c['stat']['del']}）：\n"
            + "\n".join("  " + f["path"] for f in c["files"][:15])
            + f"\n\n代码改动(diff)：\n{diff}"
        )
        text = call_llm(user, model=model)
        with _desc_lock:
            desc = _load_desc()
            desc[h] = text
            _save_desc(desc)
        return text
    except Exception as e:
        if force:
            raise  # force（用户手动重生成）时把错误抛给上层，让接口返回明确错误
        return ""  # 懒加载失败返回空，前端显示"暂无"

def commit_detail(h):
    """返回单条提交的完整信息：完整文件列表 + 完整 diff + AI 描述（懒加载）。

    优先读 commits.json 快照；快照过旧没有该提交时，实时 git 兜底
    （技术债时间线会点到快照之后的新提交，diff 本身一直实时取）。
    """
    with open(COMMITS, encoding="utf-8") as f:
        raw = json.load(f)
    base = next((c for c in raw["commits"] if c["hash"].startswith(h)), None)
    if base is None:
        # 快照里没有：快照过旧、git 仓库里有更新的提交 -> 实时取基本信息
        try:
            subject = git("log", "-1", "--format=%s", h).strip()
            author = git("log", "-1", "--format=%an", h).strip()
            date = git("log", "-1", "--format=%ad", "--date=iso-strict", h).strip()
        except Exception:
            return {"error": "not found"}
        if not subject:
            return {"error": "not found"}
        base = {"hash": h, "short": h[:8], "subject": subject, "author": author,
                "date": date, "body": "", "files": [], "stat": {"add": 0, "del": 0}}
        base["ai_desc"] = ""  # 实时兜底的提交不触发 AI 描述生成（时间线只要 diff）
    else:
        base["ai_desc"] = get_or_generate_desc(base["hash"], base)
    # 实时取完整 diff（限制 60KB，避免超大）
    diff = git("show", "--format=", "--unified=3", base["hash"])
    if len(diff) > 60000:
        diff = diff[:60000] + "\n...[diff 过长，已截断]..."
    base["diff"] = diff
    return base

HEAT_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 团队代码的代码分析助手。用户给你一个文件的路径、它最近的 git 提交记录"
    "和一段代码内容片段，请你用简洁中文分三段回答（每段前面用小标题）：\n"
    "1)【这个文件是做什么的】根据类名/包名/代码内容判断它的职责（是什么组件、负责什么功能）；\n"
    "2)【最近改了什么】根据最近提交的 subject 总结近期在改哪些东西（修 bug 还是加功能、围绕什么方向）；\n"
    "3)【技术债判断】结合 fix 占比、改动频率、多人轮番改等信号，判断它是不是重构热点、风险在哪。\n"
    "要求：通俗、直接，每段 1~3 句，总长不超过 200 字；不要复述原始 diff 或数字堆砌，给结论。"
    "如果代码内容片段无法判断职责，就根据文件名和包名合理推断并明说'推断'。"
)


def load_files():
    if not os.path.exists(FILES):
        return {"files": []}
    with open(FILES, encoding="utf-8") as f:
        return json.load(f)


def _file_head(path, max_chars=1500):
    """取文件当前内容开头一段，用于让 AI 判断职责。容错返回空。"""
    try:
        text = git("show", f"HEAD:{path}")
    except Exception:
        return ""
    if not text:
        return ""
    return text[:max_chars]


def _file_recent_commits(path, n=8):
    """取该文件最近的 n 条提交 subject（--follow 追踪重命名）。容错返回空列表。"""
    try:
        out = git("log", "--follow", "--oneline", "--date=short",
                  f"--format=%ad %s", f"-{n}", "--", path)
    except Exception:
        return []
    return [l.strip() for l in out.splitlines() if l.strip()]


def explain_file(path):
    """对某个文件做 AI 技术债解读：文件职责 + 最近改动 + 技术债判断。"""
    data = load_files()
    f = next((x for x in data["files"] if x["path"] == path), None)
    if f is None:
        return {"error": "not found"}
    fix_ratio = (f["fix"] / f["commits"] * 100) if f["commits"] else 0
    months = ", ".join(f"{k}:{v}次" for k, v in f["months"].items())

    recent = _file_recent_commits(path)
    recent_txt = "\n".join(f"  - {c}" for c in recent) if recent else "（无）"
    head = _file_head(path) or "（无法读取文件内容，可能是二进制或已删除）"

    prompt = (
        f"文件路径：{f['path']}\n"
        f"改动 {f['commits']} 次（fix {f['fix']} 次 / new {f['new']} 次 / mod {f['mod']} 次），"
        f"fix 占比 {fix_ratio:.0f}%\n"
        f"累计增 {f['add']} 行删 {f['del']} 行，涉及 {f['authors_count']} 位作者\n"
        f"时间跨度 {f['first']} ~ {f['last']}，月度改动：{months}\n\n"
        f"最近提交记录：\n{recent_txt}\n\n"
        f"代码内容片段（开头）：\n{head}"
    )
    try:
        text = call_llm(prompt, system=HEAT_SYSTEM_PROMPT, max_tokens=600)
    except Exception:
        text = ""
    return {"path": path, "ai": text, "stat": f, "recent": recent}


# ==================== 技术债深挖（反复出问题诊断） ====================

DEBT_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 团队代码的技术债诊断助手。用户给你一个文件「反复出问题」的档案：\n"
    "多次 fix 提交（subject、Root cause/Solution、每次 fix 的 diff 节选）以及文件当前代码头部。\n"
    "你的任务：深究这个文件为什么反复出问题？技术债在哪？怎么还？\n\n"
    "【输出格式 · 严格逐行纯文本，禁止 JSON、禁止 markdown 代码块、禁止任何多余说明】\n"
    "每行一个字段，字段间用制表符(TAB)分隔，行序固定：\n"
    "结论<TAB>一句话定性<TAB>严重度(高/中/低)\n"
    "债类型<TAB>技术债类型（职责过重/时序耦合/状态管理混乱/边界处理缺失/重复逻辑/缺防护与测试 等，多个用顿号分隔）\n"
    "根因<TAB>根因名<TAB>修复次数<TAB>治标还是治本<TAB>一句话说明（最多4行，按修复次数降序）\n"
    "深层原因<TAB>一句话（设计/实现层面为什么反复出问题，最多3行）\n"
    "建议<TAB>一条可执行的重构建议（最多3行，按优先级降序）\n\n"
    "【约束】\n"
    "1. 根因聚类要具体：把多次 fix 归为同一根因时，说明依据（如「4次修复都在展开/收起状态切换链路」）。\n"
    "2. 保留工单号（ISSUE/ISSUE/ISSUE 等）。\n"
    "3. 允许提关键方法/类名帮助定位，但严禁复述 diff 原文、参数、赋值语句。\n"
    "4. 只输出上述格式，不要输出任何其它文字。"
)


def _load_fix_history():
    p = os.path.join(DATA, "fix_history.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


def _load_debt_cache():
    p = os.path.join(DATA, "ai_debt.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_debt_cache(cache):
    p = os.path.join(DATA, "ai_debt.json")
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
    except Exception:
        pass


def _commit_body_pick(h):
    """单条提交 body 里的 Root cause/Solution 两行（每条 ≤200 字符）。"""
    try:
        body = git("log", "-1", "--format=%B", h)
    except Exception:
        return ""
    key = []
    for ln in (body or "").splitlines():
        s = ln.strip()
        if s.startswith(("Root cause", "Solution", "Cause", "Problem")):
            key.append(s[:200])
            if len(key) >= 2:
                break
    return " | ".join(key)


def _commit_diff_limited(h, max_chars=900):
    """单条提交 diff 节选：只保留文件头（+++ b/）与 +/- 改动行，控制体积。"""
    try:
        diff = git("show", "--format=", "--unified=1", h)
    except Exception:
        return ""
    keep = []
    for ln in diff.splitlines():
        if ln.startswith("+++ b/") or (ln[:1] in "+-" and not ln.startswith(("+++", "---"))):
            keep.append(ln)
    text = "\n".join(keep)
    if len(text) > max_chars:
        text = text[:max_chars] + "\n...[diff 节选，已截断]..."
    return text


def _parse_debt_text(text):
    """解析 DEBT 协议的逐行纯文本输出。坏行就地丢弃，绝不把垃圾塞进结构。"""
    if not text:
        return {}
    stripped = text.strip()
    stripped = re.sub(r"^```[a-zA-Z]*\s*", "", stripped)
    stripped = re.sub(r"\s*```$", "", stripped)
    rep = {"verdict": "", "severity": "", "debt_types": [],
           "root_causes": [], "reasons": [], "suggestions": []}
    for ln in stripped.splitlines():
        parts = ln.split("\t")
        tag = (parts[0] or "").strip()
        vals = [p.strip() for p in parts[1:] if p.strip()]
        if tag == "结论" and vals:
            rep["verdict"] = vals[0]
            if len(vals) > 1 and vals[1] in ("高", "中", "低"):
                rep["severity"] = vals[1]
        elif tag == "债类型" and vals:
            types = re.split(r"[、,，]", vals[0])
            rep["debt_types"] = [t for t in types if t][:5]
        elif tag == "根因" and len(vals) >= 2 and len(rep["root_causes"]) < 4:
            try:
                n = int(re.sub(r"\D", "", vals[1]))
            except Exception:
                n = 0
            rep["root_causes"].append({
                "name": vals[0], "count": n,
                "treat": vals[2] if len(vals) > 2 else "",
                "note": vals[3] if len(vals) > 3 else "",
            })
        elif tag == "深层原因" and vals and len(rep["reasons"]) < 3:
            rep["reasons"].append(vals[0])
        elif tag == "建议" and vals and len(rep["suggestions"]) < 3:
            rep["suggestions"].append(vals[0])
    return rep


def debt_file(path, refresh=False):
    """深挖一个文件「反复出问题」的技术债：全量 fix 档案喂 LLM，输出结构化诊断。

    报告按 path 缓存于 data/ai_debt.json；refresh=1 强制重新生成。
    """
    from datetime import datetime, timezone
    hist = _load_fix_history()
    if hist is None:
        return {"error": "no fix_history",
                "hint": "先运行 python3 scan_files.py 生成 data/fix_history.json"}
    entry = next((x for x in hist["files"] if x["path"] == path), None)
    if entry is None:
        return {"error": "not found"}
    fl = entry["fix_list"]

    # 缓存命中直接返回
    cache = _load_debt_cache()
    if not refresh and cache.get(path, {}).get("report"):
        return {"path": path, "report": cache[path]["report"],
                "generated_at": cache[path].get("generated_at", ""),
                "fix_history": fl, "cached": True}

    # 构造档案：fix 提交（新→旧，最多 10 条，每条 subject + Root cause + diff 节选）+ 当前代码头部
    recent = fl[:10]
    parts = [f"文件：{path}",
             f"fix 提交 {len(fl)} 次，以下是最近 {len(recent)} 次（新→旧）："]
    for it in recent:
        pick = _commit_body_pick(it["h"])
        dline = f"- {it['d']} {it['a']} | {it['s']}"
        if pick:
            dline += " | " + pick
        parts.append(dline)
        dif = _commit_diff_limited(it["h"])
        if dif:
            parts.append("  diff节选:\n" + dif)
    head = _file_head(path, max_chars=1000)
    parts.append(f"\n当前代码头部：\n{head if head else '（无法读取）'}")
    prompt = "\n".join(parts)

    try:
        raw = call_llm(prompt, system=DEBT_SYSTEM_PROMPT, max_tokens=1400)
        report = _parse_debt_text(raw)
    except Exception:
        report = {}
    if not report.get("verdict"):
        return {"path": path, "report": None, "fix_history": fl,
                "error": "ai_failed", "hint": "网关调用失败或解析不出结论，稍后重试（不写入缓存）"}
    cache[path] = {"report": report, "generated_at": datetime.now(timezone.utc).isoformat()}
    _save_debt_cache(cache)
    return {"path": path, "report": report,
            "generated_at": cache[path]["generated_at"],
            "fix_history": fl, "cached": False}


# ==================== 代码考古问答（功能 4） ====================

ARCH_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 团队代码的代码考古助手。用户给你一个文件的 git 提交历史、"
    "git blame 行归属概要、以及代码内容片段，请你讲清楚这个文件的「演进故事」：\n"
    "1) 它最早是为什么被创建的（首个提交的意图）；\n"
    "2) 经历了哪几次关键改动，每次改动的动机（结合提交 subject 里的 Root cause / 工单号）；\n"
    "3) 现在它承担什么职责、代码结构大致如何。\n"
    "要求：按时间线叙述、通俗直接，重点是「为什么这么改」而不是罗列 diff；"
    "保留工单号（ISSUE/ISSUE/ISSUE 等）。总长不超过 400 字。"
    "如果是回答后续追问，就基于之前的上下文直接回答，不要重复整个故事。"
)

# 追问会话上下文（内存，单用户内网工具足够）：session_id -> 消息历史
_arch_sessions = {}
_arch_lock = threading.Lock()


def _git_file_history(path, n=40):
    """取文件全历史（--follow 追踪重命名），返回 [(date, subject)] 列表。"""
    try:
        out = git("log", "--follow", "--date=short",
                  "--format=%ad%x1f%s", f"-{n}", "--", path)
    except Exception:
        return []
    res = []
    for l in out.splitlines():
        l = l.strip()
        if not l:
            continue
        parts = l.split("\x1f", 1)
        if len(parts) == 2:
            res.append((parts[0], parts[1]))
    return res


def _git_blame_summary(path):
    """取 git blame 的概要：每行 -> (作者, 提交短hash)。只返回作者统计，不返回全量行。"""
    try:
        out = git("blame", "--line-porcelain", "--", path)
    except Exception:
        return {}
    authors = {}
    cur_author = None
    for l in out.splitlines():
        if l.startswith("author "):
            cur_author = l[7:].strip()
        elif l.startswith("\t") and cur_author:
            authors[cur_author] = authors.get(cur_author, 0) + 1
    return authors


def _find_file_by_name(name):
    """根据输入（文件名或部分路径）在 files.json 里找匹配的完整路径。"""
    data = load_files()
    files = [x["path"] for x in data["files"]]
    # 精确匹配
    exact = [p for p in files if p == name or p.endswith("/" + name)]
    if exact:
        return exact[0]
    # 文件名包含
    base = name.split("/")[-1]
    like = [p for p in files if base in p]
    if like:
        return like[0]
    return None


def arch_file(path):
    """生成一个文件的演进故事。path 可以是完整路径或文件名。"""
    full = path if any(p == path for p in [x["path"] for x in load_files()["files"]]) else _find_file_by_name(path)
    if full is None:
        return {"error": "not found"}
    history = _git_file_history(full)
    blame = _git_blame_summary(full)
    head = _file_head(full, max_chars=1200) or "（无法读取，可能是二进制或已删除）"

    hist_txt = "\n".join(f"  {d}  {s}" for d, s in history) if history else "（无历史）"
    blame_txt = ", ".join(f"{a}({n}行)" for a, n in sorted(blame.items(), key=lambda x: -x[1])) if blame else "（无）"

    prompt = (
        f"文件：{full}\n\n"
        f"提交历史（新→旧）：\n{hist_txt}\n\n"
        f"当前行归属（git blame 概要）：{blame_txt}\n\n"
        f"代码内容片段：\n{head}"
    )
    try:
        story = call_llm(prompt, system=ARCH_SYSTEM_PROMPT, max_tokens=800)
    except Exception:
        story = ""

    result = {"path": full, "story": story, "history": history, "blame": blame_txt}
    # 存会话上下文，供后续追问
    with _arch_lock:
        _arch_sessions["default"] = [{"role": "user", "content": prompt},
                                     {"role": "assistant", "content": story}]
    return result


def arch_ask(question):
    """基于之前考古会话上下文追问。"""
    with _arch_lock:
        sess = _arch_sessions.get("default", [])
    if not sess:
        return {"error": "no session"}
    try:
        # 复用 call_llm 但需要多轮 messages —— 直接构造 payload 调网关
        import urllib.request as _ur
        from ai_describe import BASE_URL, API_KEY, MODEL
        payload = {
            "model": MODEL,
            "messages": [{"role": "system", "content": ARCH_SYSTEM_PROMPT}]
                         + sess[-6:]  # 只带最近几轮，控 token
                         + [{"role": "user", "content": question}],
            "max_tokens": 500,
            "temperature": 0.3,
        }
        req = _ur.Request(BASE_URL, data=json.dumps(payload).encode("utf-8"),
                          headers={"Authorization": f"Bearer {API_KEY}",
                                   "Content-Type": "application/json"})
        with _ur.urlopen(req, timeout=90) as resp:
            body = json.loads(resp.read().decode("utf-8"))
        answer = body["choices"][0]["message"]["content"].strip()
    except Exception as e:
        return {"error": f"调用失败: {e}"}
    with _arch_lock:
        _arch_sessions.setdefault("default", []).append({"role": "user", "content": question})
        _arch_sessions["default"].append({"role": "assistant", "content": answer})
    return {"answer": answer}


# ==================== 周期总结（日/周/月/季/年） ====================

SUMMARY_SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 团队代码的周期总结助手。用户给你某个时间周期内团队的 git 提交，"
    "每条提交含：subject（带工单号）、body 里的 Root cause/Solution、以及实际代码 diff。"
    "你要**结合代码 diff** 归纳，而不是只看文件名和次数。"
    "目标：让负责人「一眼看懂这个周期做了哪几个方面的改动」。"
    "请把该周期的改动按主题聚类（如：功能开发 / bug 修复 / 重构 / 性能优化 / 测试与工具链 / 其他）。"
    "保留工单号（ISSUE/ISSUE/ISSUE 等）。语气客观、直接，像给团队负责人看的周报/月报。\n\n"
    "【输出格式 · 严格逐行纯文本，禁止 JSON、禁止 markdown 代码块、禁止任何多余说明】\n"
    "每个主题一个块，块与块之间用**空行**分隔。块内：\n"
    "- 第一行：主题名<TAB>一句话总结<TAB>工单号（多个工单号用半角逗号分隔，没有就留空）\n"
    "- 之后每行：文件路径<TAB>这个文件改了什么（一句人话，无代码）\n\n"
    "例如：\n"
    "EVA 动画修复\t修复后排语音唤醒后前排 EVA 形象未退出的问题\tISSUE-6011,ISSUE-4357\n"
    "app/src/main/java/com/carmaker/launcher/ai/unity/EvaAnimationManager.kt\t后排唤醒时正确拦截前排的说话和聆听动画\n"
    "app/src/main/java/com/carmaker/launcher/ai/unity/InterceptUtil.kt\t补充动画拦截规则\n"
    "\n"
    "版本升级\tCarCockpitAuto 版本号从 1.0.37 升级到 1.0.38\tISSUE-6011\n"
    "app/build.gradle.kts\t更新版本号\n\n"
    "【约束】\n"
    "1. 主题名、总结、文件说明都必须是**纯人类语言**，严禁方法名/类名/变量名、代码片段、diff 原文、参数、赋值语句。\n"
    "2. 主题数量 3~8 个，每个主题列 1~4 个代表文件。\n"
    "3. 只输出上述格式，不要输出任何其它文字。"
)

# 粒度 -> 周期边界计算函数
def _period_bounds(granularity, anchor):
    """根据粒度和一个锚点日期(YYYY-MM-DD)，返回该周期 [start, end) 的日期字符串。

    granularity: day / week / month / quarter / year
    anchor: 该周期内任意一天（用于定位周期边界）
    返回 (start_str, end_str)，格式 YYYY-MM-DD，end 为开区间（含 start 不含 end）。
    """
    from datetime import date, timedelta
    y, m, d = map(int, anchor.split("-"))
    dt = date(y, m, d)
    if granularity == "day":
        start = dt
        end = dt + timedelta(days=1)
    elif granularity == "week":
        start = dt - timedelta(days=dt.weekday())  # 周一为起点
        end = start + timedelta(days=7)
    elif granularity == "month":
        start = date(dt.year, dt.month, 1)
        if dt.month == 12:
            end = date(dt.year + 1, 1, 1)
        else:
            end = date(dt.year, dt.month + 1, 1)
    elif granularity == "quarter":
        q = (dt.month - 1) // 3
        start = date(dt.year, q * 3 + 1, 1)
        m_end = q * 3 + 4
        if m_end > 12:
            end = date(dt.year + 1, 1, 1)
        else:
            end = date(dt.year, m_end, 1)
    elif granularity == "year":
        start = date(dt.year, 1, 1)
        end = date(dt.year + 1, 1, 1)
    else:
        raise ValueError(f"unknown granularity: {granularity}")
    return start.isoformat(), end.isoformat()


def _period_label(granularity, anchor):
    """周期的中文标签，如「2026-10」「2026 年第 3 季度」。"""
    from datetime import date, timedelta
    start, _ = _period_bounds(granularity, anchor)
    y, m, d = map(int, start.split("-"))
    if granularity == "day":
        return f"{y} 年 {m} 月 {d} 日"
    if granularity == "week":
        s = date(y, m, d)
        e = s + timedelta(days=6)
        return f"{s.month} 月 {s.day} 日 ~ {e.month} 月 {e.day} 日"
    if granularity == "month":
        return f"{y} 年 {m} 月"
    if granularity == "quarter":
        return f"{y} 年第 {(m - 1) // 3 + 1} 季度"
    if granularity == "year":
        return f"{y} 年"


def _summarize(commits):
    """把一组提交聚合成统计数字（成员维度 + 工程维度）。"""
    from collections import Counter, defaultdict
    # 成员维度
    members = defaultdict(lambda: {"commits": 0, "add": 0, "del": 0, "files": set(), "modules": Counter()})
    # 工程维度
    files = defaultdict(lambda: {"commits": 0, "add": 0, "del": 0, "authors": set()})
    modules = Counter()
    total_add = total_del = 0

    for c in commits:
        total_add += c["stat"]["add"]
        total_del += c["stat"]["del"]
        m = members[c["author"]]
        m["commits"] += 1
        m["add"] += c["stat"]["add"]
        m["del"] += c["stat"]["del"]
        for f in c["files"]:
            if f.get("binary"):
                continue
            path = f["path"]
            m["files"].add(path)
            top = path.strip("/").split("/", 1)[0] if "/" in path else "其他"
            m["modules"][top] += 1
            modules[top] += 1
            fd = files[path]
            fd["commits"] += 1
            fd["add"] += f.get("add", 0)
            fd["del"] += f.get("del", 0)
            fd["authors"].add(c["author"])

    # 序列化
    member_list = []
    for name, m in sorted(members.items(), key=lambda x: -x[1]["commits"]):
        member_list.append({
            "name": name, "commits": m["commits"], "add": m["add"], "del": m["del"],
            "file_count": len(m["files"]),
            "modules": dict(m["modules"].most_common(5)),
        })
    file_list = []
    for path, fd in sorted(files.items(), key=lambda x: -x[1]["commits"]):
        file_list.append({
            "path": path, "commits": fd["commits"], "add": fd["add"], "del": fd["del"],
            "authors": sorted(fd["authors"]),
        })
    module_list = [{"name": k, "count": v} for k, v in modules.most_common(10)]

    return {
        "total_commits": len(commits),
        "total_add": total_add, "total_del": total_del,
        "members": member_list,
        "files": file_list,
        "modules": module_list,
    }


def _commit_diff(h):
    """实时取单条 commit 的 diff（--unified=1，截断控制体积）。"""
    try:
        diff = git("show", "--format=", "--unified=1", h)
        if len(diff) > 2000:
            diff = diff[:2000] + "\n...[diff 过长，已截断]..."
        return diff
    except Exception:
        return ""


def _commit_pick_text(c):
    """单条提交的语义片段：subject + Root cause/Solution + diff，供归纳喂给 AI。"""
    # 从 body 里抽取 Root cause / Solution 两行（你们提交格式规范）
    lines = (c.get("body") or "").splitlines()
    key = []
    for ln in lines:
        s = ln.strip()
        if s.startswith(("Root cause", "Solution", "Cause", "Problem")):
            key.append(s[:200])
            if len(key) >= 2:
                break
    parts = [f"提交 {c['short']}: {c['subject'].strip()}"]
    if key:
        parts.append("  " + " | ".join(key))
    diff = _commit_diff(c["hash"])
    if diff:
        parts.append("  diff:\n" + diff)
    return "\n".join(parts)


def _parse_themes_text(text):
    """把 LLM 的逐行纯文本输出解析成 themes 结构，并做 schema 校验。

    格式（协议见 SUMMARY_SYSTEM_PROMPT）：
      每个主题一个块，块之间空行分隔。
      块内第一行：主题名<TAB>一句话总结<TAB>工单号(逗号分隔，可空)
      块内其余行：文件路径<TAB>改了什么

    返回 [{"theme", "summary", "points": [{"file", "what"}], "tickets": [...]}]。
    任何一行不合规就跳过该行/该块，绝不把垃圾塞进最终结构；整体解析不出任何主题则返回 []。
    """
    if not text:
        return []
    # 去掉可能包裹的 markdown 代码块围栏
    stripped = text.strip()
    stripped = re.sub(r"^```[a-zA-Z]*\s*", "", stripped)
    stripped = re.sub(r"\s*```$", "", stripped)

    themes = []
    for block in re.split(r"\n\s*\n", stripped):
        lines = [ln for ln in block.strip().splitlines() if ln.strip()]
        if not lines:
            continue
        # 首行：主题名 / 总结 / 工单号
        header = lines[0].split("\t")
        theme_name = (header[0] or "").strip() if header else ""
        summary = (header[1] or "").strip() if len(header) > 1 else ""
        tickets_raw = (header[2] or "").strip() if len(header) > 2 else ""
        if not theme_name:
            continue
        tickets = [t.strip() for t in tickets_raw.replace("，", ",").split(",") if t.strip()]
        # 其余行：文件路径 / 说明
        points = []
        for ln in lines[1:]:
            parts = ln.split("\t", 1)
            path = (parts[0] or "").strip() if parts else ""
            what = (parts[1] or "").strip() if len(parts) > 1 else ""
            if not path:
                continue
            points.append({"file": path, "what": what})
        themes.append({
            "theme": theme_name,
            "summary": summary,
            "points": points,
            "tickets": tickets,
            "commits": [],
        })
    return themes


def _theme_to_commits(themes, in_period):
    """把主题映射到具体提交，返回 [{"theme": 主题名, "hashes": [完整hash...], "files": [路径...]}]。

    组合两个来源：
    1. LLM 在 theme.commits 里报出的 short 哈希（语义最准，但只是代表提交）；
    2. 每个 points[].file 用 git log 反查该文件在周期内的全部提交（尽量全量补齐）。
    """
    short2full = {c["short"]: c["hash"] for c in in_period}
    # 周期内所有合法 hash，供 git log 结果过滤
    period_hashes = {c["hash"] for c in in_period}
    result = []
    for th in themes:
        name = th.get("theme", "")
        files = sorted({p.get("file", "") for p in th.get("points", []) if p.get("file")})
        hashes = []
        # 来源1：LLM 报的 short
        for s in th.get("commits", []):
            full = short2full.get(s) or short2full.get(s.lower())
            if full and full not in hashes:
                hashes.append(full)
        # 来源2：代表文件在周期内的全部提交
        for path in files:
            for h in _file_commit_hashes(path):
                if h in period_hashes and h not in hashes:
                    hashes.append(h)
        result.append({"theme": name, "hashes": hashes, "files": files})
    return result


def _file_commit_hashes(path, n=200):
    """取某文件最近 n 条提交的完整 hash（--follow 追踪重命名）。容错返回空列表。"""
    try:
        out = git("log", "--follow", "--format=%H", f"-{n}", "--", path)
    except Exception:
        return []
    return [l.strip() for l in out.splitlines() if l.strip()]


def _members_by_theme(themes, in_period):
    """由「主题→提交」反推「作者→主题」，生成成员分工矩阵（不依赖 LLM）。

    返回 [{"name": 作者, "focus": [主题名...]}]，focus 按该作者在该主题的提交数降序，只保留有实质贡献的主题。
    """
    theme_commits = _theme_to_commits(themes, in_period)
    # hash -> theme
    hash_theme = {}
    for tc in theme_commits:
        for h in tc["hashes"]:
            hash_theme[h] = tc["theme"]
    # author -> {theme: commits}
    author_themes = {}
    for c in in_period:
        theme = hash_theme.get(c["hash"])
        if not theme:
            continue
        d = author_themes.setdefault(c["author"], {})
        d[theme] = d.get(theme, 0) + 1
    # 每个作者：只保留提交数 >= 2 的主题（过滤偶然命中的），按贡献降序
    result = []
    for author, td in author_themes.items():
        focus = [t for t, n in sorted(td.items(), key=lambda kv: -kv[1]) if n >= 2]
        if not focus:
            focus = [t for t, _ in sorted(td.items(), key=lambda kv: -kv[1])][:1]  # 至少保留一个
        result.append({"name": author, "focus": focus})
    result.sort(key=lambda m: (-len(m["focus"]), m["name"]))
    return result


def build_summary(granularity=None, anchor=None, start=None, end=None):
    """生成某个周期的两类总结：统计数字 + AI 归纳文字（结合代码 diff）。

    两种方式指定周期：
    - granularity + anchor：按粒度切分（如 month + 2026-10-15 → 2026-10 整月）
    - start + end：任意起止日期（含 start，不含 end）
    """
    with open(COMMITS, encoding="utf-8") as f:
        raw = json.load(f)
    commits = raw["commits"]

    if start and end:
        # 任意起止
        label = f"{start} ~ {end}"
    else:
        start, end = _period_bounds(granularity, anchor)
        label = _period_label(granularity, anchor)

    # 过滤：date 是 ISO 字符串，前 10 位是 YYYY-MM-DD
    in_period = [c for c in commits if start <= c["date"][:10] < end]

    stat = _summarize(in_period)

    # AI 归纳（两类总结）。周期缓存：同周期二次打开直接读缓存，不重复调网关。
    member_ai = ""
    project_ai = ""
    if in_period:
        cache_key = f"{start}|{end}"
        cached = _load_summary_cache().get(cache_key, {})
        member_ai = cached.get("member_ai", "")
        project_ai = cached.get("project_ai", "")
        if not (member_ai and project_ai):
            # LLM 只产「工程主题总览」themes；「成员分工矩阵」members 由后端本地计算（见下方），
            # 避免一个 JSON 同时塞 themes+members 在大周期被 max_tokens 截断。
            proj_txt = (
                f"总提交 {stat['total_commits']} 次，增 {stat['total_add']} 删 {stat['total_del']} 行\n"
                "改动最多的模块：" + (", ".join(f"{x['name']}({x['count']}次)" for x in stat['modules'][:8]) or "无")
                + "\n\n以下为该周期代表提交（结合代码 diff）：\n"
                + "\n".join(_commit_pick_text(c) for c in in_period[:20])
            )
            try:
                themes_text = call_llm(
                    f"周期：{label}\n\n工程改动概况（含代码 diff）：\n{proj_txt}\n\n请按协议逐行输出主题总览。",
                    system=SUMMARY_SYSTEM_PROMPT, max_tokens=1800,
                )
                # 解析 + 校验；解析不出任何主题则置空，触发前端「暂无」占位
                themes = _parse_themes_text(themes_text)
                project_ai = json.dumps({"themes": themes}, ensure_ascii=False) if themes else ""
            except Exception:
                project_ai = ""
            _save_summary_cache(cache_key, member_ai, project_ai)

    # 主题 → 提交关联（本地反查，供前端点主题标签定位提交）
    theme_commits = []
    themes = []
    if project_ai:
        try:
            obj = json.loads(project_ai)
            themes = obj.get("themes", [])
        except Exception:
            themes = []
        theme_commits = _theme_to_commits(themes, in_period)

    # 成员分工矩阵：本地由「主题→提交」反推「作者→主题」，不依赖 LLM、不会截断、主题名天然对齐
    members = _members_by_theme(themes, in_period) if themes else []
    if members:
        member_ai = json.dumps({"members": members}, ensure_ascii=False)

    return {
        "granularity": granularity, "anchor": anchor, "label": label,
        "start": start, "end": end,
        "stat": stat,
        "commits": [
            {
                "hash": c["hash"], "short": c["short"],
                "author": c["author"], "subject": c["subject"],
                "date": c["date"], "month": c.get("month", c["date"][:7]),
                "body": c.get("body", ""),
                "files": [{"path": f["path"], "add": f.get("add", 0), "del": f.get("del", 0)} for f in c["files"]],
                "stat": c["stat"],
            }
            for c in in_period
        ],
        "theme_commits": theme_commits,
        "member_ai": member_ai,
        "project_ai": project_ai,
    }


def _load_summary_cache():
    p = os.path.join(DATA, "ai_summaries.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def _save_summary_cache(key, member_ai, project_ai):
    p = os.path.join(DATA, "ai_summaries.json")
    cache = _load_summary_cache()
    cache[key] = {"member_ai": member_ai, "project_ai": project_ai}
    try:
        with open(p, "w", encoding="utf-8") as f:
            json.dump(cache, f, ensure_ascii=False, indent=1)
    except Exception:
        pass
class Handler(BaseHTTPRequestHandler):
    def _send(self, body, ctype="application/json; charset=utf-8", code=200):
        data = body if isinstance(body, bytes) else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            with open(os.path.join(BASE, "index.html"), "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        elif path == "/heatmap":
            with open(os.path.join(BASE, "heatmap.html"), "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        elif path == "/archaeology":
            with open(os.path.join(BASE, "archaeology.html"), "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        elif path == "/summary":
            with open(os.path.join(BASE, "summary.html"), "rb") as f:
                self._send(f.read(), "text/html; charset=utf-8")
        elif path == "/api/summary":
            qs = urlparse(self.path).query
            params = dict(p.split("=", 1) for p in qs.split("&") if "=" in p)
            g = params.get("granularity", "")
            a = params.get("anchor", "")
            s = params.get("start", "")
            e = params.get("end", "")
            if s and e:
                self._send(json.dumps(build_summary(start=s, end=e), ensure_ascii=False))
            elif g and a:
                self._send(json.dumps(build_summary(granularity=g, anchor=a), ensure_ascii=False))
            else:
                self._send(json.dumps({"error": "need start&end or granularity&anchor"}, ensure_ascii=False), code=400)
        elif path == "/api/data":
            self._send(json.dumps(load_merged(), ensure_ascii=False))
        elif path == "/api/files":
            self._send(json.dumps(load_files(), ensure_ascii=False))
        elif path == "/api/models":
            from ai_describe import MODEL as DEFAULT_MODEL
            self._send(json.dumps({"models": MODELS, "default": DEFAULT_MODEL}, ensure_ascii=False))
        elif path == "/api/refresh":
            self._send(json.dumps(refresh(), ensure_ascii=False))
        elif path.startswith("/api/heat/"):
            p = unquote(path.split("/api/heat/", 1)[1].strip())
            self._send(json.dumps(explain_file(p), ensure_ascii=False))
        elif path.startswith("/api/debt/"):
            p = unquote(path.split("/api/debt/", 1)[1].strip())
            want_refresh = "refresh=1" in urlparse(self.path).query
            self._send(json.dumps(debt_file(p, refresh=want_refresh), ensure_ascii=False))
        elif path.startswith("/api/arch/"):
            p = unquote(path.split("/api/arch/", 1)[1].strip())
            self._send(json.dumps(arch_file(p), ensure_ascii=False))
        elif path.startswith("/api/commit/"):
            h = path.split("/api/commit/", 1)[1].strip()
            self._send(json.dumps(commit_detail(h), ensure_ascii=False))
        elif path.startswith("/api/file/commits/"):
            p = unquote(path.split("/api/file/commits/", 1)[1].strip())
            self._send(json.dumps({"path": p, "recent": _file_recent_commits(p, 20)}, ensure_ascii=False))
        else:
            self._send(json.dumps({"error": "not found"}), code=404)

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/api/arch/ask":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                q = json.loads(body).get("question", "")
            except Exception:
                q = body
            self._send(json.dumps(arch_ask(q), ensure_ascii=False))
        elif path == "/api/redescribe":
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length).decode("utf-8")
            try:
                req = json.loads(body)
            except Exception:
                req = {}
            h = req.get("hash", "")
            model = req.get("model", "") or None
            # 从原始数据里找到该提交
            with open(COMMITS, encoding="utf-8") as f:
                raw = json.load(f)
            c = next((x for x in raw["commits"] if x["hash"].startswith(h)), None)
            if c is None:
                self._send(json.dumps({"error": "not found"}), code=404)
                return
            if model and model not in MODELS:
                self._send(json.dumps({"error": f"未知模型 {model}"}), code=400)
                return
            try:
                text = get_or_generate_desc(c["hash"], c, model=model, force=True)
            except Exception as e:
                self._send(json.dumps({"error": f"生成失败：{e}", "hash": c["hash"], "model": model}, ensure_ascii=False), code=500)
                return
            if not text:
                self._send(json.dumps({"error": "模型返回空内容", "hash": c["hash"], "model": model}, ensure_ascii=False), code=500)
                return
            self._send(json.dumps({"hash": c["hash"], "ai_desc": text, "model": model}, ensure_ascii=False))
        else:
            self._send(json.dumps({"error": "not found"}), code=404)

    def log_message(self, *args):
        pass  # 静默日志

if __name__ == "__main__":
    for a in sys.argv[1:]:
        if a == "--port":
            pass
        elif a.isdigit():
            PORT = int(a)
        elif a.startswith("--repo="):
            REPO = a.split("=", 1)[1]
    server = HTTPServer(("0.0.0.0", PORT), Handler)
    print(f"看板已启动: http://localhost:{PORT}  (内网 http://10.43.236.85:{PORT})")
    print(f"仓库: {REPO}")
    server.serve_forever()
