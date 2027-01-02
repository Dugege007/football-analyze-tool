# football-analyze-tool

> 竞彩足球亚盘分析工具链，包含本地 API、多公司赔率定时采集、漏点补救、口径文档与影子台账。
> A toolkit for Jingcai football Asian-handicap analysis with a local API, scheduled odds capture, gap recovery and documented data conventions.

## 项目简介

本仓库是作者足球分析工作流中**可公开的工具部分**：

- **`api/`** 使用 FastAPI 和 SQLite，提供赛程、盘口、预测、数据表与策略回测。`APP_READONLY=1` 时可查询已有记录，写方法（含发起验证、对比的 POST）返回 403。
- **`openclaw-gateway/`** 是独立的 [B2 网关](docs/openclaw-gateway-b2.md)，默认监听本机 `8790`。通过 Bearer 校验后可查比赛列表和单场信息，也可创建和查询 `ping` 任务。任务记录写入独立 SQLite，不能借此启动采集。
- **`web/`**：网页界面（Vite 与 React 构建），包含比赛列表、单场详情、预测结论、方案对比与多方案叠加曲线、赛前盘口与水位折线图（可选择博彩公司、横轴为对数刻度的距开赛时间）、数据表等页面，通过本地 API 取数；
- **`scripts/live/`** 按竞彩日抓取多家公司赔率快照，支持中盘补录、缺口扫描与入队补救。运行前先核对下方的写入目标。
- **`docs/schema/`**：盘口阶段术语、漏点补救规则、as-of 补盘、赛果入库节奏、场次消歧、防泄漏铁律等口径文档与 DDL；
- **`research/`**：影子方案台账与验收清单（不含任何实盘资金细节）。

与作者的私有分析仓的关系：后者是方法论研究与旧方案（月度数据集、回测脚本）的仓库，不公开；本仓只放工具代码与口径文档，二者数据格式（月度 JSON 五段 `match/result/stats/odds/meta`）保持一致。

**公开什么、不公开什么**：框架代码、库表结构、采集与补救规则、方法论文档全部公开；**调好的参数、验证有效的方案组合、由真实数据派生的配置、预测结果不公开**。代码里原本写死的调参数值已移到 `config/strategy_params.json`（公开仓只给全 `null` 的模板），详见 [`docs/STRATEGY_PARAMS.md`](docs/STRATEGY_PARAMS.md)。

**盘口时点**　按竞彩日区分初盘、中盘和临盘。11:10 是抓取时间，只用响应中的 `opening` 补缺失初盘，不保存当时的即时价。历史记录保留。回测与影子验证按决策时点可获得的信息取数，详见[盘口阶段定义](docs/schema/v2_0-odds-phase-terminology.md)。

**复核预测**　在方案页或对比页点击验证编号，可[打开已有记录并逐场对账](docs/schema/validation-history.md)。用[时点核对命令](docs/schema/prediction-evidence.md)区分前向证据和回放，再按[月度对照示例](docs/schema/monthly-validation.md)复核两条冻结规则。导入预测与生成影子默认只追加，重导前先用 `--dry-run` 核对范围。

**预测工作台**　导航或比赛详情可[打开本机报告](docs/schema/forecast-lab.md)。先查看内置两日合成样例，再用命令行导出模板、逐日封存、补充赛果和比较模型。可制作独立 HTML 离线复查。工作台不上传文件，不写入业务库，也不改变已有方案。

报价残缺或赛果来自单一来源时，可以试用[自适应预测](docs/schema/forecast-adaptive.md)。在工作台点「查看自适应预测样例」，按比赛查看使用了哪些资料、三项概率和各模型的权重，也能按月份比较同场误差。

有多批赛程、不同模型的赛前判断，或只有一边的射门和角球记录时，可以做[滚动试验](docs/schema/forecast-rolling.md)。在工作台打开「查看滚动模拟样例」或「查看残缺统计样例」，看同一批比赛的误差、缺席场次和每项资料对预测的影响。提前几天做出的概率判断可以[按判断日回放](docs/schema/forecast-rolling.md#提前几天做出的判断怎么回放)，保留原始时间。

> 本项目仅用于数据分析与研究，不构成任何投注建议。

## 目录说明

```
.
├── api/                    FastAPI 本地 API（app/、scripts/ 运维与导入脚本、tests/、config/）
├── openclaw-gateway/       OpenClaw 入站网关（阶段 B2，本机 8790，不并入 api/）
├── web/                    网页界面（Vite + React + TypeScript；src/ 源码、.env.example 接口地址样例）
├── scripts/
│   ├── live/               实时采集 live_capture、as-of 补中盘、gap-scan、rescue_queue/worker
│   ├── backfill/           历史补数（5DF 多公司队列、澳门中盘补水、API-Football/InferSports/football-data 日更）
│   ├── model/              Dixon-Coles 泊松模型（N5）及其单测
│   ├── tools/              小工具（文本规范化 dry-run 等）
│   └── sync_formal_db.ps1  启动前按 SHA256 同步正式库（未变化则跳过解压）
├── ops/
│   ├── ensure_result_ingest.sh
│   ├── ensure_jc_match_rows_watch.sh
│   └── auto-cn-push/       临盘齐套打包脚本、循环看门狗与历史漏推补打（见该目录 README）
├── integrations/5dollar/   5DF 接入说明、实时采集说明、补救队列格式、响应样例（schema_example，合成数据）
├── docs/
│   ├── schema/             口径卡、DDL、OpenAPI 草案、补救/采集/消歧/赛果入库等文档
│   ├── backfill-schema/    月度 JSON v2 格式说明与演示样例（json-v2-sample.json，虚构数据）
│   └── SENSITIVE.md        各数据源需要的 key/账号、放哪个变量、哪些东西故意不进仓库
├── research/shadow-ledger/ 影子台账框架、方案登记模板（shadow-schemes.csv 仅表头）、防泄漏验收清单
├── config/                 strategy_params.example.json（策略参数模板，全为 null）
├── config.example.env      全部环境变量的样例与中文说明（复制为 .env 使用）
├── .env.deploy.example     大陆站一键发布的配置模板（复制为 .env.deploy，只留本机）
├── deploy.bat              Windows 双击发布大陆站（只允许 124.221.56.38）
├── CHANGELOG.md            版本更新记录
├── CONTRIBUTING.md
└── LICENSE                 PolyForm Noncommercial 1.0.0
```

运行时会生成、但**不进仓库**的目录：`api/data/`（SQLite 库）、`data/odds-data/`（采集原始 JSON、staging、日志、补救队列）、`backups/`，均已在 `.gitignore` 中排除。

## 首次运行（三步：复制配置 → 填自己的 → 健康检查 + 一次 dry-run）

### 0. 环境要求

- **Python 3.12 及以上**（`numpy 2.5` / `scipy 1.18` 要求 ≥3.12）
- Git；`curl`（可选，用于健康检查）
- 操作系统：Windows、macOS 与 Linux 均可运行。从 v0.1.0 起，采集脚本使用跨平台文件锁（`api/app/portable_lock.py`：Linux 与 macOS 使用 fcntl，Windows 使用标准库 msvcrt），在 Windows 上也能运行 `python scripts/live/live_capture.py check-config`。
- 运行网页界面另需 **Node.js 20.19 或更高版本**（附带 npm）。

### 1. 克隆并安装依赖

```bash
git clone https://github.com/Dugege007/football-analyze-tool.git
cd football-analyze-tool
python3 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r api/requirements.txt
pip install pytest                 # 可选：跑测试用
```

### 2. 复制配置并填写自己的值

```bash
cp config.example.env .env         # Windows: copy config.example.env .env
```

用编辑器打开 `.env`，按每行注释填写（详见 `docs/SENSITIVE.md`）：

- **查看备份**　将 `APP_DB_PATH` 指向自己的备份，建议使用绝对路径，设置 `APP_READONLY=1`。样例已开启只读，未配置时 API 默认为可写。此开关约束 API，采集及维护脚本各有写入规则。
- **采集演练**　使用独立的 `…/v2d3/app.db`，不能与主库是同一文件。样例已显式指定 `V2D3_DB_PATH=data/v2d3/app.db`。不要用已归档的研究库做演练。
- **API Key**：跑实时采集需要 `FIVEDOLLAR_FOOTBALL_API_KEY`；只做健康检查可以先不填；
- **`DUAL_WRITE_ODDS_ASIAN` 默认 0（关）**，请保持关闭。打开后采集入库脚本会直接拒绝运行。
- **`PROJECT_RULE_ODDS_FROM_SNAPSHOT` 默认开启**：采集写入 snapshot 后，把平博＋澳门规则盘投影到 `odds_asian`／`odds_euro_home`（只补缺失行）。设为 `0` 即回退为只写 snapshot。说明见 `integrations/5dollar/live-capture.md`。
- **策略参数（可选）**：只做 API 健康检查和采集不需要。要跑影子预测或 Dixon-Coles 模型时，`cp config/strategy_params.example.json config/strategy_params.json` 后填入你自己验证得到的数值（见 `docs/STRATEGY_PARAMS.md`）。

API 和 `live_capture.py` 自动读取根目录 `.env`，进程环境变量优先。网关和 `result_ingest.py` 直接读取进程环境。请勿提交 `.env`。

#### 确认实际写入目标

| 入口 | 目标选择与限制 |
|---|---|
| [实时采集](integrations/5dollar/live-capture.md) | `ingest --db` 优先，其次取显式 `V2D3_DB_PATH`。未指定时，未合并用 `MA_API_ROOT/data/v2d3/app.db`，已合并用 `APP_DB_PATH`。合并条件是 `FORMAL_MERGED=1` 或存在 `MA_API_ROOT/data/FORMAL_MERGED.flag`。 |
| [赛果入库](scripts/live/result_ingest.py) | 依次取 `--db`、进程内的 `V2D3_DB_PATH`、合并时的正式库或未合并时的部署副本。合并标记查正式库所在目录，也认 `FORMAL_MERGED=1`。在本机显式指定绝对路径。 |
| [竞彩建场](api/scripts/build_jc_match_rows.py) | 同时支持上述两处合并标记，任一处存在或 `FORMAL_MERGED=1` 即视为已合并。显式副本路径仍优先于默认路径。 |
| [调用写前检查的一次性脚本](api/app/formal_db.py) | `guard_write_target` 拒绝已归档的 `api/data/v2d3/app.db`。写正式库前先用 SQLite 备份接口完成备份，再为该次操作设置 `FORMAL_DB_BACKUP_DONE=1`。此检查仅适用于调用它的入口。 |

以样例配置为例，即使检测到合并标记，`live_capture.py` 仍默认选择显式设置的副本。若未指定副本且已合并，它会选择正式库。启动前用 `check-config` 查看实际路径。

> **生成演示库**　先将 `APP_DB_PATH` 指向一个全新、独立的文件，如 `data/demo.db`，确认进程环境未覆盖此设置。
> 仅为生成演示数据临时设 `APP_READONLY=0`，在项目根目录执行 `python api/scripts/seed.py`。完成后恢复只读设置。
> 已有文件请换路径。`--reset` 会在连接前删除目标，`APP_READONLY=1` 无法防止这一步。

### 3. 健康检查 + 采集 dry-run

**API 健康检查**（不需要任何 key，库文件不存在也能通过）：

```bash
cd api
uvicorn app.main:app --host 127.0.0.1 --port 8787
# 另开一个终端：
curl -s http://127.0.0.1:8787/health
# 检查 ok、version 和 meta.readonly。/health 成功仅表明服务响应，不能确认数据库已就绪。
```

**采集配置自检**　在项目根目录执行，不请求外部接口，不写库。

```bash
python scripts/live/live_capture.py check-config
```

- 退出码 `0` 表示已配置 key 且双写关闭。还需确认目标路径、文件是否存在以及写入权限。退出码 `2` 时查看 `hints`。
- key 只显示 `set` / `missing`，**不会打印值**；
- 未配置 key 时运行真正的采集命令（如 `plan`）会给出中文提示后退出，不会崩溃。

确认 key 与写入目标后，再按需执行以下命令。`plan` 和常驻采集会使用外部接口。

```bash
python scripts/live/live_capture.py plan            # 联网刷新计划，也可能在目标库补列并更新赛程
python scripts/live/live_capture.py status          # 列出目标（不调 API）
python scripts/live/live_capture.py ingest --dry-run  # 只读预演目标库的入库检查
python scripts/live/live_capture.py ensure-daemon   # 常驻采集（每 60 秒检查一次，仅到点才调 API）
```

补救与缺口扫描见 `integrations/5dollar/live-capture.md` 与 `docs/schema/v2_0-live-miss-rescue-rules.md`。

### 4. 跑测试（可选）

```bash
(cd api && python -m pytest -q -rs)
python -m pytest -q -rs scripts
```

在仓库根目录用 Bash 执行上面的两条命令。PowerShell 下先进入 `api` 运行 `python -m pytest -q -rs`，再回到根目录运行脚本测试。`-rs` 列出具体跳过原因。

- [API](api/tests/conftest.py) 和[脚本](scripts/conftest.py)的私有回归清单默认跳过。即使仓库内存在 `api/data/app.db` 或 `api/data/v2d3/app.db`，也不会据此启用这些用例。请勿放入正式库来解除跳过。
- 缺少私有策略参数、平台工具或权限的用例单列。Windows 无法创建文件符号链接时，目录联接仍独立验证，文件符号链接需在支持的环境另测。

### 5. 由你自己的数据生成的配置（可选）

公开仓不附带由作者真实数据生成的两份配置，只附带模板：

| 文件 | 公开仓附带 | 怎么得到你自己的 |
|---|---|---|
| `api/config/kickoff_drift.json`（开赛时间漂移清单，仅提示用） | `kickoff_drift.example.json`（空清单） | 先对自己的库做改期扫描得到 CSV，再运行 `python api/scripts/build_kickoff_drift.py --csv <你的 postpone_scan_all.csv>` |
| `api/config/leak_suspect.json`（疑似泄漏的旧策略清单） | `leak_suspect.example.json`（合成示例） | 手工维护：按示例格式列出你认为回测数字不可信的策略编码 |

真实文件不存在时，API 自动读取对应的 `*.example.json`，接口照常工作。两份真实文件均已在 `.gitignore` 中。

## 在本机运行网页界面

网页界面需要同时运行两个程序：后端接口（在 `api/` 目录下用 uvicorn 启动，端口 8787）和网页界面开发服务器（在 `web/` 目录下用 npm 启动，端口 5173）。网页界面开发服务器会把浏览器发往 `/api` 的请求转发给后端接口，因此一般不需要额外配置跨源访问。

### 第一步：准备数据库配置

在仓库根目录的 `.env` 文件中设置 `APP_DB_PATH`，让后端读取你自己的数据库：

- 可以指向你每日备份出来的数据库文件，例如 `APP_DB_PATH=D:/football/current/app_latest.db`（Windows 路径建议使用正斜杠）。
- 指向备份文件时，请设置 `APP_READONLY=1`，并检查服务返回的 `meta.readonly`。另行启动的脚本按上表独立核对。
- 没有自己的数据库时，可按上面的演示库步骤生成新文件，并让 API 读取同一路径。

### 第二步：启动后端接口（终端一）

Windows PowerShell，或者在 Cursor 中按 `` Ctrl+` `` 打开的终端（Cursor 在 Windows 上默认使用 PowerShell）：

```powershell
cd D:\你的路径\football-analyze-tool
.venv\Scripts\Activate.ps1
cd api
uvicorn app.main:app --host 127.0.0.1 --port 8787
```

如果激活虚拟环境时提示禁止运行脚本，请先运行一次 `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned`，然后重新激活。

macOS 或 Linux 终端：

```bash
source .venv/bin/activate
cd api
uvicorn app.main:app --host 127.0.0.1 --port 8787
```

启动后，在浏览器打开 <http://127.0.0.1:8787/health>，看到 `"ok":true` 即表示后端正常。接口调试页面在 <http://127.0.0.1:8787/docs>。

### 第三步：启动网页界面（终端二）

在 Cursor 中可以点击终端面板右上角的加号新建第二个终端，然后运行：

```powershell
cd D:\你的路径\football-analyze-tool\web
npm install
npm run dev
```

`npm install` 只需要在第一次运行或者依赖更新后执行。如果希望严格按照 `package-lock.json` 安装，可以用 `npm ci` 代替。

### 第四步：在浏览器中打开

打开 <http://127.0.0.1:5173>，即可看到比赛列表等页面。在比赛详情页中可以查看赛前盘口与水位折线图。

### 修改接口地址或端口（可选）

把 `web/.env.example` 复制为 `web/.env.local`，然后修改：

- `VITE_API_BASE`：正式库接口地址，默认 `http://127.0.0.1:8787`。如果后端换了端口，请同步修改这里。页面只连接这一份库。
- `VITE_DEV_PORT`：网页界面开发服务器端口，默认 5173。

如果你让浏览器直接访问后端接口（不经过网页界面开发服务器的转发），需要在仓库根目录的 `.env` 中用 `APP_CORS_ORIGINS` 列出允许访问的网页地址。跨源资源共享（Cross-Origin Resource Sharing，简称 CORS）默认只允许 `http://127.0.0.1:5173` 和 `http://localhost:5173`。

### 停止

在两个终端中分别按 `Ctrl+C`。

## 关键口径文档

开发进度见[整体路线图](docs/schema/analysis-tool-roadmap-20261006.md)和[后续任务卡](docs/schema/analysis-tool-tasks.md)。任务卡列出优先顺序、可复用的实现和验收样例。

| 主题 | 文档 |
|---|---|
| 数据表日核对与只读盘口审计 | [按原场、采集目标和盘口格分别核对](docs/schema/daily-quality.md) |
| 盘口阶段术语（初/中/临、规则/真实） | `docs/schema/v2_0-odds-phase-terminology.md` |
| 漏点补救规则 | `docs/schema/v2_0-live-miss-rescue-rules.md` |
| as-of 补中盘 | `docs/schema/v2_0-mid-rule-asof-backfill.md` |
| 赛果入库节奏 | `docs/schema/v2_0-result-ingest-schedule.md` |
| 场次消歧 | `docs/schema/v2_0-fixture-match-disambiguation-draft.md` |
| 名称系统总方案（常用名、星号、入库闸、雷速升格） | `docs/schema/name-system-design-v1.md` |
| 防泄漏铁律 | `docs/schema/v2_0-as-of-betting-iron-rules.md`、`research/shadow-ledger/acceptance-leakage-checklist.md` |
| 本地 API 接口速查 | `api/README.md` |
| OpenClaw 网关阶段 B0 骨架 | `docs/openclaw-gateway-b0.md` |
| OpenClaw 网关阶段 B1 读适配 | `docs/openclaw-gateway-b1.md` |
| OpenClaw 网关阶段 B2 任务与本地运行 | [B2 约定](docs/openclaw-gateway-b2.md)、[运行说明](openclaw-gateway/README.md) |

## 许可证

本项目采用 **[PolyForm Noncommercial License 1.0.0](https://polyformproject.org/licenses/noncommercial/1.0.0/)**（全文见 [`LICENSE`](LICENSE)）。

- **个人使用、学习研究、非营利组织使用**：可以自由使用、修改和分发（分发时需保留 `LICENSE` 及其中的 `Required Notice` 行）。
- **商业使用**（包括但不限于付费服务、商业产品、为营利目的提供分析结果）：需要另行取得作者的**商业授权**。请通过本仓库的 [GitHub Issue](https://github.com/Dugege007/football-analyze-tool/issues) 或作者 GitHub 主页（[@Dugege007](https://github.com/Dugege007)）联系。

## 贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。提交前务必确认没有带入任何 key、`.env` 或数据库文件。

### Windows 一键启动与关闭

- 双击仓库根目录的 `start.bat`：在两个最小化窗口里分别启动后台接口（端口 8787）和网页界面（端口 5173），等网页可以访问后自动打开浏览器。第一次运行时如果没有 `web\node_modules`，会先自动执行 `npm install`。使用前需要已经按上文创建好 `.venv` 虚拟环境。
- 启动后台接口之前，`start.bat` 会先运行 `scripts/sync_formal_db.ps1`。脚本先看 `D:\Du_Test\football\sync\` 里是否同时有 `app_latest.db.gz` 和 `app_latest.db.sha256`。两份文件都在时，启动就用这个目录；否则改用备用目录 `C:\Users\win10\football-sync\`。脚本按目录里有没有成对文件来选择，不按电脑名称选择。YPC（即 YuePC）上只读库落地之后的真实同步路径，等确认后再写入本文。脚本计算本机 `D:\Du_Test\football\current\app_latest.db` 的 SHA256，并与校验文件比较。校验和一致时跳过解压，直接继续启动。校验和不同，或者本机正式库还不存在时，脚本把压缩包解压，再原子替换为 `current\app_latest.db`。同步目录不存在，或者校验文件和压缩包缺失时，脚本只给出提示，并继续用现有数据库启动。脚本不从网络下载。环境里还没有 `APP_DB_PATH` 时，启动脚本会把它设为 `D:\Du_Test\football\current\app_latest.db`，后台接口读取这份正式库。环境里还没有 `APP_DB_LABEL` 时保持 `live`，响应里的 `meta.db` 仍是 live。
- 双击 `stop.bat`：不弹出任何提示，直接关闭这两个窗口和其中的服务进程，并释放 8787 和 5173 端口。

## 大陆站一键发布

只发布到大陆站 `124.221.56.38`。静态发布会给入口文档加短缓存、给带哈希的 `/assets/` 加长缓存，更新后普通刷新即可看到新页面。详细步骤、缓存验收和回滚要点见 [`docs/cn-one-click-deploy.md`](docs/cn-one-click-deploy.md)。

在 YuePC 或 MSI 上：

```powershell
copy .env.deploy.example .env.deploy
```

用编辑器填写 `.env.deploy`。私钥只写本机路径：YuePC 一般为 `C:\Users\Administrator\.ssh\id_ed25519`，MSI 一般为 `C:\Users\win10\.ssh\id_ed25519`。默认模式是 `static,api`，不会覆盖远端正式库。

然后双击仓库根目录的 `deploy.bat`，核对主机和模式后输入 `Y`。想先看步骤、不连服务器时，在仓库根目录执行：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\deploy.ps1 --dry-run
```
