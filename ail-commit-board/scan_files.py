#!/usr/bin/env python3
"""扫描 CarLauncher 仓库的 git 历史，产出文件维度统计 data/files.json。

给「模块热点 / 技术债地图」用。与 scan.py（提交维度）互补：
  - 一次遍历 git log --all --numstat，按文件路径聚合
  - 每个文件统计：改动次数、增删行、涉及作者、提交类型分布、最近改动时间、月度活跃

输出 data/files.json:
{
  "repo": "...", "generated_at": "...", "file_count": N,
  "files": [
    { "path", "commits", "add", "del",
      "fix": N, "new": N, "mod": N,           # 提交类型计数（类型见 commit_type_of）
      "authors": [..], "authors_count": N,
      "first": "YYYY-MM-DD", "last": "YYYY-MM-DD",
      "months": { "2026-04": N, ... }          # 月度改动次数
    }, ...
  ]
}

用法：python3 scan_files.py [/path/to/your/repo]
"""
import json
import os
import subprocess
import sys
from datetime import datetime, timezone, date as _date

DEFAULT_REPO = "/home/deploy-user/归档/代码项目/dm/AIL/CarLauncher"
REPO = sys.argv[1] if len(sys.argv) > 1 else DEFAULT_REPO

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "files.json")

# 作者归一化，与 scan.py 保持一致
ALIASES = {}
_aliases_file = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "aliases.json")
if os.path.exists(_aliases_file):
    with open(_aliases_file, encoding="utf-8") as _f:
        ALIASES = json.load(_f)


def commit_type_of(subject):
    """复用看板前端的提交分类规则：fix / new / mod，其余归 ''(其他)。"""
    s = subject.strip().upper()
    if s.startswith(("FIX", "修复")):
        return "fix"
    if s.startswith("NEW"):
        return "new"
    if s.startswith("MODIFY"):
        return "mod"
    return ""


RELAPSE_WORDS = ("再次", "反复", "又出现", "回退", "revert", "again", "still", "复现", "再修复", "补充修复", "二次", "仍存在", "仍未")

def debt_index_of(fix_list):
    """复燃指数：综合 fix 次数、时间跨度、治标嫌疑、多人轮番修。

    治标嫌疑 = 相邻 fix 间隔 < 7 天的对数 + subject 命中「再次/回退/revert」等词数。
    指数越高越像「同一处反复出问题」的技术债热点。fix 为空时指数为 0。
    """
    if not fix_list:
        return {"score": 0, "fix": 0, "span_months": 0, "relapse": 0, "fix_authors": 0}
    dates = sorted(l["d"] for l in fix_list)
    span_months = len({d[:7] for d in dates})
    # 相邻 fix 间隔 < 7 天 -> 修完很快又出问题（治标嫌疑）
    close_pairs = 0
    for i in range(1, len(dates)):
        try:
            a = _date.fromisoformat(dates[i - 1])
            b = _date.fromisoformat(dates[i])
            if (b - a).days < 7:
                close_pairs += 1
        except ValueError:
            pass
    # subject 里的「再次修复」类关键词
    kw = 0
    for l in fix_list:
        s = (l["s"] or "").lower()
        if any(w in s for w in RELAPSE_WORDS):
            kw += 1
    relapse = close_pairs + kw
    fix_authors = len({l["a"] for l in fix_list})
    n = len(fix_list)
    score = round(n + relapse * 2.0 + span_months * 1.5 + max(0, fix_authors - 1) * 0.5, 1)
    return {"score": score, "fix": n, "span_months": span_months,
            "relapse": relapse, "fix_authors": fix_authors}


def main():
    # 一次遍历所有提交，格式：%x1e 分隔提交，%x1f 分隔字段
    # 字段：hash, author, date, subject, numstat(每行 "add\t del\t path")
    fix_lists = {}  # path -> [{h,d,s,a}] fix 提交明细（供「反复出问题」深挖用）
    log = subprocess.run(
        ["git", "-C", REPO, "log", "--all", "--numstat",
         "--format=%x1e%H%x1f%an%x1f%ad%x1f%s", "--date=short"],
        capture_output=True, text=True, check=True,
    ).stdout

    files = {}  # path -> 聚合信息

    for block in log.split("\x1e"):
        block = block.strip()
        if not block:
            continue
        # 第一行是提交头，后续行是 numstat
        lines = block.splitlines()
        if not lines:
            continue
        head = lines[0].split("\x1f")
        if len(head) < 4:
            continue
        _hash, author_raw, date, subject = head[0], head[1], head[2], "\x1f".join(head[3:])
        author = ALIASES.get(author_raw, author_raw)
        ctype = commit_type_of(subject)
        month = date[:7]  # "2026-10"

        for line in lines[1:]:
            line = line.strip()
            if not line:
                continue
            parts = line.split("\t")
            if len(parts) != 3:
                continue
            add_s, del_s, path = parts[0], parts[1], parts[2]
            f = files.setdefault(path, {
                "path": path, "commits": 0, "add": 0, "del": 0,
                "fix": 0, "new": 0, "mod": 0,
                "authors": set(), "first": date, "last": date,
                "months": {},
            })
            f["commits"] += 1
            if add_s.isdigit():
                f["add"] += int(add_s)
            if del_s.isdigit():
                f["del"] += int(del_s)
            if ctype:
                f[ctype] += 1
            if ctype == "fix":
                fix_lists.setdefault(path, []).append(
                    {"h": _hash[:8], "d": date, "s": subject, "a": author}
                )
            f["authors"].add(author)
            f["months"][month] = f["months"].get(month, 0) + 1
            # first/last 按字符串日期比较（YYYY-MM-DD 可直接比）
            if date < f["first"]:
                f["first"] = date
            if date > f["last"]:
                f["last"] = date

    # 转成可 JSON 序列化的列表，附排序用的派生字段
    out_files = []
    for f in files.values():
        f["authors"] = sorted(f["authors"])
        f["authors_count"] = len(f["authors"])
        f["months"] = dict(sorted(f["months"].items()))
        fl = fix_lists.get(f["path"], [])
        f["debt"] = debt_index_of(fl)
        out_files.append(f)

    # fix 提交明细快照（供「反复出问题」深挖接口用）
    fix_hist = {
        "repo": REPO,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "files": [
            {"path": p, "fix_list": lst}
            for p, lst in sorted(fix_lists.items(), key=lambda kv: -len(kv[1]))
        ],
    }

    out = {
        "repo": REPO,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "file_count": len(out_files),
        "files": out_files,
    }

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(out, fh, ensure_ascii=False, indent=1)
    fix_hist_path = os.path.join(os.path.dirname(OUT), "fix_history.json")
    with open(fix_hist_path, "w", encoding="utf-8") as fh:
        json.dump(fix_hist, fh, ensure_ascii=False, indent=1)

    print(f"已生成 {OUT}: {len(out_files)} 个文件")
    print(f"已生成 {fix_hist_path}: {len(fix_hist['files'])} 个有 fix 记录的文件")


if __name__ == "__main__":
    main()
