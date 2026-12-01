# football-rescue-consume

现网 `football-live-capture` 只会把漏掉的目标写入 `rescue_queue/pending`，不会消费队列。这两个单元补上常设消费定时器：每 15 分钟跑一轮 `rescue_worker.py`。工人自己会避开 11:00–11:20、14:55–15:15、21:55–22:15，以及下一 due 目标前 15 分钟。

`live|rule_1110` 漏采走 R-O：只读 5DF 接口的 `opening` 字段，写入 `point=open` / `source=5df_live_opening`。不得用即时盘或 hist 首跳冒充初盘。

安装（合并本 PR 并在落地机拉到默认分支之后，不要在未合并前改现网）：

```bash
install -m 644 deploy/systemd/football-rescue-consume.service /etc/systemd/system/
install -m 644 deploy/systemd/football-rescue-consume.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now football-rescue-consume.timer
```
