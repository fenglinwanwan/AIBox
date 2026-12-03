#!/usr/bin/env python3
"""扫描 CarLauncher 仓库的 git 历史，生成看板所需的结构化 JSON。

输出 data/commits.json:
{
  "repo": "...",
  "generated_at": "...",
  "since": "2026-10-01",
  "authors": { "名字": {"email": "...", "commits": N, "files": M, "modules": {...}} },
  "commits": [ { "hash", "short", "author", "email", "date", "subject", "body", "files":[...], "stat":{add,del} }, ... ]
}
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone

# 仓库路径：优先取命令行第一个参数，否则用默认值。
# 用法：python3 scan.py /path/to/your/repo
DEFAULT_REPO = "/home/deploy-user/归档/代码项目/dm/AIL/CarLauncher"
REPO = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_REPO

# 输出文件固定放在脚本同级的 data/ 下，避免和仓库路径耦合。
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "commits.json")

# 作者归一化：把同一个人用过的不同 git 用户名统一到一个规范名。
# 依据是邮箱一致或用户确认是同一人。键=原始名，值=规范名。
# 从外部 aliases.json 读取（脚本同级的 data/aliases.json），不存在则为空。
# 格式：{ "原始名": "规范名", ... }，例如 { "junliang.cai": "caijunliang" }
ALIASES = {}
_aliases_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "aliases.json")
if os.path.exists(_aliases_file):
    with open(_aliases_file, encoding="utf-8") as _f:
        ALIASES = json.load(_f)

def git(*args):
    return subprocess.run(
        ["git", "-C", REPO, *args],
        capture_output=True, text=True, check=True,
    ).stdout

def module_of(path):
    """把文件路径归到功能模块，用于判断分工。

    通用策略：按顶层目录自动归类。比如 src/main/java/... -> "src"，app/... -> "app"。
    顶层目录太散时，会统一归到"其他"；如需更细的归类，改这里即可。
    """
    path = path.strip("/")
    if "/" in path:
        top = path.split("/", 1)[0]
        return top
    return "其他"

def main():
    # 获取提交列表（全部历史，按月分组由前端处理）
    log = git("log", "--all", "--date=iso-strict",
              "--format=%x1e%H%x1f%an%x1f%ae%x1f%ad%x1f%s%x1f%b")
    commits = []
    authors = {}

    for block in log.split("\x1e"):
        block = block.strip()
        if not block:
            continue
        parts = block.split("\x1f")
        if len(parts) < 6:
            continue
        h, an, ae, ad, subject, body = parts[0], parts[1], parts[2], parts[3], parts[4], "\x1f".join(parts[5:])
        an = ALIASES.get(an, an)  # 归一化作者名，合并别名
        month = ad[:7]  # "2026-10"

        # 每个提交的文件 + 增删行数
        numstat = git("show", "--numstat", "--format=", h)
        files = []
        add = del_ = 0
        for line in numstat.splitlines():
            if not line.strip():
                continue
            f = line.split("\t")
            if len(f) != 3:
                continue
            a, d, path = f[0], f[1], f[2]
            # 跳过二进制（numstat 里二进制是 - -）
            if a == "-" and d == "-":
                files.append({"path": path, "binary": True})
                continue
            files.append({"path": path, "add": int(a), "del": int(d)})
            add += int(a); del_ += int(d)

        commits.append({
            "hash": h, "short": h[:8], "author": an, "email": ae,
            "date": ad, "month": month, "subject": subject, "body": body.strip(),
            "files": files, "stat": {"add": add, "del": del_},
        })

        # 汇总作者
        a = authors.setdefault(an, {"email": ae, "commits": 0, "files": set(), "modules": {}})
        a["commits"] += 1
        for f in files:
            a["files"].add(f["path"])
            m = module_of(f["path"])
            a["modules"][m] = a["modules"].get(m, 0) + 1

    # 按时间倒序
    commits.sort(key=lambda c: c["date"], reverse=True)

    # set 转 list，便于 JSON 序列化
    for a in authors.values():
        a["files"] = sorted(a["files"])
        a["modules"] = dict(sorted(a["modules"].items(), key=lambda x: -x[1]))

    out = {
        "repo": REPO,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "commit_count": len(commits),
        "authors": authors,
        "commits": commits,
    }

    import os
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=1)

    print(f"已生成 {OUT}: {len(commits)} 条提交, {len(authors)} 位作者")

if __name__ == "__main__":
    main()
