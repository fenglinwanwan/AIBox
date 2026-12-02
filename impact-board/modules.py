#!/usr/bin/env python3
"""包名 → 业务模块 映射表。

用于把「改动的文件路径 / 日志里出现的包名」映射到业务模块，供影响面/回归分析定位模块边界。
第一版硬编码，后续可改成从 .config 读取。
"""

# 包名（源码里 com.carmaker.launcher.<包名> 的最后一层）→ 业务模块
MODULE_MAP = {
    "effect": "卡片光效",
    "bubbles": "占位球/气泡",
    "capsule": "胶囊",
    "workspace": "桌面工作区",
    "widget": "卡片/组件",
    "unity": "语音助手/语音形象",
    "screen": "视窗/屏幕",
    "wallpaper": "壁纸",
    "minwindow": "小窗",
    "animation": "动画",
    "graphics": "图形渲染",
    "taskview": "任务视图",
    "cardrecommend": "卡片推荐",
    "appwidget": "AppWidget/卡片宿主",
    "blur": "模糊/背景",
    "car": "车机/整车",
    "pkg": "包管理/组件安装",
    "platform": "平台/系统",
    "view": "视图",
}

# 业务模块中文名 → 英文关键词（用于在日志/问题文本里做模糊命中，不依赖包名）
MODULE_KEYWORDS = {
    "卡片光效": ["光效", "扫光", "描边", "湍流", "border", "effect", "glow"],
    "占位球/气泡": ["占位", "气泡", "bubble", "占位球"],
    "胶囊": ["胶囊", "capsule"],
    "桌面工作区": ["桌面", "workspace", "工作区", "主屏"],
    "卡片/组件": ["卡片", "widget", "组件", "小卡", "大卡"],
    "语音助手/语音形象": ["语音助手", "语音", "形象", "唤醒", "指令", "unity"],
    "视窗/屏幕": ["视窗", "屏幕", "screen", "副驾", "主驾", "分屏"],
    "壁纸": ["壁纸", "wallpaper"],
    "小窗": ["小窗", "minwindow", "mini"],
    "动画": ["动画", "animation", "animator"],
    "图形渲染": ["渲染", "graphics", "gl", "shader", "sdf"],
    "任务视图": ["任务", "taskview", "task"],
    "卡片推荐": ["推荐", "recommend", "推荐卡"],
}


# 业务模块中文名 → 该模块在 Jira 里实际使用的 label / component 关键词
# （用于 search_jira 时把「模块名」翻译成能命中真实数据的检索词）
# 注意：Jira 里 components 是单值（如 carcockpit_语音助手/QG），labels 是多值标签（如 超级语音助手2.0/语音/车控）。
MODULE_JIRA_TERMS = {
    "卡片光效": ["光效", "扫光"],
    "占位球/气泡": ["占位", "气泡"],
    "胶囊": ["胶囊"],
    "桌面工作区": ["桌面", "主屏"],
    "卡片/组件": ["卡片", "小卡", "大卡", "widget"],
    "语音助手/语音形象": ["语音助手", "超级语音助手2.0", "语音", "carcockpit_语音助手", "唤醒"],
    "视窗/屏幕": ["视窗", "屏幕", "副驾", "主驾", "分屏"],
    "壁纸": ["壁纸"],
    "小窗": ["小窗", "mini"],
    "动画": ["动画"],
    "图形渲染": ["渲染", "图形"],
    "任务视图": ["任务", "taskview"],
    "卡片推荐": ["推荐"],
}


def module_of_path(path: str):
    """根据文件路径判断属于哪个业务模块。返回模块中文名，找不到返回 None。"""
    if not path:
        return None
    p = path.lower()
    # 优先精确匹配包名（源码路径 com/carmaker/launcher/ai/<pkg>/）
    for pkg, name in MODULE_MAP.items():
        if f"/ai/{pkg}/" in p or p.endswith(f"/{pkg}") or f".{pkg}." in p:
            return name
    # 再按关键词模糊匹配
    for name, kws in MODULE_KEYWORDS.items():
        for kw in kws:
            if kw in p:
                return name
    return None


def detect_modules_in_text(text: str):
    """在自由文本（问题描述/日志）里检测命中的业务模块。返回有序去重列表。"""
    if not text:
        return []
    t = text.lower()
    hit = []
    for name, kws in MODULE_KEYWORDS.items():
        if any(kw in t for kw in kws):
            hit.append(name)
    return hit


def all_module_names():
    """返回全部业务模块名（去重、保序）。"""
    seen = []
    for name in MODULE_MAP.values():
        if name not in seen:
            seen.append(name)
    return seen


# ---------------------------------------------------------------------------
# 像素级差异（用于撞车判定）：解析 unified diff，得到「改了哪些行区间」，
# 两人改到同一文件的重叠行区间 = 真·同一段代码（比「共同关键词」精确得多）。
# ---------------------------------------------------------------------------
import re as _re

_HUNK_RE = _re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")
_MINUS_RE = _re.compile(r"^@@ -(\d+)(?:,(\d+))? \+\d+(?:,(\d+))? @@")
_BLOCK_RE = _re.compile(r"[A-Za-z_][\w$]*\\(.*?\\)\\s*\\{")


def changed_line_ranges(patch, min_run=3, min_block=8):
    """从 unified diff 里提取「实质改动」的行区间。

    过滤：纯 import/注释/空行 的 hunk 不算；重命名/格式化产生的碎片（行数 < min_run）不算；
    只有在文件「减掉的行 < min_block」时才认为整块重写（大 hunk 只在长块里采信）。
    返回 [(start, end), ...]（新文件行号，1-based，闭区间）。
    """
    ranges = []
    cur_start, cur_len, cur_minus = 0, 0, 0
    lines = patch.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        m = _HUNK_RE.match(line)
        if m:
            cur_start = int(m.group(1))
            cur_len = int(m.group(2) or "1")
            mm = _MINUS_RE.match(line)
            cur_removed_cap = (int(mm.group(2)) if mm and mm.group(2) else 1) if mm else 0
            body = []
            j = i + 1
            while j < len(lines) and not lines[j].startswith("@@") and not lines[j].startswith("diff --git"):
                body.append(lines[j])
                j += 1
            added = [l[1:] for l in body if l.startswith("+") and not l.startswith("+++")]
            removed = [l for l in body if l.startswith("-") and not l.startswith("---")]
            sig = [t.strip() for t in added if t.strip() and not t.strip().startswith(("import ", "//", "*", "/*", "#"))]
            # 有效行数：新增的有效行 + 被删的行（纯改一行、改注释、改 import 的不算）
            eff = len(sig) + len(removed)
            if eff >= min_run and (len(sig) >= 1 or len(removed) >= min_run):
                end = cur_start + max(1, cur_len) - 1
                ranges.append((cur_start, end))
            i = j
            continue
        i += 1
    return ranges


def ranges_overlap(a, b, slack=2):
    """两组行区间是否有重叠（允许 slack 行误差，用于合并/换行造成的偏移）。"""
    for s1, e1 in a:
        for s2, e2 in b:
            if s1 - slack <= e2 and s2 - slack <= e1:
                return True
    return False


# ---------------------------------------------------------------------------
# 按文件切分 diff → 每个文件的改动行区间（撞车判定要用「同文件 + 行区间重叠」）
# ---------------------------------------------------------------------------
_DIFF_FILE_RE = _re.compile(r"^diff --git a/(.+?) b/(.+)$")


def file_line_ranges(patch, min_run=3):
    """把整份 diff 拆成 {文件路径: [(start,end), ...]}。"""
    out = {}
    cur = None
    buf = []
    def flush():
        if cur:
            r = changed_line_ranges("\n".join(buf), min_run=min_run)
            if r:
                out.setdefault(cur, []).extend(r)
    for line in patch.splitlines():
        m = _DIFF_FILE_RE.match(line)
        if m:
            flush()
            cur = m.group(2).strip()
            buf = [line]
            continue
        buf.append(line)
    flush()
    return out


# ---------------------------------------------------------------------------
# 术语表：本仓库/车机 Android 高频术语 → 一句大白话
# 只在报告里真的出现过该术语时才输出（避免把报告变成词典）。
# LLM 也会自己产出术语解释，两者合并去重，这里是兜底 + 统一口径。
# ---------------------------------------------------------------------------
GLOSSARY = {
    "notOnHost": "卡片的编号不属于当前 launcher 的宿主，会被直接过滤掉不显示",
    "appWidgetId": "系统给每张桌面卡片分配的全局编号，换用户/重装后会变",
    "AppWidgetHost": "承载卡片的宿主容器，每个 launcher 进程一个",
    "targetScene": "卡片声明自己属于哪个场景（如 PARKING 泊车 / DRIVING 行驶），场景不匹配会被移除",
    "displayMode": "卡片的显示形态，TRANSIENT 是瞬态（条件不满足就消失）、OPENED 是展开常驻",
    "taskSource": "卡片来源，S0 是常驻、S2 是场景触发",
    "UsgModSts": "整车用车模式信号，Driving 行驶 / Parking 泊车",
    "Surface": "一块可绘制的画布，语音助手 形象和卡片动效都画在上面",
    "SurfaceView": "挂一块独立 Surface 的视图，生命周期和普通 View 不同步",
    "Binder": "Android 的跨进程通信机制，调用会失败/超时",
    "ANR": "应用无响应，主线程被卡住超过 5 秒",
    "jank": "掉帧卡顿，一帧没在 16.6ms 内画完",
    "SDF": "有向距离场，一种用数学函数算形状边缘的渲染方式，光效描边在用",
    "GLSL": "GPU 上跑的着色器语言，动效渲染代码",
    "Change-Id": "Gerrit 给每个评审分配的唯一标识，同一改动多次推送保持不变",
    "patchset": "同一个 Gerrit 评审的一次提交版本，改一次传一版",
    "WIP": "work in progress，评审还没准备好让人看",
    "widgetId": "同 appWidgetId，桌面卡片的系统编号",
    "语音助手": "车内语音助手的形象和交互体系",
    "CSD": "中控屏（Center Stack Display）",
    "PSD": "副驾屏（Passenger Side Display）",
    "capsule": "胶囊，桌面上的收起态小条",
    "胶囊": "桌面上的收起态小条，点开变大卡",
    "占位球": "语音助手 形象未展开时的小球，会避让卡片",
}


# 同义词组：命中任意一个只输出一条（避免 widgetId/appWidgetId、胶囊/capsule 重复解释）
_SYNONYMS = [
    {"appWidgetId", "widgetId"},
    {"capsule", "胶囊"},
    {"Surface", "SurfaceView"},
]


def match_glossary(*texts):
    """在给定文本里找出出现过的术语，返回 [{term, desc}]（最多 6 条）。"""
    blob = " ".join(t for t in texts if t)
    if not blob:
        return []
    out = []
    picked = []
    low = blob.lower()
    for term, desc in GLOSSARY.items():
        if term.lower() not in low:
            continue
        # 去重：同义词组内只留第一个
        if any(term.lower() in q.lower() or q.lower() in term.lower() for q in picked):
            continue
        if any(term in g and any(q in g for q in picked) for g in _SYNONYMS):
            continue
        picked.append(term)
        out.append({"term": term, "desc": desc})
        if len(out) >= 6:
            break
    return out
