# CarLauncher 团队提交看板

一个轻量、零依赖的团队 Git 提交可视化看板：扫描仓库历史，按人/按月展示提交，并用 AI 把每条 diff 翻译成人话描述。

- 纯 Python 标准库 + 单 HTML，无需 `pip install` 任何东西。
- 数据快照 + 按需懒加载 AI 描述，打开即用。

---

## 一、这是什么

把团队仓库（`CarLauncher`）的 git 历史扫描成结构化 JSON，再通过一个本地网页展示：

- **统一侧边栏导航**：四个页面（提交看板 / 热点地图 / 代码考古 / 周期总结）共用侧边栏，可折叠、带数据徽标
- **总览**：提交数、参与人数、时间跨度
- **成员卡**：每人提交数、改过的文件、负责的功能模块
- **提交列表**：按月份分组，支持搜索、按月/按日期范围筛选
- **单条详情**：点击某条提交，右侧滑出抽屉看完整 git 描述 + AI 人话描述 + 代码 diff
- **模型切换**：提交详情里可切换 AI 描述所用的模型，一键重新生成
- **周期总结**：按日/周/月/季度/年，看「各成员做了什么」+「工程做了哪些改动」两类总结
- **远程拉取**：点「刷新」可先 `git fetch` 远程 Gerrit，再扫描本地仓库
- **黑白两套主题**，侧边栏切换

---

## 二、快速开始

```bash
# 1. 解压
tar xzf ail-commit-board.tar.gz
cd ail-commit-board

# 2. 启动服务（默认 8800 端口）
python3 server.py
# 或指定端口：
python3 server.py --port 8080

# 3. 浏览器打开
#    本机： http://localhost:8800
#    局域网： http://<这台机器的IP>:8800
```

> 需要 Python 3.6+，无需任何第三方库。

---

## 三、连到你自己的仓库（通用版）

这个工具默认指向原作者的一个仓库，**你可以把它指向任何 git 仓库**，无需改代码：

### 1. 扫描你自己的仓库

```bash
python3 scan.py /path/to/your/repo
```

`scan.py` 的第一个命令行参数就是仓库路径（`.git` 所在目录）。扫完会在本目录
`data/commits.json` 生成结果。

### 2. 启动服务并指定仓库

```bash
python3 server.py --repo=/path/to/your/repo --port 8800
```

`server.py` 支持两个参数：
- `--repo=路径`：仓库路径（用于懒加载时取 diff、以及"手动刷新"时重扫）
- `--port=数字` 或直接 `8800`：端口号

> 也可以不改代码、直接编辑 `scan.py` / `server.py` 顶部的 `REPO = "..."`，效果一样。

### 3. 模块归类是自动的

通用版按**文件顶层目录**自动归类模块（如 `src/...` → `src`，`app/...` → `app`）。
不同项目的目录结构不同，这个通用归类足够看分工；如需更细的归类，改 `scan.py`
里的 `module_of()` 函数即可。

### 4. 作者去重（可选）

同名不同写法（中文/拼音/姓名颠倒）的合并规则放在 `data/aliases.json`，格式：

```json
{ "junliang.cai": "caijunliang", "黄承喜": "huangchengxi" }
```

键 = 原始 git 用户名，值 = 合并后的规范名。**没有这个文件就不去重**（作者原样
显示）。要合并就新建 `data/aliases.json`，再重跑 `scan.py`。

---

## 四、目录与文件说明

| 文件 | 作用 |
|---|---|
| `server.py` | Web 服务入口，负责 HTTP 接口 + 懒加载 AI 描述 |
| `scan.py` | 扫描 git 历史，生成 `data/commits.json`（支持命令行传仓库路径） |
| `scan_files.py` | 扫描文件级改动统计，生成 `data/files.json`（供热点地图用） |
| `ai_describe.py` | 调内部 LLM 网关，把 diff 生成人话描述 |
| `index.html` | 提交看板前端（单文件，所有样式/逻辑内联） |
| `heatmap.html` | 模块热点 / 技术债地图前端（访问 `/heatmap`） |
| `archaeology.html` | 代码考古问答前端（访问 `/archaeology`） |
| `summary.html` | 周期总结前端（访问 `/summary`） |
| `data/commits.json` | 扫描结果（提交 + 作者统计） |
| `data/files.json` | 文件级统计（每文件的改动次数/fix 占比/作者/月度活跃） |
| `data/ai_descriptions.json` | AI 描述缓存（`hash -> 描述`），可跨次续用 |
| `data/aliases.json` | 作者去重映射（可选，没有则不去重） |

---

## 五、HTTP 接口

| 路径 | 说明 |
|---|---|
| `GET /` | 返回提交看板页面 |
| `GET /heatmap` | 返回模块热点 / 技术债地图页面 |
| `GET /api/data` | 返回合并数据（提交 + AI 描述） |
| `GET /api/files` | 返回文件级统计（热点地图用） |
| `GET /api/refresh` | 重新跑 `scan.py` 扫描仓库并返回新数据（对应"手动刷新"） |
| `GET /api/commit/<hash>` | 返回单条提交完整信息（完整 diff + 懒加载 AI 描述） |
| `GET /api/heat/<path>` | 返回某文件的技术债 AI 解读（懒加载，path 需 URL 编码） |
| `GET /archaeology` | 返回代码考古问答页面 |
| `GET /api/arch/<path>` | 返回某文件的演进故事（提交历史 + git blame + AI 叙述） |
| `POST /api/arch/ask` | 追问（body: `{"question":"..."}`，基于上次考古的上下文） |
| `GET /summary` | 返回周期总结页面 |
| `GET /api/summary?start=YYYY-MM-DD&end=YYYY-MM-DD` | 返回任意起止周期的两类总结（含 start 不含 end） |
| `GET /api/summary?granularity=month&anchor=2026-10-15` | 返回某粒度的两类总结（day/week/month/quarter/year） |

---

## 五·五、模块热点 / 技术债地图

在 `/heatmap` 页面，把仓库里**改动最频繁、fix 占比最高**的文件用列表 + 热度条展示，
用来发现"改一次坏一次"的技术债热点，给重构/评审提供依据。

- 先跑一次文件扫描（或首次访问前手动执行）：

  ```bash
  python3 scan_files.py /path/to/your/repo
  ```

- 三个排序维度：按改动次数 / 按 fix 占比 / 按增删行。
- 点任意文件 → 三段式 AI 解读（这个文件是做什么的 / 最近改了什么 / 技术债判断）+ 最近提交列表。

数据来源是 `data/files.json`（由 `scan_files.py` 生成）。

---

## 五·六、代码考古问答

在 `/archaeology` 页面，输入一个文件（完整路径或文件名），看它的「演进故事」：

- 谁最早创建、为什么创建、经历了哪几次关键改动、每次改动的动机（结合提交里的 Root cause / 工单号）。
- 附原始提交历史 + git blame 行归属概要。
- 下方可**追问**（如"这个内存泄漏是哪次提交引入的"），AI 基于上下文回答。

无需预处理，接口实时调 `git log --follow` / `git blame` + 内部 LLM 网关生成。

---

## 五·七、周期总结

在 `/summary` 页面，看某个时间周期内团队的总结，一眼看懂「这个周期做了哪几个方面、分别由谁负责」：

- **工程做了哪些改动（主题总览）**：AI 把该周期提交**结合代码 diff** 聚类成几个主题，每个主题给一句话结论 + 改了哪些文件、哪段逻辑 + 关联工单号。这是「一眼看懂本月改了哪几个方面」的核心视图。
- **各成员做了什么（分工矩阵）**：每位成员列出「TA 主要扑在哪几个主题上」，直接引用左侧主题总览的主题名，不重复聚类。
- **本周期全部原始提交**：页面底部内嵌该周期全部 git 原始提交列表，可逐条展开看完整 diff，AI 归纳与原始提交两相对照。

**可点的二级详情**：

- 点**成员** → 该成员本周期提交列表 → 再点单条看完整 diff；
- 点**模块** → 该模块本周期涉及的提交；
- 点**文件 / 代码路径** → 该文件改动历史；
- 点**提交** → 完整 diff + body（Root cause/Solution）+ 改动文件；
- 点分工矩阵里的**主题标签** → 该主题涉及的提交列表（后端按文件路径反查，不依赖 AI 报 hash）。

**周期选择**（三种方式自由组合）：

1. **快捷标签**：今天 / 本周 / 最近一周 / 本月 / 上个月 / 本季度 / 今年，一键切换。
2. **任意起止日期**：顶部「自定义周期」从 / 至两个日期框，覆盖任意时间段。
3. **粒度翻动**：日 / 周 / 月 / 季度 / 年五档，配合「上一个 / 下一个」前后翻整周期。

每类总结都是「统计数字 + AI 归纳文字」叠加：统计本地秒出，AI 归纳实时调内部 LLM 网关生成（结果按周期缓存于 `data/ai_summaries.json`，同周期二次打开秒出）。AI 归纳采用**逐行纯文本协议**（主题名 / 总结 / 工单号，文件路径 / 说明，块间空行分隔），由后端 `_parse_themes_text()` 逐块解析并校验，坏数据就地丢弃——不再依赖 JSON，从根本上避免模型输出尾随逗号、截断导致的解析失败。

接口：`GET /api/summary?start=YYYY-MM-DD&end=YYYY-MM-DD`（任意起止，含 start 不含 end）
或 `GET /api/summary?granularity=month&anchor=2026-10-15`（粒度切分）。无需预处理，实时读 `data/commits.json` 聚合 + 调网关生成。

---

## 六、如何刷新数据

数据是扫描时刻的快照。要更新到最新提交，有两种方式：

### 方式一：网页「刷新」按钮（推荐，支持远程拉取）

点看板右上角的「刷新」按钮，服务端会：

1. **先 `git fetch` 远程 Gerrit**（如果 `.config` 里配了 `[gerrit]` 段）——把远程最新提交拉下来；
2. **再扫描本地仓库**（`scan.py`），生成新的 `data/commits.json`；
3. 返回最新数据，页面顶部 toast 提示拉取结果（「已从远程 Gerrit 拉取最新提交」或「远程拉取：跳过（原因）」）。

> 前提：`.config` 里要填好 `[gerrit]` 段的 `url` / `username` / `password`（见「八、AI 描述是怎么生成的 → 配置」）。
> 未配置 Gerrit 凭据时，刷新会退化为「只扫描本地仓库」，不报错。

### 方式二：命令行手动扫描

```bash
# 重新扫描（会覆盖 data/commits.json）
python3 scan.py /path/to/your/repo
```

> 前提：这台机器要能访问 git 仓库路径。仓库路径作为 `scan.py` 的第一个参数传入
> （或 `server.py` 的 `--repo=`）。

---

## 七、作者去重规则

同一个人的不同 git 用户名（中文名 / 拼音 / 姓名顺序颠倒）通过 `data/aliases.json`
自动合并，格式见「三、连到你自己的仓库 → 4. 作者去重」。没有这个文件就不去重。

---

## 八、AI 描述是怎么生成的

1. 打开某条提交详情、且缓存里没有它的描述时，`server.py` 会实时调内部 LLM 网关
   （`llm-gateway.internal.example.com`，模型 `deepseek-v4-pro`）。
2. 生成的描述缓存进 `data/ai_descriptions.json`，下次直接读缓存，不再重复调。

**离线查看 / 配置网关**：网关地址、模型、API Key 都从项目根目录的 `.config` 读取（INI 格式，
已被 `.gitignore` 忽略）。复制 `.config.example` 为 `.config` 并填入你的 `api_key` 即可生成新描述；
`api_key` 留空则只用已缓存描述，不影响看板主功能。

`.config` 完整结构（两段，缺一段不影响另一段）：

```ini
[gateway]
base_url = https://llm-gateway.internal.example.com/v1/chat/completions
api_key = sk-xxx
model = deepseek-v4-pro

[gerrit]
url = https://gerrit.internal.example.com/a/app/CarLauncher
username = your.username
password = <Gerrit HTTP 密码>
```

- `[gateway]`：AI 描述 / 考古 / 周期总结所用 LLM 网关。
- `[gerrit]`：远程拉取凭据（账号 + Gerrit HTTP 密码）。密码里的特殊字符（`/ + = @` 等）会自动 URL 编码，直接照填即可。

**切换 AI 描述模型**：看板顶部的模型下拉框，或提交详情里的「重新生成」按钮，可指定用哪个模型
（`deepseek-v4-pro` / `kimi-k3.1-pro` / `glm-5.3-flash` / `glm-5.3` / `qwen3.8-max` / `deepseek-v4.1-flash`）。

**没额度自动降级**：主网关被限流（HTTP 429）或失败时，自动依次降级：

1. 同网关换模型：`[gateway]` 的 `fallback_models`（默认 kimi-k3.1-pro / glm-5.3-flash / qwen3.8-max）；
2. Qoder 账户额度：`[gateway.qoder]` 段（Qoder 网页 https://qoder.com/account/integrations 创建 PAT，
   填进 `api_key` 即启用，OpenAI 兼容端点 `https://openapi.qoder.sh/api/v1/chat/completions`，模型默认 `auto`）。

全部通道都失败才会报错；单次失败不会写坏缓存。

---

## 九、安全提醒

- 内部网关 API Key（`sk-...`）与 Gerrit HTTP 密码都存放在项目根目录 `.config` 里，
  **已加入 `.gitignore`，不会被提交**。发给同事时给 `.config.example`（空 key 模板），
  不要把你的 `.config` 一起发出去。
- `data/commits.json` 里含团队成员的 git 提交记录（提交人邮箱、改动文件路径）。
  属内部信息，勿外传。
