#!/bin/sh
# arr_maintainer.sh — DSM 任务计划的入口包装
# 由「控制面板 → 任务计划」以 root 定期调用，日志追加到 arr_maintainer.log
BASE=/volume1/docker/mediaserver
LOG="$BASE/scripts/arr_maintainer.log"

# 简单日志轮转：超过 5 MB 就滚动一次
if [ -f "$LOG" ] && [ "$(wc -c < "$LOG")" -gt 5242880 ]; then
    mv -f "$LOG" "$LOG.1"
fi

python3 "$BASE/scripts/arr_maintainer.py" >> "$LOG" 2>&1
