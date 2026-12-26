# 前向实时采集（live-capture-mid-close）

脚本为 `scripts/live/live_capture.py`，回归测试见 [test_live_capture.py](../../scripts/live/test_live_capture.py)。
在仓库根目录运行 `python scripts/live/live_capture.py daemon` 启动常驻进程。
`ensure-daemon` 幂等拉起，通过文件锁限制实例数。先核对下方写入路径，再启动采集。

## 目标时刻（每场竞彩）
| phase | phase_variant | 目标 | odds_snapshot (channel, point) |
|---|---|---|---|
| mid | rule | 例外场 = 竞彩日 15:00；其余 = 开赛−8h（精确到分钟） | (rule, mid) |
| close | rule | 例外场 = 竞彩日 22:00；其余 = 开赛−1h | (rule, close) |
| mid | real | 仅例外场：开赛−8h | (actual, t8) |
| close | real | 仅例外场：开赛−1h | (actual, t1) |
| live | rule_1110 | 竞彩日 11:10 抓取，保留内部计划标识 | 仅用 `opening` 补缺失的 `(rule, open)`，不写即时价，不删除旧 `rule_1110` 行 |

- 例外场 = 有竞彩编号、属于竞彩日 D、开赛 ≥ D 23:00（`exception_rule=jc_code_ge_2300`，无 11:30 上限）。
- 目标由后端 `app/collection_schedule.py`（`rule_targets` / `phase_exception` / `actual_targets` / `jingcai_date_from_code`）算，和 `/dispatch/pending` 用的是同一组函数。`/dispatch/pending` 读的是现网库，新竞彩日的场不在库里，所以场次清单改从 5DF `/v1/chinasportslottery?types=jingcailottery` 取（自带 fixture id），竞彩日只按编号归属。库里已有的场会交叉核对（`plan` 输出 `dispatch_cross_check`）。
- 开赛时间用 5DF 的（`kickoff_source=5df`）。5DF 给出整 12:00 的场标 `kickoff_placeholder_5df_1200_unverified`，因为手里没有竞彩官方时间可以对照。

## 调度
- 每 60 秒跑一轮 `tick`：今天的清单每 60 分钟刷新一次（2 次 CSL 调用），明天的每 120 分钟刷新一次，10:50 强制刷新一次。目标 T 落在 [T−2min, T+10min] 内就抓一次。同一场同一时刻到点的几个目标合并成一次 `/odds` 调用。抓完立刻入目标库，再更新汇总。
- 轮询 60 秒只是检查本地计划，不调 API。所以 fetched_at 通常落在 T−2…T−1 分钟，不晚于决策时点。11:10 这种集中到点的时刻，按 2.5 秒间隔排队，最后几场会晚到 T+1~3 分钟。
- 过了 T+10min 还没抓到的目标记 `missed`，并 **R-C 入队** `rescue_queue/pending/`（不调 API）。补救规则全集见 `schema/v2_0-live-miss-rescue-rules.md`。执行路径：
  - `capture --allow-late`：落 staging 标 `late`，**不入库**（旧口径，仅演练）。
  - **`asof-backfill`（2026-10-09 拍板，= R-A）**：用 5DF `/odds/history` 取 **as-of≤T** 最近一次赛前亚盘变化，写入 `odds_snapshot` 的 `channel=rule point=mid|close`，`source=5df_hist_asof`。**禁止**把 T 之后的即时盘当规则中盘/临盘。详见 `schema/v2_0-mid-rule-asof-backfill.md`。
    ```
    python scripts/live/live_capture.py asof-backfill --date 2026-10-09 --missed-mid-rule
    python scripts/live/asof_backfill_mid_rule.py --date 2026-10-09 \
        --target-key '2026-10-09|五001|mid|rule' --target-key '2026-10-09|五002|mid|rule'
    ```
  - **多日缺口扫描**（S17+）：`gap-scan --days 7`（默认回溯 7 天）对照 plan + state + 目标库快照，应采未采幂等入队。
  - **自动 worker 消费队列**：`rescue-consume`（让路窗与 11:00–11:20 禁发；due 前 15min 避让；日上限 40）。队列说明见 `rescue_queue/README.md`；口径卡 `schema/v2_0-live-miss-rescue-rules.md` §7。
  - **ensure-daemon 恢复后**：先 `gap-scan` 再空闲窗 `rescue-consume`（**不要**塞进 tick 热路径）。
  - **补救默认（2026-10-09 再拍）**：approx 中盘 **120**min / 临盘 **60**min；开赛后 >3h 仍 as-of 写入规则格（`sim_ok/features_ok=true`），仅 `recommend_live_ok=false`；过远首开默认可标（`far_open`）采纳，方案可降权。见 `schema/v2_0-live-miss-rescue-rules.md`。
- 健康：`logs/heartbeat.json`（每轮覆盖）、`logs/health.jsonl`（事件）、`logs/call_log.tsv`（每次 API 调用及剩余额度）、`logs/missing_mapping.jsonl`、`logs/ingest_undo.jsonl`（每次写库前的旧值，供回滚）。
- 日汇总：`summary/<竞彩日>.md|json`。每次抓取后更新，次日 12:05 再出一次终版。

## 赛前积分榜快照

实时采集的每一轮 `tick` 在处理完到点赔率之后，调用 `scripts/live/prematch_standings.py`。常驻进程是 `scripts/live/live_capture.py daemon`，看门狗用同一脚本的 `ensure-daemon` 拉起；定时唤醒如果只跑一轮，跑的也是这个 `tick`。这一步不另起任务。

数据来自 5DollarFootballAPI（仓库里简称 5DF）的 `GET /v1/standings?league=`。同一联赛的多场比赛合并成一次请求，用来节省接口额度。同一联赛六十分钟内不重复请求；这段时间里新出现、且尚未开赛的场次，沿用刚才那次拉取的结果。

写入选定目标库的正式名次字段：`stats.rank_home`、`stats.rank_away`、`stats.source_rank`、`stats.as_of_rank`。来源固定为 `5df_standings`，表示 5DF 积分榜。`as_of_rank` 是这次拉取的时刻，使用带 `+08:00` 的北京时间，不是赛季名称，也不是开赛时刻。同一条观测同时写入 `stats_obs`，`kind` 为 `rank`，载荷里保留名次、已赛场次、胜平负、进球、失球和积分。

只接受拉取时刻早于该场开赛时刻的积分榜。开赛之后不再写入，也不用后来的积分榜覆盖已经保存的赛前名次。开赛前，如果库里已有本次采集写下的赛前快照，新的一次更晚的拉取可以覆盖它，以开赛前最后一次为准。手工底座或其他来源已经写下的名次不会被覆盖。已经开赛或已经完赛、但名次仍为空的场次，不会用今天的积分榜回填。这些接口没有「截至开赛当时」的日期参数，历史名次不能靠当前积分榜补；公开仓里的历史探测脚本 `scripts/backfill/af_step2.py` 只落 JSON，不写名次列。完整一场历史补数队列不在公开仓里，同样不得把当前积分榜写进历史场次。

国家队赛事没有联赛积分榜。5DF 若返回 `standings_not_available`，两队名次留空，来源仍记为 `5df_standings`，观测状态为不可得，原因代码是 `no_standings`（这项赛事没有积分榜）。数据表按既有空态显示「无法获取」。不填写国际足联排名，因为 5DF、BSD 和 API-Football 都不提供这个排名。

这一步结束之后写入阶段标记 `live.prematch_standings`。没有可写场次也记成功；接口失败记失败。标记带完成时刻。

## 落盘
- 原始：`all/<竞彩日>/<fixture>_<抓取时刻>_<phase-variant>.json`（完整 `/odds` 响应加 `_meta`），平博亚盘切片另存 `pinnacle_ah/<竞彩日>/`（口径卡 §7 路径）。
- 归一化：`staging/<竞彩日>.jsonl`（只追加），`staging/<竞彩日>.csv`（汇总时由 JSONL 去重导出）。
- 清单：`csl/<竞彩日>.json`（含历史快照）、`plan/<竞彩日>.json`；状态：`state/captured_*.json`、`state/ingest_*.json`。

## 规则盘投影（2026-12-08）

`ingest` 在本批成功写入 `odds_snapshot` 的 rule 通道（open／mid／close，含 11:10 补上的初盘）之后，同一事务里把 **平博＋澳门** 投影到 `odds_asian` 与 `odds_euro_home`。

- 正常投影只 INSERT 缺失键 `(match_id, book, phase)`，永不 UPDATE 已有行。
- 临盘到齐后，正负号校验可能拦下已入库的中盘。投影开启时，撤回 `5df_live` 的规则亚盘中盘快照会在同一事务内撤销其平博或澳门自动投影。只有 `snapshot_rule_project` 的来源记录（含快照编号和时间）、盘口、水位、水位来源与截断标记均与原快照投影完全相同才撤销。保留人工盘、人工改值或加注、其他来源和其他阶段，不扫描历史孤立行。
- `ingest` 返回的 `rule_odds.retracted_asian_mid` 记录本批撤销的自动投影数。原行保留在 `logs/ingest_undo.jsonl` 的 `delete_odds_asian` 操作中。关闭投影后仅撤回快照，不改规则盘。
- 亚盘 `handicap = −snapshot.line`（库内正数＝主让，0 仍是 0），水位原样。
- 欧盘 `home_win／draw_win／away_win` 等于快照三项，原样。来源记 `snapshot_rule_project`。
- 默认排除占位场（`2026-10-08|四001`、`raw_path` 以 `all/x.json` 结尾、`fixture_id=1`）和 `orientation=unverified`。盘口为空的行也不写入。
- 投影之后核对本批这些场次：快照里应投影的 rule×phase，规则盘表也要有行。缺了就写 `logs/rule_odds_gaps_<竞彩日>.json`，`ingest` 退出码 1，`live.open_batch`／`live.mid_batch`／`live.close_batch` 记 fail。不能把这批记成成功。
- `summary` 增加「规则盘齐套」：按竞彩日列出平博／澳门缺的机构与阶段。投影开关打开且存在「快照有、规则盘没有」时，`live.day_summary` 与 `live.rule_odds` 记 fail，`summary` 退出码 1。`stage_marks.check --profile live` 看到这些 fail 就非 0。标记还没写出时（旧进程）不因此失败。
- **不要**打开 `DUAL_WRITE_ODDS_ASIAN`。那个开关一开，采集会拒绝运行。

### 如何回退

1. 在运行采集的环境把 `PROJECT_RULE_ODDS_FROM_SNAPSHOT=0`（或 `false`／`no`／`off`），重启 `live_capture.py daemon`。之后只写 `odds_snapshot`，不再投影，批次也不再因缺规则盘而失败。日汇总仍列出缺口，但开关关闭时不把汇总判失败。
2. 未设置或空值都是开启。要恢复投影，删掉这个变量或设为 `1`，再重启 daemon。
3. 已经投影进去的新行不会自动删。确认要撤掉时，只删来源为 `snapshot_rule_project` 的行（分析师在备份之后执行，本仓库不替正式库跑）：

```sql
DELETE FROM odds_asian
 WHERE json_extract(extras_json, '$.source') = 'snapshot_rule_project';
DELETE FROM odds_euro_home
 WHERE src = 'snapshot_rule_project';
```

4. 手工全机构补投影仍可用 `api/scripts/sync_odds_asian_from_snapshot.py` 的 `sync-rule`（现在连欧盘一起只补缺失键）。它默认拒绝写现网，而且仍然要求 `DUAL_WRITE_ODDS_ASIAN=1` 才允许 `--i-know-this-is-production`。日常采集不要走这条，也不要为了它打开双写开关。

### 部署到采集机（124.221.56.38）时

云端只交代码、测试和 PR，不连这台机器，也不改大陆站正式库，也不改个人站。分析师合并后在采集机上：

1. 拉包含本改动的版本，确认进程用的就是这份代码。
2. 确认环境里 `DUAL_WRITE_ODDS_ASIAN` 不是 1。`PROJECT_RULE_ODDS_FROM_SNAPSHOT` 不设或设为 1。
3. 重启 live daemon（`ensure-daemon` 或先停掉 `logs/daemon.pid` 再拉起）。不要动个人站 81.70.76.42／duhongbo.com。
4. 若某竞彩日的 snapshot 已经有平博／澳门 rule 行、规则盘还没有：等该日再次入库会只补缺失键；也可以在备份之后对该日执行一次 `ingest --date <竞彩日>`。这不是扩大 5DF 补数来源。10／11 月那种历史大洞仍用单独的补数兜底，不要靠打开旧双写开关。
5. 若 `odds_euro_home` 还没有 `draw_win／away_win／src／extras_json`，首次投影会加上这四列（可空，不改旧行）。2026-11-26 研究副本里这几列已经在，同源正式库会跳过加列。

## 入库目标与检查
- `ingest --db` 指定本次目标。默认先用显式 `V2D3_DB_PATH`，没有设置时按合并状态选择。未合并选 `MA_API_ROOT/data/v2d3/app.db`，已合并选 `APP_DB_PATH`。默认 `MA_API_ROOT` 为仓库的 `api` 目录。
- 检测到 `MA_API_ROOT/data/FORMAL_MERGED.flag` 或 `FORMAL_MERGED=1` 即为合并模式。只有在该模式下，解析后的路径等于正式库时才可写正式库。其他目标必须是独立的 `…/v2d3/app.db`，正式库硬链接也会拒绝。
- `DUAL_WRITE_ODDS_ASIAN` 开启时拒绝入库。投影与入库使用同一连接。配置自检只能提示路径和开关，入库还会检查实际目标。
- 有新行要写时，先用 sqlite backup 备份到 `backups/`（保留最近 24 份，外加每天第一份），然后在一个事务里 upsert。键 = `(match_id, book, market, channel, point)`，也就是 场次+公司+市场+phase+variant。内容没变就不写（幂等）。同一个键上已有非 live 来源的行时保留原行，不覆盖，记 `conflict_non_live_row_kept`。
- 行字段：`source=5df_live`、`water_src=actual`、`recorded_at=fetched_at`、`target_at`、`line` 用 5DF 记法（负数=主让，和现有快照一致，接口层会取反）。`extras_json` 存 `capture=own, odds_source=live, phase, phase_variant, label, fetched_at, target_at, fetch_lag_min, tick_age_rule=live_fetched_at, phase_target=exact_minute, exception_rule, orientation, open_api{…}, raw_path, raw_sha256`。
- 入库前校验：
  - 水位要在 0.50–1.50 之间（亚盘、大小球的港赔），不在范围内拒收。
  - 赛中已有报价的行拒收。
  - 抓取时刻减目标时刻应在 −15 至 +10 分钟内，标记为 `late` 的行仍拒收。
  - 正负号：用后端 `validate_ah_sign.check_rows`。open 取 5DF opening，mid/close 取我们的规则快照，平手不判。单场命中送人工复核；「公司 × 来源 × 中盘」整批反号超过 20% 就整批拦下。中盘入库时临盘还没抓到，所以这次校验在临盘到点后才真正生效；已经入库、事后被拦下的中盘会从目标库撤下，staging 保留。
  - 主客方向：和目标库场次的队名或 team_aliases 比对，判断为相反就把线取反、主客对调。对不上的标 `unverified`。
- 目标库里没有这场比赛 → 记 `no_replica_match`，下一轮再试。`--create-missing-matches`（或 `LIVE_CAPTURE_CREATE_MATCHES=1`）可以按 5DF 在目标库里补一条 stub 场次，**默认关，需要用户批准后才能开**。竞彩日 `matches` 行不走这个开关，由 `api/scripts/build_jc_match_rows.py` 的 `ensure-daemon` 按其配置写入（见 `docs/ops/jc-match-rows-ensure.md`）。


## 命令
```
# 在仓库根目录按需选择命令。先用 check-config 核对路径。
python scripts/live/live_capture.py check-config
python scripts/live/live_capture.py ensure-daemon      # 看门狗：没在跑就拉起
python scripts/live/live_capture.py status --date 2026-10-09
python scripts/live/live_capture.py plan --date 2026-10-09
python scripts/live/live_capture.py ingest --date 2026-10-09 --dry-run
python scripts/live/live_capture.py summary --date 2026-10-09
python scripts/live/live_capture.py gap-scan --days 7 --dry-run   # 多日缺口（只报告）
python scripts/live/live_capture.py gap-scan --days 7            # 入队 pending
python scripts/live/live_capture.py rescue-consume --dry-run     # 空闲窗消费（演练）
python scripts/live/live_capture.py rescue-consume --max 8       # 真正 asof（含 R-D 晚补）
# 停止前核对 $ODDS_DATA_DIR/5dollar/live/logs/daemon.pid 与运行进程的身份。
```

## 12:00 占位 / 改期（2026-10-08 18:3x 上线，决议第 3 条 + 18:22 补充 + 18:23）
- 5DF 整 12:00 → `kickoff_placeholder_suspect`。这类场（`placeholder_ever` 粘住）另加 D 日 15:00 / 22:00 目标：快照 `channel=pending`、`point=d1500|d2200`，`extras.phase_pending=true`、`phase=null`，不进 `v_odds_asian_rule`。
- 开赛确认后（改成非 12:00 → 确认时刻取发现时刻；5DF 状态已开赛 → 取开赛时刻；或 `state/kickoff_confirm.json` 人工确认，须带 `confirmed_at`），下次入库按「到目标时刻为止已公布的开赛时间」写 `phase_assigned`（如 `["close|rule"]`）；确认晚于目标 → `phase_assign_late=true`（live 台账不计命中，hist 只作参考）。
- 由占位开赛推出的目标（例外场规则列、真实列、非例外场中盘/临盘）`features_ok=false`；开赛确认且时间没变才转 true；变了 → `superseded_by_kickoff_change=true`。11:10 不受影响。
- 每次刷新比开赛时间：变了 → `kickoff_rev+1`，`plan.kickoff_log` 与 `logs/kickoff_changes.jsonl` 记 `kickoff_original / kickoff_from / kickoff_actual / detected_at`；`postponed_announced_at` 一律留空，`postpone_ts_unknown=true`；发现时刻只记作公布上界 `kickoff_known_by`。还没到的旧目标作废（`targets_superseded`），新目标 key 带 `|k<rev>`。
- **开赛提前空档补抓**（决议 18:36）：新目标尚未到 → 丢掉旧目标只抓新目标；新目标已过窗口 → 立刻补抓一次（`target_at=发现时刻`、`planned_target_at=理论新目标`、`catchup=true`、`phase_assign_late=true`，live 不计命中；事件 `catchup_on_discovery`）；旧目标已抓过的保留在 state；已开赛则无法补抓（`new_target_already_past`）。发现时刻只用来调度，不当 `postponed_announced_at`。
- **0.3.20 入库字段**：`odds_snapshot.extras_json` 必写 `phase_pending` / `features_ok` / `phase_assign_late`（bool）；`matches.kickoff_rev`（无列则 ALTER 加上）+ `match_meta.extras_json.kickoff_rev`。后端读快照 extras / matches.kickoff_rev，不读 state。
- 推迟作废：`postpone_void_hours=24`、`postpone_void_src=OE67/2018-art11`，`void_postponed = 开赛比原定晚 > 24h`（原定本身是占位的不算推迟）。
- 赛程状态写在比赛行，不靠解析 `kickoff_log`。从竞彩列表消失、又不能区分推迟或取消时，`schedule_status=other`，证据 `dropped_from_csl`，这场仍按原编号留在计划里，不再给它排新的采集目标。来源写明取消或推迟时才记 `cancelled` 或 `postponed`。同一编号的开赛时刻变动超过 20 分钟时记推迟，并写入 `kickoff_original` 与 `kickoff_actual`。不超过 20 分钟的未公告变动只增加 `kickoff_rev`。计划刷新和入库都会把这些字段写入选定的目标库。
- 前一竞彩日还有未确认占位场时（开赛后 3 小时内），继续每小时刷新 CSL 等确认；刷新中开赛时间/确认状态有变且已有 staging 时，会重跑一次入库以更新 extras。
