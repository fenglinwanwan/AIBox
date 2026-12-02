#!/bin/bash
# 同事改动撞车巡检 —— cron 入口。
# 固定用 deploy-user 身份跑：仓库属主是 deploy-user，root 跑 git 会因 dubious ownership 直接失败，
# 而且产物目录会被 root 污染（jiradailyreport 栽过一次，见 memory: jira-daily-report-tool）。
#
# cron（deploy-user 用户）：
#   30 9,14,18 * * 1-5  /path/to/impact-board/sync_run.sh
set -u
DIR="/path/to/impact-board"
LOG_DIR="$DIR/reports"
mkdir -p "$LOG_DIR"
LOG="$LOG_DIR/sync-cron.log"
LOCK="$DIR/.sync.lock"

# 同一时刻只跑一个实例（cron 三条时间线不重叠，但手动跑+定时跑可能叠加）
exec 9>"$LOCK"
if ! flock -n 9; then
  echo "$(date '+%F %T') [skip] 上一个巡检还在跑" >> "$LOG"
  exit 0
fi

# git 可能拉起编辑器/分页器：cron 没有 tty，必须关掉
export GIT_TERMINAL_PROMPT=0
export GIT_EDITOR=true
export GIT_PAGER=cat
export PAGER=cat
export LANG=C.UTF-8
export LC_ALL=C.UTF-8
cd "$DIR" || exit 2

echo "==== $(date '+%F %T') 开始巡检 ====" >> "$LOG"
if [ "$(id -u)" -eq 0 ]; then
  sudo -u deploy-user -H python3 -I sync_report.py >> "$LOG" 2>&1
else
  python3 -I sync_report.py >> "$LOG" 2>&1
fi
rc=$?
echo "==== $(date '+%F %T') 结束 rc=$rc ====" >> "$LOG"
# 日志超过 2MB 自动截断（只留最近 1000 行）
if [ "$(stat -c%s "$LOG" 2>/dev/null || echo 0)" -gt 2097152 ]; then
  tail -n 1000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi
exit $rc
