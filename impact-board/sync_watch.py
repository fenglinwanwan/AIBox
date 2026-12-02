#!/usr/bin/env python3
"""同事改动 × 我的改动「撞车」巡检（只做本地：git 分析 + 状态持久化）。

设计要点（每一条都是踩过的坑，改之前先读）：
  1. 我的改动 = REPO 下「我被 detach 的 HEAD 所在提交」∪「origin 上作者属于我的提交」。
     ★坑1：本仓库 main 当前被 detach 在别人的提交上（git rev-parse --abbrev-ref HEAD 返回 "HEAD"），
       所以「当前分支的提交」会误把别人的修复算成我的。只能用 HEAD 提交 sha + origin 上按作者筛。
     ★坑2：git rev-list --since 是「有界」的——止于第一个比 since 还老的提交。
       把窗口起点拨到未来，结果恒为 0，exclude 静默失效。排除集合要用 --since-as-filter。
  2. 同事改动 = 所有分支上「时间窗口内」且「作者不是我、也不在排除表」的提交。
  3. 检测两种撞车：文件级（改同一批文件）+ 签名级（文件头/函数声明/日志 tag 重叠）。
     两者都没有就是「无撞车」，AI 不介入——控制 token 成本。
  4. 状态文件 .sync-state.json：首次运行起 30 天基线；检测到过但已无撞车的分支 7 天后过期，
     避免分支合并/变基后残留的旧窗口每天重复告警。
  5. 「我自己的」判定：git config user.name/email + .config [sync] me_aliases。
"""
import configparser
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import modules as modules_mod  # noqa: E402

BASE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(BASE, ".sync-state.json")
DEFAULT_REPO = "/path/to/CarLauncher"

BASELINE_DAYS = 30          # 首次运行回溯多少天
AUTHOR_VIEW_DAYS = 7        # 「我」在 origin 上的提交看最近几天
REVIEW_CACHE_MAX = 400      # AI 复核结果缓存上限（超出按最早写入淘汰）
PEER_VIEW_DAYS = 10         # 普通分支向后看多少天
WATCH_ALL_DAYS = 30         # 关注分支（.config [sync] watch_branches）向后看多少天
STALE_AFTER_DAYS = 7        # 关注分支检出撞车后，静默多久视为过期清理
MAX_COMMITS_PER_VIEW = 400
MAX_FILES_PER_COMMIT = 60
MAX_SIGNATURES = 6000
MAX_MINE = 60
MAX_PEER_CHANGES = 40       # 同事待合入评审最多比多少个（超出按更新时间取最新的）
NEAR_DAYS = 30              # 「我的提交」只比较最近 N 天的（用户 2026-11-30 确认：30 天内的修复仍可能被后续改动覆盖，值得对齐）

# 泛用签名黑名单：生命周期/框架回调名，撞上只说明都在写 Android，不说明撞车
SIG_STOPWORDS = {
    "start", "stop", "init", "create", "destroy", "release", "apply", "commit", "update",
    "render", "draw", "onCreate", "onDestroy", "onResume", "onPause", "onStart", "onStop",
    "onBind", "onViewAttachedToWindow", "onViewDetachedFromWindow", "onAttachedToWindow",
    "onDetachedFromWindow", "surfaceCreated", "surfaceChanged", "surfaceDestroyed",
    "surfaceReplaced", "getInstance", "toString", "equals", "hashCode", "get", "set", "run",
    "invoke", "onClick", "onLayout", "onMeasure", "onDraw", "onTouch", "onDetach", "onAttach",
    "main", "read", "write", "load", "save", "show", "hide", "refresh", "reset", "clear",
    "add", "remove", "close", "open", "bind", "unbind", "attach", "detach", "handle", "parse",
    "null", "true", "false", "return", "import", "package", "class", "object", "fun", "val",
    "var", "int", "string", "boolean", "void", "public", "private", "protected", "override",
    "new", "this", "super", "if", "else", "for", "while", "try", "catch", "throw", "when",
    "Gson", "TAG", "DEBUG", "TAG_DEBUG", "TAG_ERROR", "TAG_LOG", "LOG_TAG", "TAG_APP",
    "setEnabled", "post", "removeCallbacks", "invalidate", "requestLayout",
}

# 纯资源/配置文件：撞了也没意义，跳过
NOISE_SUFFIX = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".ico", ".ttf", ".otf",
    ".mp3", ".wav", ".ogg", ".mp4", ".json", ".xml", ".gradle", ".pro", ".properties",
    ".md", ".txt", ".gitignore",
)

_FUNC_RE = re.compile(
    r"^\s*(?:override\s+|open\s+|private\s+|public\s+|protected\s+|internal\s+|inline\s+|suspend\s+|abstract\s+)*"
    r"(?:fun|void|int|boolean|String|var|val|static)\s+([A-Za-z_][\w]*)"
)
_TAG_RE = re.compile(r'TAG\s*=\s*"([^"]+)"')
_LOG_RE = re.compile(r'Log\.[dvewi]\(\s*"([A-Za-z][\w./_-]{2,})"')


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
def load_cfg():
    cfg = configparser.ConfigParser()
    cfg.read(os.path.join(BASE, ".config"), encoding="utf-8")
    repo = cfg.get("repo", "path", fallback="").strip() or DEFAULT_REPO
    watch = []
    if cfg.has_section("sync"):
        for x in re.split(r"[,，\s]+", cfg.get("sync", "watch_branches", fallback="")):
            x = x.strip()
            if x:
                watch.append(x)
    me = set()
    if cfg.has_section("sync"):
        for k, v in cfg.items("sync"):
            if k.startswith("me_alias"):
                for x in re.split(r"[,，\s]+", v):
                    if x.strip():
                        me.add(x.strip().lower())
    return cfg, repo, me, watch


def git(repo, *args, timeout=180):
    try:
        p = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, timeout=timeout)
        return p.stdout
    except Exception:
        return ""


# ---------------------------------------------------------------------------
# 身份
# ---------------------------------------------------------------------------
def identities(repo, aliases):
    """我 = git config 的 name/email + .config 别名。返回 {小写标识}。"""
    me = set(aliases)
    for key in ("user.name", "user.email"):
        v = git(repo, "config", key).strip().lower()
        if v:
            me.add(v)
    return me


def is_me(name, email, me):
    n = (name or "").strip().lower()
    e = (email or "").strip().lower()
    if n and n in me:
        return True
    if e and e in me:
        return True
    # email 本地部分（<git-username>@deploy-user.com -> <git-username>）也认
    if e and e.split("@")[0] in me:
        return True
    return False


# ---------------------------------------------------------------------------
# 读提交
# ---------------------------------------------------------------------------
def _parse_body(msg):
    out = {"root_cause": "", "solution": "", "test_suggest": ""}
    for line in msg.splitlines():
        s = line.strip()
        low = s.lower()
        if low.startswith("root cause"):
            out["root_cause"] = s.split(":", 1)[-1].strip()
        elif low.startswith("solution"):
            out["solution"] = s.split(":", 1)[-1].strip()
        elif low.startswith("test suggest"):
            out["test_suggest"] = s.split(":", 1)[-1].strip()
        if all(out.values()):
            break
    return out


def commit_meta(repo, sha):
    """单个提交的元数据（author/committer 都取，用于判重与去重）。"""
    raw = git(repo, "show", "-s", "--format=%H%x00%P%x00%an%x00%ae%x00%cn%x00%ce%x00%ct%x00%s%x00%B", sha)
    parts = raw.split("\x00")
    if len(parts) < 9:
        return None
    return {
        "hash": parts[0].strip(),
        "parents": parts[1].split(),
        "author": parts[2].strip(),
        "author_email": parts[3].strip(),
        "committer": parts[4].strip(),
        "committer_email": parts[5].strip(),
        "ct": int(parts[6].strip() or 0),
        "subject": parts[7].strip(),
        "msg": parts[8],
    }


def changed_files(repo, sha, parents):
    """改动文件（不含删除的），过滤噪声文件。merge 提交取第一个 parent 的差异。"""
    if len(parents) > 1:
        diff = git(repo, "diff", "--name-only", "--diff-filter=ACMR", parents[0], sha)
    else:
        diff = git(repo, "show", "--name-only", "--diff-filter=ACMR", "--format=", sha)
    files = []
    for line in diff.splitlines():
        p = line.strip()
        if not p or p.lower().endswith(NOISE_SUFFIX):
            continue
        files.append(p)
        if len(files) >= MAX_FILES_PER_COMMIT:
            break
    return files


_LOG_TAG_RE = re.compile(r'Log\.[dvewi]\(\s*"([^"]{3,40})"')


def is_sig_noise(sig):
    """签名噪声过滤：绝对路径、onedrive/gradle/引擎内部路径这类不算「实现点」；
    生命周期/框架回调名（onCreate、surfaceCreated…）同样不算——撞上它们只说明都在写 Android。"""
    t = sig[3:] if sig.startswith(("fn:", "tag:")) else sig
    if t.lower() in {x.lower() for x in SIG_STOPWORDS}:
        return True
    if len(t) < 5:
        return True
    if re.fullmatch(r"[A-Za-z]:[\\/].*", t) or "/" in t and (":" in t or "\\" in t):
        return True
    low = t.lower()
    return any(x in low for x in ("onedrive", "\.gradle", "/users/", "c:\\", "appdata"))


def signatures(repo, sha, parents, files):
    """文件签名：文件头/函数声明/日志 tag，用于「改的是不是同一个东西」。"""
    if len(parents) > 1:
        patch = git(repo, "diff", "--unified=0", parents[0], sha, "--", *files)
    else:
        patch = git(repo, "show", "--unified=0", "--format=", sha, "--", *files)
    out = set()
    cur = None
    for line in patch.splitlines():
        if line.startswith("+++ b/"):
            cur = line[6:].strip()
            continue
        if not cur or not line.startswith("+") or line.startswith("+++"):
            continue
        body = line[1:]
        m = _FUNC_RE.match(body)
        if m and len(m.group(1)) >= 4:
            out.add(f"fn:{m.group(1)}")
        for rx in (_TAG_RE, _LOG_RE):
            for t in rx.findall(body):
                out.add(f"tag:{t}")
        if len(out) >= MAX_SIGNATURES:
            return out
    return out


# ---------------------------------------------------------------------------
# 状态
# ---------------------------------------------------------------------------
def load_state():
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2, sort_keys=True)
    os.replace(tmp, STATE_PATH)


def _iso(ts):
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------
def run(dry_run=False, quiet=False, force=False):
    now = int(dt.datetime.now().timestamp())
    _cfg, repo, aliases, watch_branches = load_cfg()
    if not os.path.isdir(os.path.join(repo, ".git")) and not os.path.exists(os.path.join(repo, ".git")):
        print(f"[sync_watch] 仓库不可达: {repo}", file=sys.stderr)
        return {"error": f"仓库不可达: {repo}"}
    git(repo, "fetch", "--all", "--prune", timeout=240)   # 失败也无妨，用本地已有的 refs

    state = load_state()
    first_run = not state
    if first_run:
        baseline = now - BASELINE_DAYS * 86400
        state = {
            "baseline_ts": baseline,
            "last_run_ts": now,
            "branches": {},          # 分支 -> {since_ts, last_hit_ts}
            "known_peers": {},       # sha -> {作者: key}  已分析过且结果
            "findings": [],          # 历次检出（留档，7 天滚）
            "last_report": None,
        }

    me = identities(repo, aliases)

    # ---- 1. 我的提交 -------------------------------------------------
    # 三条来源：a) 当前 HEAD 的提交（无论作者，保证「我此刻在改的东西」一定参与比较）；
    #          b) 所有分支上作者=我的提交（不限天数，git 的 --author 无界）；
    #          c) committer=我 的提交。
    # ★ 不能用「当前分支的 tip」判断 b：本仓库 main 曾被 detach 到别人的提交上，
    #   只有 git rev-parse HEAD 拿到的那一个提交能确认为「我所在的位置」。
    mine = {}
    mine_floor = now - NEAR_DAYS * 86400

    def add_mine(sha, view):
        if sha in mine:
            return
        c = commit_meta(repo, sha)
        if not c:
            return
        # 太老的「我的提交」不参与比较：它们早已合入，同事不可能还在跟它们撞车
        if c["ct"] < mine_floor and view != "当前HEAD":
            return
        c["view"] = view
        mine[sha] = c

    head_sha = git(repo, "rev-parse", "HEAD").strip()
    head_author_note = ""
    if head_sha:
        hc = commit_meta(repo, head_sha) or {}
        head_is_me = is_me(hc.get("author", ""), hc.get("author_email", ""), me) or \
                     is_me(hc.get("committer", ""), hc.get("committer_email", ""), me)
        # 工作区是否有未提交改动（有 = 我确实在 HEAD 基础上改，HEAD 算"我的位置"）
        dirty = bool(git(repo, "status", "--porcelain").strip())
        # ★ 修复（2026-12-01）：原来无条件把「当前 HEAD」当成我的提交，导致
        #   本地仓库 detach 到同事的提交上（如 git checkout 2f5bc7f7 看别人代码）时，
        #   把同事的提交误认成我的。现在只有两种情况才算：
        #   1) HEAD 作者/committer 是我；2) 工作区有未提交改动（我确实在这上面改）。
        if head_is_me or dirty:
            add_mine(head_sha, "当前HEAD")
        else:
            head_author_note = (f"当前 HEAD {head_sha[:8]} 是 {hc.get('author','?')} 的提交"
                                f"（工作区干净，视为仅查看同事代码，不纳入我的改动）")

    # git log --author 只接受一个正则，这里用合并正则匹配任意一个身份
    pat = "|".join(re.escape(x) for x in sorted(me)) or "^$"
    # ★ 实测坑：这台机器上的 git 对 --author 的「或」(|) 和「转义点」都不认，
    #   --author='shiyu\.yang|internal' 返回空（不报错，静默漏掉）。
    #   所以每个身份单独查一次，发「最长的一段」当模式，再用 is_me 精确判。
    raw_hashes = []
    for ident in sorted(me):
        needle = ident.split("@")[0]
        if len(needle) < 3:
            continue
        out = git(repo, "log", "--all", "-i", f"--author={needle}", "--format=%H",
                  "-n", str(MAX_COMMITS_PER_VIEW * 3))
        raw_hashes.extend(x.strip() for x in out.splitlines() if x.strip())
    for h in dict.fromkeys(raw_hashes):
        c = commit_meta(repo, h)
        if not c:
            continue
        if is_me(c["author"], c["author_email"], me):
            add_mine(h, "作者=我")
        elif is_me(c["committer"], c["committer_email"], me):
            add_mine(h, "committer=我")

    # ---- 2. 逐分支算同事窗口 -----------------------------------------
    branches = {}
    branches_raw = git(repo, "for-each-ref", "--format=%(refname)%00%(committerdate:unix)", "refs/heads", "refs/remotes")
    for line in branches_raw.splitlines():
        if "\x00" not in line:
            continue
        ref, ts = line.split("\x00", 1)
        ref = ref.strip()
        if ref.endswith("/HEAD") or ref in ("refs/remotes/origin/HEAD", "origin/HEAD", "HEAD"):
            continue
        # 只保留 origin 上的分支 + 本地非纯跟踪镜像的分支
        short = ref.replace("refs/remotes/", "").replace("refs/heads/", "local:")
        try:
            bts = int(ts.strip() or 0)
        except Exception:
            bts = 0
        branches[short] = {"ref": ref, "tip_ts": bts}

    baseline = state["baseline_ts"]
    peer_map = {}      # sha -> {peer commit, 关联我的分支}
    for short, info in branches.items():
        st = state["branches"].setdefault(short, {"since_ts": baseline, "last_hit_ts": 0})
        st["last_run_ts"] = now
        is_watch = short in watch_branches or short.replace("local:", "") in watch_branches \
            or ("origin/" + short) in watch_branches
        if is_watch:
            # 关注分支：长期盯着最近 WATCH_ALL_DAYS 天；检出过且静默 STALE_AFTER_DAYS 天才收窄窗口
            if st.get("last_hit_ts") and now - st["last_hit_ts"] > STALE_AFTER_DAYS * 86400:
                st["since_ts"] = max(st.get("since_ts", 0), now - PEER_VIEW_DAYS * 86400)
                st["last_hit_ts"] = 0
            view_since = max(st.get("since_ts", baseline), now - WATCH_ALL_DAYS * 86400)
        else:
            # 普通分支：只看最近 PEER_VIEW_DAYS 天，不做 stale 清理（-n 有界，成本可控）
            view_since = now - PEER_VIEW_DAYS * 86400
        if first_run and not is_watch:
            view_since = baseline
        # since 必须严格晚于上次运行，否则 git 的 revision 缓存可能复用同一遍历
        view_since = view_since + 1 if view_since <= now else view_since
        info["is_watch"] = is_watch
        log = git(repo, "log", info["ref"], f"--since-as-filter={view_since}", "-n", str(MAX_COMMITS_PER_VIEW),
                  "--format=%H")
        for h in [x.strip() for x in log.splitlines() if x.strip()]:
            c = commit_meta(repo, h)
            if not c or is_me(c["author"], c["author_email"], me) or is_me(c["committer"], c["committer_email"], me):
                continue
            if h in mine:
                continue
            peer_map.setdefault(h, c)
            c.setdefault("branches", set()).add(short)

    # ---- 2.5 Gerrit 远程评审（同事「还没合入」的改动）-----------------
    # 价值：local git 里看不到的改动（评审里、尚未 merge），是能最早对齐的时机。
    # 只比「我的提交 ↔ 同事的 open change」和「我的 open change ↔ 同事的 open change」。
    gerrit_changes = []
    try:
        # ★ cron 里是 `python3 -I sync_watch.py`：-I 不把脚本目录加进 sys.path，
        #   所以模块级 import 能成（本文件顶部已 sys.path.insert），但函数内 import 也行；
        #   所以函数内的 import 也可能失败：先显式把 BASE 插进 sys.path 再 import。
        if BASE not in sys.path:
            sys.path.insert(0, BASE)
        import gerrit as gerrit_mod
        if gerrit_mod.enabled():
            want = set()
            if _cfg.has_section("gerrit"):
                for b in re.split(r"[,，\s]+", _cfg.get("gerrit", "branches", fallback="")):
                    if b.strip():
                        want.add(b.strip())
            all_ch = gerrit_mod.open_changes()
            # 按更新时间倒序，先比最新的
            all_ch.sort(key=lambda c: c.get("updated") or "", reverse=True)
            for c in all_ch:
                is_mine = is_me(c["owner"], c["owner_username"], me) or is_me(c["owner"], c["owner_email"], me)
                c["is_me"] = is_mine
                if want and c.get("branch") not in want:
                    # 我自己的 open change 不受分支过滤（永远纳入「我的改动」）
                    if not is_mine:
                        continue
                gerrit_changes.append(c)
    except Exception as e:
        print(f"[gerrit] 拉取评审失败：{e}", file=sys.stderr)

    my_changes = [c for c in gerrit_changes if c.get("is_me")]
    peer_changes = [c for c in gerrit_changes if not c.get("is_me")][:MAX_PEER_CHANGES]

    # ---- 3. 撞车判定 -------------------------------------------------
    def sig_of(c):
        if "__sig" not in c:
            c["__files"] = changed_files(repo, c["hash"], c["parents"])
            c["__sig"] = signatures(repo, c["hash"], c["parents"], c["__files"])
        return c["__sig"], c["__files"]

    def ranges_of(c):
        """{文件: [(start,end)]}，用于「改到同一段代码」的像素级判定。"""
        if "__ranges" not in c:
            parents = c.get("parents") or []
            if len(parents) > 1:
                patch = git(repo, "diff", "--unified=3", parents[0], c["hash"])
            else:
                patch = git(repo, "show", "--unified=3", "--format=", c["hash"])
            c["__ranges"] = modules_mod.file_line_ranges(patch) if patch else {}
        return c["__ranges"]

    # 撞车集合命中过的分支 → 标记 last_hit
    collisions = []
    analyzed = state.setdefault("known_peers", {})

    def merged_in_origin(sha):
        """判断本地提交是否已合入到 origin 远程分支（含 = 已合入）。"""
        if not sha:
            return False
        refs = git(repo, "for-each-ref", "--contains", sha, "--format=%(refname)",
                   "refs/remotes/origin")
        return bool([r for r in refs.splitlines() if r.strip()])

    # 「已合入本地提交 → 变更号」缓存：已合入的 commit 用 +/<SHA> 点开会 404，
    # 必须用 +/<变更号>。这里对碰撞涉及的已合入 SHA 批量查一次 Gerrit。
    change_no_cache = {}
    def change_number_for(sha):
        if sha in change_no_cache:
            return change_no_cache[sha]
        try:
            import gerrit as gerrit_mod
            n = gerrit_mod.change_number_for_sha(sha) if gerrit_mod.enabled() else None
        except Exception:
            n = None
        change_no_cache[sha] = n
        return n

    def judge(p_sig, p_files, m_sig, m_files):
        """两条改动的撞车判定。返回 (level, kind, score, common_files, common_sig)。"""
        common_files = sorted(set(p_files) & set(m_files))
        common_sig = sorted({t[3:] for t in (p_sig & m_sig) if not is_sig_noise(t)})
        if not common_files and not common_sig:
            return None
        # 方向一致性：同一文件里「一起变的东西」比「碰巧都改了文件」更可能是冲撞。
        # 由低到高：只同文件(1) < 同文件+同签名(2)
        level = 2 if common_sig else 1
        kind = "同文件+同实现点" if common_sig else "同文件"
        # 同一处「共同签名」才是真撞车信号；仅是同一文件被改（技术债热点常见）
        # 只能算弱信号，单靠它会把 ExpandableCardHostView 这种热点刷屏。
        score = len(common_sig) * 3 + len(common_files)
        return level, kind, score, common_files, common_sig

    for h, peer in peer_map.items():
        for mh, my in mine.items():
            p_sig, p_files = sig_of(peer)
            m_sig, m_files = sig_of(my)
            j = judge(p_sig, p_files, m_sig, m_files)
            if not j:
                continue
            level, kind, score, common_files, common_sig = j
            # 像素级：两人改到的行区间是否重叠（= 真的碰了同一段代码，最容易互相覆盖）
            pr, mr = ranges_of(peer), ranges_of(my)
            overlap_files = []
            if common_files:
                for f in common_files:
                    if f in pr and f in mr and modules_mod.ranges_overlap(pr[f], mr[f]):
                        overlap_files.append(f)
                if overlap_files:
                    # 行区间重叠是最强的撞车信号：直接定级 L2 并加权
                    level = 3
                    kind = "同文件+同段代码"
                    score = score + 10 * len(overlap_files)
            # 关联到「我的」哪个分支/视图
            my_branches = sorted(set(git(repo, "for-each-ref", "--contains", mh, "--format=%(refname:short)", "refs/heads", "refs/remotes/origin").split()) & set(branches.keys()))
            collisions.append({
                "score": score,
                "level": level,
                "kind": kind,
                "source": "local",
                "common_files": common_files,
                "common_sig": common_sig,
                "overlap_files": overlap_files,
                "peer": {k: peer[k] for k in ("hash", "subject", "author", "ct")},
                "peer_merged": merged_in_origin(h),
                "peer_change_no": (change_number_for(h) if merged_in_origin(h) else None),
                "peer_branches": sorted(peer.get("branches") or []),
                "mine": {k: my[k] for k in ("hash", "subject", "ct", "view")},
                "mine_merged": merged_in_origin(mh),
                "mine_change_no": (change_number_for(mh) if merged_in_origin(mh) else None),
                "mine_meta": {"root_cause": _parse_body(my["msg"])["root_cause"], "solution": _parse_body(my["msg"])["solution"]},
                "mine_branches": my_branches,
                "key": h[:10] + "~" + mh[:10],
            })
            ledger = state.setdefault("ledger", {})
            ledger_key = h + "~" + mh
            if ledger_key not in ledger:
                ledger[ledger_key] = {"first_seen": now, "peer": h, "mine": mh,
                                      "author": peer["author"], "level": level,
                                      "files": common_files[:5], "sig": common_sig[:8]}

            analyzed.setdefault(h, {"author": peer["author"], "first_seen": now})
            for b in peer.get("branches") or []:
                st = state["branches"].setdefault(b, {})
                st["last_hit_ts"] = now

    # ---- 3.5 Gerrit 远程评审撞车（两类） ------------------------------
    # 价值：评审里的改动还没合入，本地 git 里看不到；这里能提前几天发现「两个人正在改同一处」。
    # 只比文件/关键词（评审没有落地 diff，取服务器算好的文件清单）。
    def _ch_sigs(files):
        """评审没法拉 diff，用「文件 + 文件名主干」当签名，靠 AI 在评审 diff 上细判。"""
        out = set()
        for f in files:
            stem = f.rsplit("/", 1)[-1].rsplit(".", 1)[0]
            if stem and not is_sig_noise("fn:" + stem):
                out.add("fn:" + stem)
        return out

    gerrit_pairs = 0

    def _record_gerrit(p_sig, p_files, m_sig, m_files, peer_ch, mine_info, src_note):
        nonlocal gerrit_pairs
        j = judge(p_sig, p_files, m_sig, m_files)
        if not j:
            return
        level, kind, score, common_files, common_sig = j
        # 关键词只有「文件名主干」，权重打折，避免和真实函数级命中同分
        score = score // 2
        collisions.append({
            "score": score,
            "level": level,
            "kind": kind,
            "source": "gerrit",
            "common_files": common_files,
            "common_sig": common_sig,
            "peer": {
                "hash": f"chg{peer_ch['number']}",
                "subject": peer_ch["subject"],
                "author": peer_ch["owner"],
                "ct": gerrit_mod._ts(peer_ch.get("updated")),
            },
            "peer_branches": [peer_ch.get("branch") or ""],
            "peer_gerrit": {"number": peer_ch["number"], "url": peer_ch["url"],
                            "unresolved": peer_ch.get("unresolved", 0),
                            "wip": peer_ch.get("wip"),
                            "status": peer_ch.get("status") or ""},
            # Gerrit 评审的合入语义：status=MERGED 才是已合入；open 的都是未合入
            "peer_merged": (peer_ch.get("status") or "").upper() == "MERGED",
            "mine": mine_info,
            "mine_meta": {},
            "mine_branches": [],
            "note": src_note,
            "key": "g" + str(peer_ch["number"]) + "~" + str(mine_info["hash"])[:10],
        })
        gerrit_pairs += 1

    # (a) 我的「已提交」改动 × 同事的待合入评审
    for pc in peer_changes:
        p_files = list(pc["files"].keys())
        p_sig = _ch_sigs(p_files)
        for mh, my in mine.items():
            m_sig, m_files = sig_of(my)
            _record_gerrit(p_sig, p_files, m_sig, m_files, pc,
                           {"hash": mh, "subject": my["subject"], "ct": my["ct"], "view": my["view"]},
                           "我已合入/已提交 × 同事待合入评审")

    # (b) 我的待合入评审 × 同事的待合入评审（两边都还没合，最容易互相覆盖）
    for mc in my_changes:
        m_files = list(mc["files"].keys())
        m_sig = _ch_sigs(m_files)
        for pc in peer_changes:
            if pc["number"] == mc["number"]:
                continue
            p_files = list(pc["files"].keys())
            p_sig = _ch_sigs(p_files)
            _record_gerrit(p_sig, p_files, m_sig, m_files, pc,
                           {"hash": f"my{mc['number']}", "subject": mc["subject"],
                            "ct": gerrit_mod._ts(mc.get("updated")), "view": "我的待合入评审"},
                           "双方评审都未合入")
            # 把自己的评审信息挂上去，供报告展示
            if collisions and collisions[-1]["mine"]["hash"].startswith("my"):
                collisions[-1]["mine_gerrit"] = {"number": mc["number"], "url": mc["url"],
                                                "status": mc.get("status") or ""}

    collisions.sort(key=lambda x: (-x["level"], -x["score"]))

    # 长期存在的撞车（如两周前同事分支还停在旧版本）不重复打扰：
    # 同一对 (同事, 我) 只要告警过一次，就不再进后续报告（但保留在台账里可查）。
    # 抑制键 = 我的修复内容（主题 + 共同实现点）。
    # ★ 一个「我的提交」会被 git log --all 推演出多个 hash（apply/lerp 双提交、各分支 squash），
    #   主题和内容都一样，只按 hash 记会导致同一件事反复告警。改用「内容键」后只报一次。
    def _my_key(c):
        if c.get("source") == "gerrit":
            # 评审条目：我的评审号 + 同事作者 + 共同文件（评审没合并前反复扫到，但只报一次）
            myn = (c.get("mine_gerrit") or {}).get("number") or c["mine"]["hash"]
            return ("G" + str(myn) + "~" + c["peer"]["author"] + "~" + ",".join(
                f.rsplit("/", 1)[-1] for f in c["common_files"][:3]))
        subj = re.sub(r"\s+", " ", c["mine"]["subject"])[:80]
        return subj + " || " + ",".join(c["common_sig"][:4]) + "|" + ",".join(
            f.rsplit("/", 1)[-1] for f in c["common_files"][:2])

    before = len(collisions)
    ledger = state.get("ledger", {})
    collisions = [c for c in collisions if force or not ledger.get("K:" + _my_key(c), {}).get("reported_ts")]
    suppressed = before - len(collisions)
    if suppressed:
        print(f"[巡检] 已告警过 {suppressed} 处，本轮不重复推送", file=sys.stderr)
    # 台账：本轮未再出现、且超过 30 天的条目清掉（保持文件不无限增长）
    live = {c["peer"]["hash"] + "~" + c["mine"]["hash"] for c in collisions}
    state["ledger"] = {
        k: v for k, v in state.get("ledger", {}).items()
        if k in live or v.get("reported_ts") or now - v.get("first_seen", now) < 30 * 86400
    }

    # ---- 3.8 AI 复核（一次调用裁掉噪声，再挑组内最强的一条做深判）--------
    # 为什么放在内核：报告层只展示「确认真撞车」的，虚假告警进不到飞书群。
    # 成本控制：按「我的修复」分组，每组只调 1 次、整组一起判，不再是每条一次。
    # 只同文件、没有任何共同实现点（L1）的，直接丢掉：AILauncher 里这几个文件人人都在改，
    # 单靠「同文件」判撞车会造成大量误报（实测 AI 复核也判不掉，因为证据本身就弱）。
    l1 = [c for c in collisions if c["level"] == 1]
    if l1:
        print(f"[巡检] 丢弃 {len(l1)} 条「仅同文件」弱信号（无共同实现点）", file=sys.stderr)
    collisions = [c for c in collisions if c["level"] >= 2]
    if collisions and os.environ.get("SYNC_NO_REVIEW") != "1":
        try:
            collisions = _ai_review(collisions, repo, _cfg, now, ledger, state)
        except Exception as e:
            print(f"[AI 复核失败，按规则结果继续] {e}", file=sys.stderr)

    # 复核缓存上限（超出淘汰最早的；dict 保持插入序）
    rc = state.get("review_cache")
    if isinstance(rc, dict) and len(rc) > REVIEW_CACHE_MAX:
        for k in list(rc.keys())[: len(rc) - REVIEW_CACHE_MAX]:
            rc.pop(k, None)

    # 记最后一次运行时间（下次增量起点）
    state["last_run_ts"] = now

    # 同一「我的分支视图」内部去重：同事对同一处可能推了多个 hash（apply/lerp 双提交），
    # 也避免「我的同一处改动」在多个分支上重复告警。每视图保留分数最高的一条。
    collisions = _dedupe_by_branch(collisions)
    collisions.sort(key=lambda x: (0 if x.get("source") == "gerrit" else 1, -x["level"], -x["score"]))
    # 只同文件 = 弱信号：单次允许若干条；有共同关键词 = 强信号，全部保留。
    # 只同文件的条目如果超过 OTHER_CAP 条，就砍掉多余的，避免一次推 20 条把人淹了。
    OTHER_CAP = 6
    same_file_only = [c for c in collisions if c["level"] == 1]
    others = [c for c in collisions if c["level"] != 1]
    collisions = others + same_file_only[:OTHER_CAP]
    collisions.sort(key=lambda x: (-x["level"], -x["score"]))

    # ---- 4. 同事新提交摘要（无撞车时「同事动态」纯列表用，不调 AI）-------
    peers = []
    _seen = set()
    for h, pc in sorted(peer_map.items(), key=lambda kv: -kv[1]["ct"]):
        k = re.sub(r"\s+", " ", pc["subject"])[:60] + "~" + pc["author"]
        if k in _seen:
            continue
        _seen.add(k)
        peers.append({"hash": h[:10], "subject": pc["subject"], "author": pc["author"],
                      "ct": pc["ct"], "branches": sorted(pc.get("branches") or [])})
        if len(peers) >= 40:
            break
    gerrit_peers = [{"number": c["number"], "subject": c["subject"], "owner": c["owner"],
                     "url": c["url"], "branch": c.get("branch") or "", "wip": c.get("wip")}
                    for c in peer_changes[:15]]

    finding = {
        "run_at": now,
        "window": {
            "mine": f"当前 HEAD + 全部分支上作者/committer 是我、且最近 {NEAR_DAYS} 天的提交",
            "peer": "各分支自上次巡检以来的新提交（首轮回溯 %d 天）" % BASELINE_DAYS,
            "mine_count": len(mine),
            "head_note": head_author_note,
            "peer_count": len(peer_map),
        },
        "collisions": collisions[:20],
        "suppressed": suppressed,
        "peers": peers,
        "gerrit": {
            "enabled": bool(gerrit_changes),
            "open_total": len(gerrit_changes),
            "mine": len(my_changes),
            "peer": len(peer_changes),
            "pairs": gerrit_pairs,
            "peer_list": gerrit_peers,
        },
    }
    if not dry_run:
        state.setdefault("findings", []).insert(0, {"ct": now, "count": len(collisions)})
        state["findings"] = state["findings"][:50]
        state["last_report"] = finding
        save_state(state)
    return finding


def _dedupe_by_branch(collisions):
    """按「查看视角」去重：每个 我的分支/随动视图 只留最高分的一条。

    视角 = 我的提交所在分支里优先级最高的那个（origin/main > local:main > origin/main_yt > 其它）。
    同一视角内再按（同事作者, 共同文件）去重，防止同一作者反复推同文件产生大量重复条目。
    """
    priority = ["origin/main", "local:main", "origin/main_yt"]

    def view_of(c):
        if c.get("mine_gerrit"):
            return "我的评审#" + str(c["mine_gerrit"].get("number"))
        bs = c.get("mine_branches") or ["(单条)"]
        for p in priority:
            if p in bs:
                return p
        return sorted(bs)[0]

    def _content_key(c):
        """「我的改动」的内容指纹：同一处修复被推导成多个 hash 时，内容键相同。"""
        if c.get("source") == "gerrit":
            mg = c.get("mine_gerrit") or {}
            return "G" + str(mg.get("number") or c["mine"]["hash"])
        subj = re.sub(r"\s+", " ", c["mine"]["subject"])[:60]
        return subj + "|" + ",".join(f.rsplit("/", 1)[-1] for f in c["common_files"][:2])

    best = {}
    for c in collisions:
        v = view_of(c)
        c["_view"] = v
        # 视图只用于展示；去重键用「我的内容」，让同一修复的多个分支/hash 收敛成一条
        k_inner = (c["peer"]["author"], _content_key(c))
        if k_inner not in best:
            c["_also_views"] = [v]
            best[k_inner] = c
        else:
            cur = best[k_inner]
            cur.setdefault("_also_views", [cur["_view"]]).append(v)
            if c["score"] > cur["score"]:
                c["_also_views"] = sorted(set(cur.get("_also_views", []) + [v]))
                best[k_inner] = c
    return sorted(best.values(), key=lambda x: (-x["level"], -x["score"]))


def _dedupe(collisions):
    """同一对（我的提交, 同事改动内容）只保留一条。

    现象：同事对同一处改动可能推了多个提交（apply 补丁、lerp 调整各一个），
    内容一致只是 hash 不同。这里按 (我的 hash, 共同文件, 共同签名) 去重，保留分数最高的。
    """
    seen = {}
    for c in collisions:
        k = hashlib.md5(
            (c["mine"]["hash"] + "|" + ",".join(c["common_files"]) + "|" + ",".join(c["common_sig"])).encode()
        ).hexdigest()
        if k not in seen or c["score"] > seen[k]["score"]:
            seen[k] = c
    return sorted(seen.values(), key=lambda x: -x["score"])


REVIEW_SYSTEM_PROMPT = """你是车机（车载桌面系统 / AI 桌面）团队的代码冲突评审专家。
下面列出「我（杨诗羽）的一处修复」与「若干同事的改动」，它们都改到了同一批文件。
请逐个判断每条是否真的会和我的修复冲突。

只输出 JSON 数组，每个元素对应一条输入，格式：
[{"idx": 1, "real": true/false, "kind": "同一根因/各自修不同bug但踩同一处代码/只是改了同一文件/无关",
  "risk": "高|中|低", "why": "一句话依据，必须点名具体文件或函数/字段"}]

判定原则：
- 只有确实碰到同一个函数/字段/渲染逻辑，或改到同一段行，才 real=true。
- 只是同一个文件里相隔很远的地方，判 real=false、risk=低。
- 一方删掉/重写了另一方刚加的方法，risk=高。
- 证据不足就 real=false 并说明「证据不足」，不要编。"""


def _ai_review(collisions, repo, cfg, now, ledger, state_cache=None):
    """按「我的修复」分组，每组一次 LLM 调用判定真伪；返回过滤+定级后的列表。"""
    if BASE not in sys.path:
        sys.path.insert(0, BASE)
    import llm, gerrit as gerrit_mod  # noqa: E401

    def _brief_datasrc(c):
        """给 AI 看的最小证据：评审类的拉评审 message + diff 摘要，本地类的用提交信息。"""
        pg = c.get("peer_gerrit") or {}
        if pg:
            try:
                txt = gerrit_mod._get_raw(f"/a/changes/{pg['number']}/revisions/current/patch")[:1800]
                return txt.replace("\n", " ")[:900]
            except Exception:
                return "（评审内容拉取失败）"
        return (c.get("mine_meta", {}) or {}).get("solution", "")[:80]
    groups = {}
    for c in collisions:
        g = re.sub(r"\s+", " ", c["mine"]["subject"])[:60]
        groups.setdefault(g, []).append(c)

    kept = []
    cache = state_cache.setdefault("review_cache", {}) if isinstance(state_cache, dict) else {}
    for gname, items in groups.items():
        # 组内最多送 6 条，按分数取前 6
        items = sorted(items, key=lambda x: (-x["level"], -x["score"]))[:6]
        # 命中去重缓存：同一内容不再调模型（复核对确定性结果很稳定，缓存足够）
        _pending = []
        for c in items:
            ck = re.sub(r"\s+", " ", c["mine"]["subject"])[:60] + "||" + (
                str((c.get("peer_gerrit") or {}).get("number")) if c.get("source") == "gerrit"
                else re.sub(r"\s+", " ", c["peer"]["subject"])[:60])
            hit = cache.get(ck)
            if hit is not None:
                c["review"] = hit
                if hit.get("real") is not False:
                    kept.append(c)
            else:
                _pending.append((c, ck))
        if not _pending:
            print(f"[AI 复核] {gname[:24]}：全部命中缓存", file=sys.stderr)
            continue
        items = [c for c, _ in _pending]
        lines = []
        for i, c in enumerate(items, 1):
            pg = c.get("peer_gerrit") or {}
            lines.append(
                f"{i}. 同事 {c['peer']['author']}｜{c['peer']['subject'][:60]}｜证据: {_brief_datasrc(c)}｜"
                f"来源 {'待合入评审#' + str(pg.get('number')) if pg else '已提交'}"
                + (f"｜改到同一段代码: {', '.join(x.rsplit('/', 1)[-1] for x in c['overlap_files'])}" if c.get("overlap_files") else "")
                + f"｜共同文件: {', '.join(x.rsplit('/', 1)[-1] for x in c['common_files'][:4]) or '无'}"
                + f"｜共同实现点: {', '.join(c['common_sig'][:5]) or '无'}"
            )
        mm = items[0].get("mine_meta") or {}
        prompt = (
            f"【我的修复】{items[0]['mine']['subject']}\n"
            f"Root cause: {mm.get('root_cause') or '（未写）'}\n"
            f"Solution: {mm.get('solution') or '（未写）'}\n\n"
            f"【同事的改动】\n" + "\n".join(lines)
        )
        try:
            raw = llm.call_llm(prompt, system=REVIEW_SYSTEM_PROMPT, max_tokens=900)
            a, b = raw.find("["), raw.rfind("]")
            verdicts = json.loads(raw[a:b + 1])
        except Exception as e:
            print(f"[AI 复核 {gname[:20]} 失败] {e}", file=sys.stderr)
            for c in items:
                c["review"] = {"real": None, "risk": "待定", "kind": "AI复核失败", "why": f"复核失败：{e}"}
            kept.extend(items)
            continue
        by_idx = {v.get("idx"): v for v in verdicts if isinstance(v, dict)}
        for i, c in enumerate(items, 1):
            v = by_idx.get(i) or {}
            c["review"] = v
            if isinstance(cache, dict) and v:
                k = re.sub(r"\s+", " ", c["mine"]["subject"])[:60] + "||" + (
                    str((c.get("peer_gerrit") or {}).get("number")) if c.get("source") == "gerrit"
                    else re.sub(r"\s+", " ", c["peer"]["subject"])[:60])
                cache[k] = v
            if v.get("real") is False:
                continue          # 判为无关的：不进报告
            if v.get("risk") == "高":
                c["level"] = max(c["level"], 3)
                c["kind"] = c["kind"] if c["level"] == 3 else c["kind"]
            kept.append(c)
            ledger = ledger if isinstance(ledger, dict) else {}
        print(f"[AI 复核] {gname[:24]}：{len(items)} 条 → 保留 {sum(1 for i in range(1, len(items)+1) if (by_idx.get(i) or {}).get('real') is not False)} 条", file=sys.stderr)
    return kept


def main():
    dry = "--dry-run" in sys.argv
    r = run(dry_run=dry)
    print(json.dumps(r, ensure_ascii=False, indent=2, default=str))


if __name__ == "__main__":
    main()
