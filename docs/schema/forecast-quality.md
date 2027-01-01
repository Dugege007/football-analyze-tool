# 历史复盘 · 不完整资料的分级使用

[预测工作台](forecast-lab.md) · [FAT-021](analysis-tool-tasks.md#fat-021)

沿用本页的历史输入时，可另用[自适应预测](forecast-adaptive.md)补来源、估算缺失项和按日学习权重。

已有材料可以分开用。缺少竞彩时使用已知机构，缺少让球时只看胜平负。没有任何报价时保留历史胜平负参照和球队估计。没有可靠收件时间的历史比分只用于复核。它们不修改旧实验或默认策略。

## 一次运行

在项目根目录使用已安装 API 依赖的 Python。将下面的虚构样例保存为本机 `data/quality-input.json`，选一个没有占用的输出文件名。

```powershell
python api/scripts/forecast_quality.py --input data/quality-input.json --out data/quality-result.json
```

```json
{
  "mode": "history",
  "params": {"weights": [0, 0.5, 1], "minimum": 1, "ridge": 2, "team_prior": 4, "global_prior": 9},
  "rows": [
    {
      "key": "demo-1", "fixture": "game-a", "day": "2024-03-01", "kickoff": "2024-03-01T18:00+08:00",
      "home": "alpha", "away": "beta", "group": "partial", "quote": null,
      "result": {
        "key": "demo-1", "fixture": "game-a", "kickoff": "2024-03-01T18:00+08:00", "home": "alpha", "away": "beta",
        "kind": "single", "goals": [2, 1], "received": "2024-03-01T21:00+08:00",
        "source": "fictional-score", "digest": "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
      }
    },
    {
      "key": "demo-2", "fixture": "game-b", "day": "2024-03-02", "kickoff": "2024-03-02T19:00+08:00",
      "home": "alpha", "away": "gamma", "group": "early",
      "quote": {"fixture": "game-b", "received": "2024-03-02T17:50+08:00", "source": "fictional-batch",
        "digest": "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb",
        "odds": {"bet365": [2.0, 3.1, 3.8], "william": [2.1, 3.0, 3.6]}, "line": 1},
      "result": {
        "key": "demo-2", "fixture": "game-b", "kickoff": "2024-03-02T19:00+08:00", "home": "alpha", "away": "gamma",
        "kind": "verified", "goals": [1, 1], "received": "2024-03-02T21:00+08:00", "cleared": "2024-03-02T23:30+08:00",
        "source": "fictional-verified", "digest": "cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc"
      }
    }
  ]
}
```

示例中第二场没有足够的历史市场数据，仍能得到基础胜平负和让球分布。第一场只有单源结果，可通过第二场的 `three.teams` 看到权重影响。参数只示范文件形状。

## 转录和分级

- 每场一条。`key` 和 `fixture` 分别唯一。日期按北京时间，所有时刻都须附时区。球队标识须跨日一致。缺球队标识的一侧写 null，回落到整体胜平负分布。补核时先按赛事、日期、编号和主客核对身份，比分不能参与匹配。
- `group` 保存样本来历，包括迟到、缺机构等。输入方需核对来源原件、实际接收时刻、报价同批、版本和研究窗口。程序检查引用、摘要格式及是否早于开球，不自行鉴定原始来源或认定正式赛前资格。冲突、取消、退款和无结果的 `result` 写 null，保留概率且不计分。
- `quote` 整体可空。只提供同批可用的十进制胜平负，按主、平、客顺序，可选键为 `pinnacle`、`macau`、`crown`、`bet365`、`william`。不补齐不存在的机构。每家先幂次去水，再等权。让球 `line` 按四分之一球的整数倍，正值主让，可空。只算概率，不模拟未知水位下的交易。反解失败时保留三态并记录原因。
- `result` 复写相同身份和开球字符串，含实际比分、来源和原始 SHA-256 摘要。已核 `verified` 必须带 `cleared`，只在核准后使用。单源 `single` 需有实际收件凭据，按指定权重训练。仅供复查的 `review` 用本次收到原件的时刻，始终不训练。后两种均不能填写 `cleared`。只有最终更正值时不要将早期收到旧值的时刻赋给更正值。
- 每日零点冻结。只用较早比赛日、已收到且开球后至少四小时、已满足相应核准条件的记录，所有时钟须严格早于冻结。权重在 0 到 1 之间，必须含零权重对照。每场只计一次。评价保留所有有结果样本，分层同场比较，训练权重不影响评价权重。

## 读结果

`forecast-quality/1` 是独立的历史 JSON，不导入正式预测簿或页面。每个 `runs` 元素有训练量、逐场概率、负对数损失、分层汇总和与零权重的同场差。优先看 `vs_zero.verified`。其中 `common` 为相同场次，`delta` 为当前减零权重，负值表示损失减小。`new` 与 `lost` 单列。无共同样本或出现无限损失时不提供差值。勿直接相减分母不同的整组均值。

- `three` 的顺序为主胜、平、客胜，`five` 的顺序为主队全输、半输、走、半赢、全赢。
- `global` 以 `global_prior` 份等概率先验平滑此前三态计数。`teams` 分别对两队同主客角色的计数加入 `team_prior` 份全局先验，再对双方分布取均值。
- `market` 只用实际报价。`calibrated` 与 `tilt` 分别沿用工作台的市场校准、条件净胜幅度方法。达到 `minimum` 份可用历史市场权重后拟合，`ridge` 为正则化强度。无有效胜者时不做幅度修正。
