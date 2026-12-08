-- odds_euro_home 补齐欧盘三项与来源。旧行只有主胜；新列可空，不改已有数值。
-- 日常投影把 snapshot 规则通道的平博／澳门欧盘原样写入这三列。
-- SQLite 不能 ADD COLUMN IF NOT EXISTS。重复执行时由 api/app/db.py 的 apply_sql_idempotent
-- 忽略 duplicate column。采集进程里若列已在，也会跳过。
-- 回滚：停止写入这四列即可。旧客户端只读 home_win 仍然兼容。本文件不写任何比赛数据。

ALTER TABLE odds_euro_home ADD COLUMN draw_win REAL;
ALTER TABLE odds_euro_home ADD COLUMN away_win REAL;
ALTER TABLE odds_euro_home ADD COLUMN src TEXT;
ALTER TABLE odds_euro_home ADD COLUMN extras_json TEXT;

INSERT OR IGNORE INTO schema_migrations (version, note)
VALUES (
  'v2.3',
  'odds_euro_home: draw_win / away_win / src / extras_json；规则盘投影写入欧盘三项，不改旧行'
);
