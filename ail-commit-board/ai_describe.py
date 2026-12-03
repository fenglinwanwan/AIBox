#!/usr/bin/env python3
"""为每笔提交生成 AI 人话描述，调用内部网关 llm-gateway.internal.example.com。

读取 data/commits.json，对每条提交：
  1. 取 diff（限制长度）
  2. 调 deepseek-v4-pro 生成中文描述
  3. 缓存到 data/ai_descriptions.json（hash -> 描述），幂等可续跑

用法：
  python3 ai_describe.py            # 生成全部（会跳过已有缓存的）
  python3 ai_describe.py <hash>     # 只生成某一个
  python3 ai_describe.py --limit 20 # 只生成前 20 个
"""
import configparser
import json
import os
import subprocess
import sys
import urllib.request

REPO = "/home/deploy-user/归档/代码项目/dm/AIL/CarLauncher"
DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")
COMMITS_FILE = os.path.join(DATA, "commits.json")
CACHE_FILE = os.path.join(DATA, "ai_descriptions.json")

# 默认值（网关地址、模型可公开）；API_KEY 从 .config 读取，未配置则为空（只读缓存、不再生成新描述）
BASE_URL = "https://llm-gateway.internal.example.com/v1/chat/completions"
API_KEY = ""
MODEL = "deepseek-v4-pro"
MAX_DIFF_CHARS = 6000  # 单个提交发给模型的 diff 上限，控制 token

# 主网关被限流/失败时的降级顺序：
# 1) 同网关换模型（fallback_models，litellm 可能按模型限流，换模型有机会成功）
# 2) 备用通道 [gateway.qoder]（Qoder 账户额度，OpenAI 兼容端点）
FALLBACK_MODELS = ["kimi-k3.1-pro", "glm-5.3-flash", "qwen3.8-max"]
FALLBACK_BASE_URL = ""   # 备用通道 base_url（空 = 未配置，跳过）
FALLBACK_API_KEY = ""    # 备用通道 api_key（Qoder PAT）
FALLBACK_MODEL = "auto"  # 备用通道模型
QODER_CLI_PATH = ""      # qodercli 可执行文件（本地 -p 模式调 Qoder 账户；空则跳过）


def _detect_qoder_cli():
    """探测本机 qodercli 可执行文件（优先 ~/.qoder/bin/qodercli 下最新版本）。"""
    import glob as _glob
    cands = []
    home = os.path.expanduser("~/.qoder/bin/qodercli")
    cands += sorted(_glob.glob(home + "/qodercli-*"), reverse=True)
    cands.append(os.path.expanduser("~/.local/bin/qodercli"))
    for c in cands:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return ""

_CONFIG_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".config")


def _load_config():
    """从 .config（INI，已 gitignore）读取网关配置；文件缺失或字段缺失时沿用默认值。"""
    if not os.path.exists(_CONFIG_PATH):
        return
    cfg = configparser.ConfigParser()
    try:
        cfg.read(_CONFIG_PATH, encoding="utf-8")
    except Exception:
        return
    if not cfg.has_section("gateway"):
        return
    global BASE_URL, API_KEY, MODEL, FALLBACK_MODELS, FALLBACK_BASE_URL, FALLBACK_API_KEY, FALLBACK_MODEL
    BASE_URL = cfg.get("gateway", "base_url", fallback=BASE_URL).strip() or BASE_URL
    API_KEY = cfg.get("gateway", "api_key", fallback="").strip()
    MODEL = cfg.get("gateway", "model", fallback=MODEL).strip() or MODEL
    # 主网关失败时的同网关换模型列表（.config 的 [gateway] fallback_models 可覆盖）
    fm = cfg.get("gateway", "fallback_models", fallback="").strip()
    if fm:
        FALLBACK_MODELS = [m.strip() for m in fm.split(",") if m.strip()]
    # 备用通道（Qoder 账户额度等）。配了 api_key 才会启用
    if cfg.has_section("gateway.qoder"):
        FALLBACK_BASE_URL = cfg.get("gateway.qoder", "base_url",
                                    fallback="https://openapi.qoder.sh/api/v1/chat/completions").strip()
        FALLBACK_API_KEY = cfg.get("gateway.qoder", "api_key", fallback="").strip()
        FALLBACK_MODEL = cfg.get("gateway.qoder", "model", fallback=FALLBACK_MODEL).strip() or FALLBACK_MODEL
        global QODER_CLI_PATH
        QODER_CLI_PATH = cfg.get("gateway.qoder", "cli_path", fallback="").strip() or _detect_qoder_cli()


_load_config()

SYSTEM_PROMPT = (
    "你是 车载桌面系统 团队 团队代码的代码分析助手。用户给你一个 git 提交的信息和代码改动(diff)，"
    "请你用简洁的中文、通俗的语言，描述这个提交做了什么。要求：\n"
    "1. 一句话概括改动目的（修了什么 bug / 加了什么功能 / 改了哪块逻辑）。\n"
    "2. 点出改了哪些关键文件/类/方法，以及改动的本质（比如：把 X 从主线程移到子线程、调整了动画时长、修复了空指针）。\n"
    "3. 如果提交信息里有工单号或需求号（如 ISSUE-xxxx / ISSUE-xxxx / ISSUE-xxxx），保留它。\n"
    "4. 控制在 80 字以内，不要复述 diff 原文，不要说'这个提交'之类的套话。"
)

def git(*args):
    return subprocess.run(
        ["git", "-C", REPO, *args],
        capture_output=True, text=True, check=True,
    ).stdout

def load_cache():
    if os.path.exists(CACHE_FILE):
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    return {}

def save_cache(cache):
    os.makedirs(DATA, exist_ok=True)
    with open(CACHE_FILE, "w", encoding="utf-8") as f:
        json.dump(cache, f, ensure_ascii=False, indent=1)

def _call_once(base_url, api_key, model, base_payload):
    """向单个网关/模型发一次 chat completions 请求，返回文本；失败抛异常。"""
    payload = dict(base_payload, model=model)
    req = urllib.request.Request(
        base_url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    text = (body["choices"][0]["message"]["content"] or "").strip()
    if not text:
        # 某些模型会返回 200 但内容为空，视为失败，避免缓存空串
        raise RuntimeError(f"模型 {model} 返回空内容")
    return text


def call_llm(user_content, system=None, max_tokens=None, model=None):
    """多通道调用：主模型 -> 同网关换模型 -> 备用通道（Qoder），全失败抛最后的异常。"""
    base_payload = {
        "messages": [
            {"role": "system", "content": system or SYSTEM_PROMPT},
            {"role": "user", "content": user_content},
        ],
        "max_tokens": max_tokens or 300,
        "temperature": 0.3,
    }
    last_err = None
    # 主模型 + 同网关备选模型（429 / 5xx / 超时 / 空响应都降级）
    attempts = [model or MODEL]
    attempts += [m for m in FALLBACK_MODELS if m != attempts[0]]
    for m in attempts:
        try:
            return _call_once(BASE_URL, API_KEY, m, base_payload)
        except Exception as e:
            last_err = e
    # 备用通道 1：本机 qodercli（-p 非交互，走 Qoder 账户额度，PAT 经环境变量传入）
    if QODER_CLI_PATH:
        try:
            return _call_qoder_cli(user_content, system or SYSTEM_PROMPT,
                                   max_tokens or 300, FALLBACK_MODEL)
        except Exception as e:
            last_err = e
    # 备用通道 2：直连 OpenAI 兼容端点（配了 api_key 才启用）
    elif FALLBACK_API_KEY:
        try:
            return _call_once(FALLBACK_BASE_URL, FALLBACK_API_KEY, FALLBACK_MODEL, base_payload)
        except Exception as e:
            last_err = e
    raise last_err if last_err else RuntimeError("网关未配置")


def _call_qoder_cli(user_content, system, max_tokens, model):
    """通过本机 qodercli（-p 非交互）调用 Qoder 账户。PAT 经环境变量传入。"""
    env = dict(os.environ)
    if FALLBACK_API_KEY:
        env["QODER_PERSONAL_ACCESS_TOKEN"] = FALLBACK_API_KEY
    args = [QODER_CLI_PATH, "-p", "--tools", "", "--max-output-tokens",
            str(max_tokens), "-m", model]
    if system:
        args += ["--system-prompt", system]
    args.append(user_content)
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=180,
                           env=env, stdin=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:
        raise RuntimeError(f"qodercli 调用失败: {e}") from e
    text = (p.stdout or "").strip()
    if p.returncode != 0 or not text:
        raise RuntimeError(f"qodercli 返回空 (exit={p.returncode}): {(p.stderr or '')[:100]}")
    return text

def describe_commit(c):
    h = c["hash"]
    # 取 diff（限制大小）
    try:
        diff = git("show", "--format=", "--unified=2", h)
    except Exception:
        diff = ""
    if len(diff) > MAX_DIFF_CHARS:
        diff = diff[:MAX_DIFF_CHARS] + "\n...[diff 过长，已截断]..."

    user = (
        f"提交：{c['subject']}\n"
        f"作者：{c['author']}\n"
        f"改动文件（{len(c['files'])} 个，增{c['stat']['add']}删{c['stat']['del']}）：\n"
        + "\n".join("  " + f["path"] for f in c["files"][:15])
        + ("\n  ..." if len(c["files"]) > 15 else "")
        + f"\n\n代码改动(diff)：\n{diff}"
    )
    return call_llm(user)

def main():
    with open(COMMITS_FILE, encoding="utf-8") as f:
        data = json.load(f)
    commits = data["commits"]

    cache = load_cache()

    # 解析参数
    target_hash = None
    limit = None
    args = [a for a in sys.argv[1:]]
    i = 0
    while i < len(args):
        if args[i] == "--limit" and i + 1 < len(args):
            limit = int(args[i + 1]); i += 2
        else:
            target_hash = args[i]; i += 1

    todo = commits
    if target_hash:
        todo = [c for c in commits if c["hash"].startswith(target_hash)]
    if limit:
        todo = todo[:limit]

    done = 0
    for c in todo:
        h = c["hash"]
        if h in cache and cache[h].strip():
            continue  # 已有缓存，跳过
        try:
            desc = describe_commit(c)
            cache[h] = desc
            save_cache(cache)
            done += 1
            print(f"[{done}/{len(todo)}] {c['short']} {c['author']}: {desc[:60]}")
        except Exception as e:
            print(f"[跳过] {c['short']}: {e}", file=sys.stderr)

    print(f"\n完成。本次新生成 {done} 个，缓存共 {len(cache)} 个 -> {CACHE_FILE}")

if __name__ == "__main__":
    main()
