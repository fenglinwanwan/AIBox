#!/usr/bin/env python3
"""生成「团队代码看板」团队介绍 PPT（.pptx）—— 商务风版。"""
from pptx import Presentation
from pptx.util import Inches, Pt
from pptx.dml.color import RGBColor
from pptx.enum.text import PP_ALIGN, MSO_ANCHOR
from pptx.enum.shapes import MSO_SHAPE

# ===== 视觉令牌：商务风，克制中性色 + 单一主色 =====
NAVY    = RGBColor(0x1F, 0x2A, 0x44)   # 主色：深藏青（代替花哨蓝）
NAVY_M  = RGBColor(0x3A, 0x4A, 0x6B)   # 中藏青
INK     = RGBColor(0x2B, 0x2B, 0x2B)   # 正文：近黑
GRAY    = RGBColor(0x6E, 0x6E, 0x6E)   # 次要文字
LGRAY   = RGBColor(0x9A, 0x9A, 0x9A)   # 更浅的辅助
LINE    = RGBColor(0xD8, 0xD8, 0xD8)   # 描边/分割线
BG      = RGBColor(0xFF, 0xFF, 0xFF)   # 页面白底
FAINT   = RGBColor(0xF6, 0xF7, 0xF9)   # 极浅灰底（用于表头/色块，非文字底）
ACCENT  = RGBColor(0xC0, 0x7A, 0x2B)   # 点缀金（极少用，只做强调）

FONT = 'Microsoft YaHei'

prs = Presentation()
prs.slide_width = Inches(13.333)
prs.slide_height = Inches(7.5)
BLANK = prs.slide_layouts[6]

def slide():
    return prs.slides.add_slide(BLANK)

def bg(s, color=BG):
    s.background.fill.solid()
    s.background.fill.fore_color.rgb = color

def _set(run, text, size, color, bold):
    run.text = text
    run.font.size = Pt(size)
    run.font.color.rgb = color
    run.font.bold = bold
    run.font.name = FONT

def text(s, x, y, w, h, txt, size=18, color=INK, bold=False, align=PP_ALIGN.LEFT, anchor=MSO_ANCHOR.TOP):
    box = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
    tf = box.text_frame; tf.word_wrap = True; tf.vertical_anchor = anchor
    p = tf.paragraphs[0]; p.alignment = align
    _set(p.add_run(), txt, size, color, bold)
    return box

def rect(s, x, y, w, h, fill=BG, line=None):
    shp = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(h))
    shp.fill.solid(); shp.fill.fore_color.rgb = fill
    if line:
        shp.line.color.rgb = line; shp.line.width = Pt(1)
    else:
        shp.line.fill.background()
    shp.shadow.inherit = False
    return shp

def line(s, x, y, w, color=LINE, weight=1.0):
    shp = s.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(x), Inches(y), Inches(w), Inches(weight/72.0))
    shp.fill.solid(); shp.fill.fore_color.rgb = color; shp.line.fill.background(); shp.shadow.inherit = False
    return shp

def title(s, txt, sub=None):
    """商务页头：左对齐大标题 + 底部细分隔线 + 可选副题 + 右下角页眉色条。"""
    text(s, 0.9, 0.5, 11.5, 0.7, txt, size=26, color=NAVY, bold=True)
    line(s, 0.9, 1.28, 1.2, NAVY, 3.0)   # 标题下短金/深色强调线
    if sub:
        text(s, 0.9, 1.5, 11.5, 0.5, sub, size=14, color=GRAY)

def header_bar(s):
    """每页右上角的小色块页眉（商务模板常见）。"""
    rect(s, 12.55, 0, 0.78, 0.16, fill=NAVY)

def bullet(s, x, y, w, items, size=16, gap=14):
    """项目符号列表：深色标题短语 + 浅色说明，用短线而非圆点更商务。"""
    box = s.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(6.3 - y))
    tf = box.text_frame; tf.word_wrap = True
    for i, item in enumerate(items):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.space_after = Pt(gap)
        if isinstance(item, tuple):
            head, rest = item
            _set(p.add_run(), '—  ', size, ACCENT, True)
            _set(p.add_run(), head, size, INK, True)
            _set(p.add_run(), rest, size, GRAY, False)
        else:
            _set(p.add_run(), '—  ', size, ACCENT, True)
            _set(p.add_run(), item, size, INK, False)
    return box

def stat(s, x, y, w, num, label):
    """商务数据条：大号深色数字 + 下方灰色标签，中间细分隔线。"""
    text(s, x, y, w, 0.6, num, size=40, color=NAVY, bold=True, align=PP_ALIGN.CENTER)
    text(s, x, y+0.7, w, 0.4, label, size=13, color=GRAY, align=PP_ALIGN.CENTER)
    line(s, x+0.3, y+0.62, w-0.6, LINE, 1.0)

# ============ 第 1 页：封面（商务居中） ============
s = slide(); bg(s, NAVY)
rect(s, 0, 0, 13.333, 0.16, fill=ACCENT)                    # 顶部金细线
text(s, 1, 2.35, 11.333, 1.0, '团队代码看板', size=48, color=RGBColor(0xFF,0xFF,0xFF), bold=True, align=PP_ALIGN.CENTER)
line(s, 5.67, 3.55, 2.0, ACCENT, 2.5)                        # 居中小金线
text(s, 1, 3.85, 11.333, 0.6, '让 AI 帮团队看懂代码 · 看清提交 · 看透历史', size=20, color=RGBColor(0xC7,0xCF,0xDD), align=PP_ALIGN.CENTER)
text(s, 1, 4.6, 11.333, 0.5, '提交看板 · 热点地图 · 代码考古', size=15, color=RGBColor(0x9A,0xA6,0xB8), align=PP_ALIGN.CENTER)
text(s, 1, 6.7, 11.333, 0.4, '团队使用说明', size=13, color=RGBColor(0x9A,0xA6,0xB8), align=PP_ALIGN.CENTER)

# ============ 第 2 页：痛点 ============
s = slide(); bg(s); header_bar(s)
title(s, '为什么需要它', '团队查看 Git 历史时面临的五个问题')
pains = [
    ('看别人的提交看不懂', '一堆英文 message 加几百行 diff，需要自己逐行啃。'),
    ('不知道团队在忙什么', '团队动态靠口口相传或手动翻 git log。'),
    ('技术债缺乏数据支撑', '“这文件老出 bug” 长期停留在主观感觉层面。'),
    ('接手老代码无从下手', '不清楚一段代码当初为什么这样写。'),
    ('周报汇报依靠回忆', '手动翻提交记录汇总，效率低且易遗漏。'),
]
y = 2.15
for i, (h, r) in enumerate(pains):
    text(s, 0.9, y, 0.6, 0.5, '%02d' % (i+1), size=16, color=ACCENT, bold=True)
    text(s, 1.55, y, 3.3, 0.5, h, size=16, color=INK, bold=True)
    text(s, 5.0, y, 7.5, 0.5, r, size=14, color=GRAY)
    line(s, 0.9, y+0.5, 11.6, LINE, 1.0)
    y += 0.92

# ============ 第 3 页：三大功能总览 ============
s = slide(); bg(s); header_bar(s)
title(s, '三大功能', '一个工具，覆盖团队日常的三个高频场景')
feats = [
    ('提交看板', '/', '按人、按月查看提交，AI 用一句话说清每个提交做了什么事。', '一眼看懂团队提交'),
    ('热点地图', '/heatmap', '以数据定位技术债热点，让“易坏文件”无所遁形。', '重构有据可依'),
    ('代码考古', '/archaeology', '输入文件名即可查看演进故事，并可继续追问缘由。', '历史决策不再靠猜'),
]
x = 0.9
for name, path, desc, val in feats:
    rect(s, x, 2.1, 3.8, 3.5, fill=BG, line=LINE)
    rect(s, x, 2.1, 3.8, 0.5, fill=NAVY)                       # 表头色条
    text(s, x+0.3, 2.18, 3.2, 0.35, name, size=17, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
    text(s, x+0.3, 2.85, 3.2, 0.4, '入口  ' + path, size=13, color=GRAY)
    text(s, x+0.3, 3.4, 3.2, 1.5, desc, size=14, color=INK)
    # 底部价值点强调条
    rect(s, x, 4.9, 3.8, 0.7, fill=FAINT)
    text(s, x+0.3, 5.05, 3.2, 0.4, '✓  ' + val, size=14, color=NAVY, bold=True)
    x += 4.05

# ============ 第 4 页：功能1 ============
s = slide(); bg(s); header_bar(s)
title(s, '功能一 · 提交看板', '把团队的提交情况在一页内看清')
# 价值主张条：功能核心卖点，醒目大字
rect(s, 0.9, 1.85, 11.5, 1.15, fill=NAVY)
text(s, 1.2, 2.0, 10.9, 0.5, '价值主张', size=12, color=RGBColor(0x9A,0xA6,0xB8))
text(s, 1.2, 2.35, 10.9, 0.6, '每条 diff 都用 AI 翻译成人话，团队提交一眼看懂', size=20, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
stat(s, 0.9, 3.3, 3.5, '931', '扫描提交数')
stat(s, 4.6, 3.3, 3.5, '19', '参与成员')
stat(s, 8.3, 3.3, 3.5, '3', '搜索 / 筛选维度')
bullet(s, 0.9, 4.9, 11.5, [
    ('AI 人话描述', '—— 点开提交，将 diff 翻译为 80 字中文，并保留工单号（ISSUE / ISSUE）。'),
    ('按人按月', '—— 成员卡展示提交数、改动文件与负责模块（按目录自动归类）。'),
    ('搜索筛选', '—— 按内容、作者、工单号、文件路径搜索，支持按月与日期范围筛选。'),
    ('作者去重', '—— 自动合并中文名、拼音、姓名颠倒等同一作者的不同写法。'),
], size=14)

# ============ 第 5 页：功能2 ============
s = slide(); bg(s); header_bar(s)
title(s, '功能二 · 热点地图', '让技术债从主观感觉变为客观数据')
# 价值主张条
rect(s, 0.9, 1.85, 11.5, 1.15, fill=NAVY)
text(s, 1.2, 2.0, 10.9, 0.5, '价值主张', size=12, color=RGBColor(0x9A,0xA6,0xB8))
text(s, 1.2, 2.35, 10.9, 0.6, '用数据找出「改一次坏一次」的文件，重构有据可依', size=20, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
bullet(s, 0.9, 3.3, 11.5, [
    ('热度条', '—— 每行一个文件，以蓝到红的渐变直观呈现改动频次。'),
    ('三种排序', '—— 按改动次数、按 fix 占比、按增删行三个维度排序。'),
    ('三段式解读', '—— AI 依次说明：该文件做什么、最近改了什么、技术债判断。'),
    ('量化依据', '—— fix 占比高的文件自动排到前列，为重构与评审提供依据。'),
], size=14)
line(s, 0.9, 5.0, 11.5, LINE, 1.0)
text(s, 0.9, 5.3, 3.0, 0.5, '示例', size=13, color=GRAY)
text(s, 0.9, 5.9, 11.5, 0.5, 'ExpandableCardHostView.kt', size=18, color=NAVY, bold=True)
text(s, 0.9, 6.5, 11.5, 0.5, '195 次改动 · fix 占比 43% · 11 人轮番修改 → 判定为技术债热点', size=14, color=GRAY)

# ============ 第 6 页：功能3 ============
s = slide(); bg(s); header_bar(s)
title(s, '功能三 · 代码考古', '接手老代码不再依靠猜测')
# 价值主张条
rect(s, 0.9, 1.85, 11.5, 1.15, fill=NAVY)
text(s, 1.2, 2.0, 10.9, 0.5, '价值主张', size=12, color=RGBColor(0x9A,0xA6,0xB8))
text(s, 1.2, 2.35, 10.9, 0.6, '输入文件名即得演进故事，历史决策不再靠猜', size=20, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
bullet(s, 0.9, 3.3, 11.5, [
    ('演进故事', '—— 输入文件名，AI 说明由谁创建、为何创建、历次关键改动及其动机。'),
    ('原始数据', '—— 附完整提交历史与 git blame 行归属（各作者写了多少行）。'),
    ('连续追问', '—— 基于上下文继续提问，例如“这个内存泄漏是哪次提交引入的”。'),
    ('典型场景', '—— 接手老代码、排查疑难逻辑、理解历史决策。'),
], size=14)
line(s, 0.9, 5.0, 11.5, LINE, 1.0)
text(s, 0.9, 5.3, 3.0, 0.5, '追问示例', size=13, color=GRAY)
text(s, 0.9, 5.9, 11.5, 0.5, '“这个内存泄漏（ISSUE-3785）是怎么修的？”', size=18, color=NAVY, bold=True)
text(s, 0.9, 6.5, 11.5, 0.5, 'AI 结合上下文定位到具体提交', size=14, color=GRAY)

# ============ 第 7 页：优势 ============
s = slide(); bg(s); header_bar(s)
title(s, '核心优势', '团队投入使用前的关键考量')
advs = [
    ('零依赖', '纯 Python 标准库与单个 HTML，无需安装任何依赖。'),
    ('零门槛', '一条命令启动服务，浏览器打开即可使用。'),
    ('通用化', '可指向任意 git 仓库，无需修改代码。'),
    ('数据不出内网', 'AI 能力走公司内部网关 deepseek-v4-pro。'),
    ('成本可控', 'AI 描述懒加载并缓存，不重复消耗 token。'),
]
x = 0.9; y = 2.1
for i, (h, r) in enumerate(advs):
    col = x + (i % 2) * 5.9
    row = y + (i // 2) * 1.45
    rect(s, col, row, 5.6, 1.25, fill=FAINT, line=LINE)
    text(s, col+0.3, row+0.22, 5.0, 0.5, h, size=16, color=NAVY, bold=True)
    text(s, col+0.3, row+0.72, 5.0, 0.5, r, size=13, color=GRAY)
# 底部总结条
rect(s, 0.9, y+3.0, 11.5, 0.9, fill=NAVY)
text(s, 1.2, y+3.22, 10.9, 0.4, '把团队每天花在“看代码、看提交、查历史”上的时间，交给 AI 先啃一遍', size=14, color=RGBColor(0xFF,0xFF,0xFF), bold=True)

# ============ 第 8 页：接入方式 ============
s = slide(); bg(s); header_bar(s)
title(s, '接入方式', '各自本机运行，四步即可完成')
steps = [
    ('①', '拿工具', '将项目目录拷贝到本机。'),
    ('②', '扫仓库', 'python3 scan.py /path/to/repo\npython3 scan_files.py /path/to/repo'),
    ('③', '起服务', 'python3 server.py --repo=/path/to/repo --port 8800'),
    ('④', '打开', 'http://localhost:8800（内网 http://<你的IP>:8800）'),
]
y = 2.1
for num, h, r in steps:
    text(s, 0.9, y, 0.6, 0.5, num, size=16, color=ACCENT, bold=True)
    text(s, 1.55, y, 1.6, 0.5, h, size=16, color=INK, bold=True)
    text(s, 3.3, y, 9.1, 0.7, r, size=14, color=GRAY)
    line(s, 0.9, y+0.75, 11.6, LINE, 1.0)
    y += 1.12
text(s, 0.9, 6.55, 11.5, 0.4, '前置：Python 3.6+ · 本机可访问目标仓库 · 浏览器', size=12, color=LGRAY)

# ============ 第 9 页：权限与安全 ============
s = slide(); bg(s); header_bar(s)
title(s, '权限与安全', '现状如实说明，规划方向明确')
# 现状
text(s, 0.9, 2.0, 3.0, 0.5, '现状', size=16, color=NAVY, bold=True)
line(s, 0.9, 2.5, 11.5, LINE, 1.0)
bullet(s, 0.9, 2.65, 11.5, [
    ('无鉴权', '—— 同内网任何人都可通过 IP 访问你的看板。'),
    ('数据敏感', '—— 包含团队提交人邮箱、改动文件路径等内部信息。'),
    ('API Key 明文', '—— 存于 ai_describe.py 中，请勿外传。'),
], size=14, gap=10)
# 规划
text(s, 0.9, 4.55, 3.0, 0.5, '规划', size=16, color=NAVY, bold=True)
line(s, 0.9, 5.05, 11.5, LINE, 1.0)
bullet(s, 0.9, 5.2, 11.5, [
    ('访问口令', '—— 增加 --token 鉴权，防止内网随意访问。'),
    ('Key 外置', '—— 将 API Key 移入环境变量或配置文件。'),
    ('统一部署', '—— 共享服务器部署，配合鉴权与只读账号访问 git。'),
], size=14, gap=10)

# ============ 第 10 页：可拓展方向 ============
s = slide(); bg(s); header_bar(s)
title(s, '可拓展方向', '当前是起点，未来仍可延伸')
rows = [
    ('函数级追踪', 'git log -L :函数名:文件，精确追踪某个函数的每次改动', '待做'),
    ('代码评审预审', '拉取待评审 change，AI 输出摘要、问题清单与模板检查', '未做'),
    ('周报 / 日报生成', '基于提交数据由 AI 汇总生成团队周报', '未做'),
    ('提交信息体检', '按团队模板逐字段打分，拦截低质量提交', '未做'),
    ('定时自动刷新', '将扫描快照改为定时任务自动更新', '未做'),
]
# 表头
rect(s, 0.9, 2.0, 11.5, 0.5, fill=NAVY)
text(s, 1.2, 2.08, 4.0, 0.35, '方向', size=14, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
text(s, 5.2, 2.08, 6.2, 0.35, '说明', size=14, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
text(s, 11.4, 2.08, 0.8, 0.35, '状态', size=14, color=RGBColor(0xFF,0xFF,0xFF), bold=True)
y = 2.5
for h, r, st in rows:
    text(s, 1.2, y, 4.0, 0.4, h, size=15, color=INK, bold=True)
    text(s, 5.2, y, 6.2, 0.4, r, size=13, color=GRAY)
    sc = ACCENT if st == '待做' else GRAY
    text(s, 11.4, y, 0.8, 0.4, st, size=13, color=sc, bold=(st == '待做'))
    line(s, 0.9, y+0.5, 11.5, LINE, 1.0)
    y += 0.88

# ============ 第 11 页：总结 ============
s = slide(); bg(s, NAVY)
rect(s, 0, 0, 13.333, 0.16, fill=ACCENT)
text(s, 1, 2.7, 11.333, 1.0, '让 AI 帮团队看懂代码、看清提交、看透历史', size=36, color=RGBColor(0xFF,0xFF,0xFF), bold=True, align=PP_ALIGN.CENTER)
line(s, 5.67, 3.85, 2.0, ACCENT, 2.5)
text(s, 1, 4.15, 11.333, 0.6, '零依赖 · 零门槛 · 数据不出内网', size=16, color=RGBColor(0xC7,0xCF,0xDD), align=PP_ALIGN.CENTER)

import os
_out = os.path.join(os.path.dirname(os.path.abspath(__file__)), '团队代码看板-团队介绍.pptx')
prs.save(_out)
print('✅ PPT 已生成（商务风版）')
print('   共', len(prs.slides._sldIdLst), '页')
