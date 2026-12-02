# 回归排查看板（impact-board）

输入「问题描述 + 日志」，自动查 **Jira 历史库 + git 提交库**，返回：

1. **回归场景清单** —— 该问题需要回归哪些场景，每条标注来源（历史 Jira 票 / commit 的 Test suggest / AI 推断）和依据。
2. **问题分析** —— 疑似根因可能在哪个模块/文件、连带隐患、建议关注点。

纯 Python 标准库实现，零第三方依赖。

## 快速开始（从 GitLab 克隆到能跑）

### 1. 克隆代码

```bash
git clone git@gitlab.internal.example.com:your-org/impact-board.git
cd impact-board
```

### 2. 环境要求

- Linux（开发机/服务器均可，需在公司内网）
- Python 3.10+（**零第三方依赖**，纯标准库）
- 能访问内网：`jira.internal.example.com`、`gerrit.internal.example.com`、`llm-gateway.internal.example.com`、`open.feishu.cn`
- 本地有一份 `CarLauncher` 源码仓库（撞车巡检要用 `git` 扫它的提交历史）

### 3. 生成配置文件

```bash
cp .config.example .config
```

`.config` 已被 `.gitignore` 忽略，**不会被提交**，里面是内部网关 key 和 Jira PAT，注意不要分享或提交到 git。

### 4. 填写 .config（全部字段）

```ini
[gateway]      # 内部 LLM 网关
base_url = https://llm-gateway.internal.example.com/v1/chat/completions
api_key  =     # 内部网关 key（必填）
model    = deepseek-v4-pro

[jira]         # Jira 历史 bug 库
base_url = https://jira.internal.example.com
pat      =     # Jira 个人访问令牌（必填）
verify_ssl = false
timeout = 30

[repo]         # CarLauncher 源码仓库的本地路径
path = /path/to/CarLauncher        # ← 改成你机器上 clone 的实际路径

[feishu]       # 飞书群自定义机器人 webhook（撞车巡检推送用）
webhook =      # 群机器人 webhook 地址
secret  =      # 若机器人开了签名校验才填

[sync]         # 撞车巡检参数
me_alias = <git-username>, <jira-username>   # ← 你的 git 作者名 + Jira 账号（用于识别"我的提交"）
watch_branches = origin/main, origin/main_yt

[gerrit]       # Gerrit（查待合入评审）
host     = https://gerrit.internal.example.com   # 站点根，不是 /a/GRI/... 仓库页
project  = app/CarLauncher
username = <gerrit-username>          # ← 你的 Gerrit 账号
password =                            # ← Gerrit HTTP 密码 / access token
verify_ssl = false
branches = main, main_yt

[feishu_bot]   # 飞书可交互机器人（@机器人提问，当前未完成接入，可暂不填）
app_id      =                          # 飞书自建应用 App ID
app_secret  =                          # App Secret
verify_token =                          # 事件订阅 Verification Token
port        = 8802                     # 回调服务监听端口
```

> ⚠️ **`me_alias` 是关键**：撞车巡检靠它识别「哪个改动是我的」。同一个人的身份在不同系统写法不同
> （git 作者名、Jira 账号、Gerrit 账号），全部写进去，否则会把自己的改动当成同事的。

### 5. 克隆 CarLauncher 仓库（撞车巡检需要）

```bash
git clone <CarLauncher 的 Gerrit 地址> /path/to/CarLauncher
```

然后把 `.config` 里的 `[repo] path` 指向这个路径。

### 6. 启动 Web 看板

```bash
python3 server.py --port 8801
```

打开 http://localhost:8801 ，把问题描述 + 日志粘贴进输入框，点「分析」。

### 7.（可选）配置定时撞车巡检

```bash
crontab -e
# 加一行（工作日 09:30 / 14:00 / 18:00 跑）：
30 9,14,18 * * 1-5 cd /path/to/impact-board && ./sync_run.sh
```

> `sync_run.sh` 里的 `DIR` 变量要改成你实际的 impact-board 路径。
> 撞车巡检日志在 `reports/sync-cron.log`。

## 工作原理

1. **LLM 提取**：从「问题 + 日志」里提取症状关键词、涉及模块、关键报错、票号。
2. **查 Jira 库**：用关键词 / 模块做 JQL 全文检索，拉回相似历史票（标题、描述、变更影响、验证说明）。
3. **查 commit 库**：用关键词 `git log --all --grep` 搜相关提交，解析结构化的 `Root cause / Solution / Test suggest`。
4. **LLM 综合**：把「输入 + 历史票 + 相关提交 + 模块映射」喂给 LLM，输出回归场景 + 问题分析。

回归场景的「种子」来自真实数据（历史票的验证说明 + commit 的 Test suggest），LLM 做的是检索、关联、补漏，不是凭空生成——保证输出有据可查。

## 飞书机器人（可交互 · 当前未完成接入）

代码已实现 `@机器人 问题描述` 的回调逻辑（`feishu_bot.py`），但**尚未完成飞书开放平台接入**：
缺 `verify_token`、公网回调地址、`im:message:resource`（下载日志文件）权限，因此这条交互链路当前不可用。

当前实际可用：Web 看板（8801）+ 定时巡检的飞书 webhook 推送。

```bash
python3 feishu_bot.py            # 默认 0.0.0.0:8802
python3 feishu_bot.py --dry-run  # 只打印解析/渲染，不真回贴
```

配置在 `.config` 的 `[feishu_bot]` 段（凭证自己填，勿提交）：

```ini
[feishu_bot]
app_id =          # 飞书自建应用 App ID
app_secret =      # App Secret
verify_token =    # 事件订阅 Verification Token
port = 8802       # 回调服务监听端口（由公网入口转发到此）
```

接入步骤（飞书开放平台 open.feishu.cn）：

1. 找到公司现成的自建应用，记下 `app_id` / `app_secret` 填入 `.config`。
2. 「事件订阅」→ 配置请求地址为该服务暴露的公网 HTTPS 地址；**加密策略保持「未启用」**（明文回调 + 验签，本服务不做 AES 解密）。
3. 订阅事件 `接收消息 im.message.receive_v1`，申请 `im:message` 权限。
4. 把机器人拉进目标群，群里 `@机器人 问题描述` 即可。

> 分析是耗时操作（LLM + Jira + git，几十秒）。机器人会先回一条「分析中」，后台算完后再回贴完整结果。

## 文件结构

```
server.py        # Web 服务 + 分析内核
llm.py           # call_llm + EXTRACT/ANALYZE/DEEPDIVE/ALIGN prompt
jira.py / jira_ext.py  # Jira 拉票（urllib 实现）
gerrit.py        # Gerrit 拉待合入评审
modules.py       # 模块映射 + 术语表 + 行级 diff 工具
render.py        # 统一渲染层（网页/卡片/文本同源）
index.html       # 单页 Web 看板
sync_watch.py    # 撞车判定内核（纯 git/规则）
sync_report.py   # 撞车巡检：AI 深判 + 推送
sync_run.sh      # cron 入口（flock 防并发）
feishu_bot.py    # 飞书可交互机器人回调（未完成接入）
feishu_card.py   # 飞书卡片发送/更新
diagnose.py      # 命令行闭环（runwh 走 webhook 可用；run 依赖 app 不可用）
.config.example  # 配置模板
data/            # （可选）历史票缓存
reports/         # 巡检日志 + 单次结果快照
```

## 范围（第一版）

- 只 CarLauncher 一个仓库。
- 飞书机器人只做「@提问 → 一次性分析回贴」，不做交互式追问、去重队列。
- 日志解析靠 LLM 读文本提取，不做结构化日志解析。

---

## 改动撞车巡检（sync_watch.py + sync_report.py）

> **轻量撞车告警（sync_alert.py）**：除上面的定时完整巡检外，另有「每小时一次」的轻量告警
> （工作日 10:00~20:00），只做 git 规则判定、不调 AI，发现「改到同一段代码」（L3）的真撞车
> 才推一条简短飞书消息，同一处只推一次。完整分析仍由 09:30/14:00/18:00 三次巡检出。


**目的**：每天三次自动检查「同事的修改」和「我自己的修改」有没有撞到同一处代码，
判断是不是同一个根因、会不会互相覆盖，然后把结论推到飞书群，方便提前对齐、避免对方的修改搅乱我的修复。

### 定时

工作日（周一至周五）**09:30 / 14:00 / 18:00**，由 deploy-user 用户的 cron 触发 `sync_run.sh`：

```
30 9,14,18 * * 1-5 cd <impact-board 目录> && ./sync_run.sh
```

日志：`reports/sync-cron.log`；单次结果：`reports/sync-YYYYMMDD-HHMM.json`。
`sync_run.sh` 自带 `flock` 防并发、固定 `GIT_EDITOR=true`/`GIT_PAGER=cat`/`LANG=C.UTF-8`
（cron 没有 tty，git 弹编辑器会挂死）。

### 数据源

| 来源 | 内容 | 价值 |
|---|---|---|
| **本地 git** | 我的提交（HEAD + 作者=我，14 天内）× 同事各分支新提交 | 已经合入的改动 |
| **Gerrit 远程评审** | 我的待合入评审 × 同事的待合入评审；也包括我的已提交 × 同事的待合入 | 还没合入的改动，能提前几天对齐 |

Gerrit 部分只看 `status:open` 的评审（`[gerrit] branches` 限定分支，默认 main / main_yt）。
评审 diff 从 `revisions/current/patch` 拉（base64，已在 `gerrit.py` 里解码）。

### 判定逻辑（为什么不会刷屏）

1. **我的改动** = 当前 HEAD 提交 + 各分支上作者/committer 是我的、且最近 14 天的提交。
2. **同事改动** = 各分支上的新提交（按上次巡检增量；首轮回溯 30 天）。
   关注分支（`.config [sync] watch_branches`）长期向后看 30 天。
3. **撞车分级**：
   - `L3 同文件+同段代码` —— 两侧改到的行区间重叠（像素级，最准，最容易互相覆盖）
   - `L2 同文件+同实现点` —— 同一文件里改到了同一个函数/日志 tag
   - `L1 只同文件` —— **直接丢弃**：`ExpandableCardHostView.kt` 这类文件全组都在改，单靠同文件判撞车全是误报
4. **AI 复核**：按「我的修复」分组，每组一次 LLM 调用，把组内 L2/L3 逐条判真伪，判为无关的直接丢弃；
   复核结果缓存（同一对改动只问一次），因此第二轮之后基本不花 token
5. **同一对改动只告警一次**：台账 `.sync-state.json` 记录已推过的 (同事提交, 我的提交)，
   两周前同事分支上早已合入的改动不会每天来烦。
6. **无撞车时推「同事动态」**：每天 09:30 那轮推一条纯列表（git 新提交 + Gerrit 待合入
   评审，不调 AI），对同事在改什么有感知；14:00 / 18:00 轮次静默。

### 手动跑

```bash
sudo -u deploy-user python3 -I sync_report.py            # 分析 + 推送
sudo -u deploy-user python3 -I sync_report.py --no-push  # 分析不推送（仍然推进状态）
sudo -u deploy-user python3 -I sync_report.py --dry-run  # 纯 git 结果，不调 AI、不推进状态
sudo -u deploy-user python3 -I sync_watch.py             # 只看撞车清单（含 AI 复核）
SYNC_NO_REVIEW=1 sudo -u deploy-user python3 -I sync_watch.py   # 跳过 AI 复核，只看规则结果
```

### AI 判断（两层）

1. **内核复核**（`sync_watch.py`）：分组批量判定「真撞车 / 只是同文件」，噪声在此阶段就扔掉。
2. **报告深判**（`sync_report.py`）：只对留下来的前 6 条逐条调 LLM——**双方 diff 都喂**
   （同事侧 + 我的侧，我的 Gerrit 评审也拉 patch），输出：
   - 是否同一根因 / 风险（高·中·低）/ 一句话结论 / 置信度
   - **peer_summary**：同事改了什么（点名文件 + 具体改动）
   - **my_actions**：我需要做什么，按 P0/P1/P2 排（P0=不改就被覆盖）
   - **regressions**：重建后回归场景，带 PASS/FAIL 判定 + grep 日志关键字
   - 对齐动作（谁留谁让、谁先合入、谁负责 rebase）

没有撞车就完全不调 AI、不推送。



