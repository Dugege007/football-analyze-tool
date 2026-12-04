# 服务器运维脚本（分析工具大陆站）

本目录存放大陆站 `/opt/football-data/ops/scripts/` 上使用的运维脚本。现网以文件拷贝落地，仓库保留同内容便于审阅与合并。

## 5DF 中断预留（P0，只记账不拉数）

- `source_outage.py`：中断旗标 `/opt/football-data/ops/status/source_outage.json` 的读写。可根据已有的 `quota_latest.json` 更新，不另打赔率或清单接口。连续两次鉴权/掉档失败才进入 `outage`；探测恢复只写 `recovery_candidate_at`，**不会自动清回 ok，也不会自动开跑补采**。
- `outage_ledger.py`：只读 plan、采集状态、只读库和救援队列，写出 `/opt/football-data/odds-data/5dollar/live/outage_ledger/`。11:10 即时盘与公司初盘分开记。默认窗口 14 天并含明天，可用 `--from` / `--to` 或按中断开始日扩窗。
- `quota_alert_wrapper.py`：在原有额度预警之后，用刚写好的 `quota_latest.json` 更新中断旗标。钩子失败只记日志，不改变预警退出码。
- `daily_health_check.py`：巡检会把 `http_*`、无状态、缺清单算进缺口。若旗标为中断，5DF 采空改报「预期中断」，InferSports、备份、磁盘等仍按原规则报。

属主必须是 `football:football`。回退办法见仓库外纪要 `odds-data/research/5df-outage-backfill-reserve-20261204/ROLLBACK-P0.md`。
