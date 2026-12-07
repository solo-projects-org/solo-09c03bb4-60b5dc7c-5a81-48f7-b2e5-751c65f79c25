# 降雨同场复核服务

排水组复核两次降雨是否属于同一场降雨的 FastAPI 服务。各测站按 UTC 整点
上报小时雨量，服务存入 SQLite，支持成批补报/更正，并对“同站两个有雨小时”
开复盘单，判定同场、分场，或在读数不足时给出**最少补查小时清单**。

此外，服务提供**两场积水复演误差对照的雨量取样 API**：按两场各自的 UTC
起算整点逐小时配对，校验“当小时 + 紧邻热身时段”的实报完整性，生成可凭
档号永久取回的**不可变雨量取样档**（见下文
[雨量取样对照档](#雨量取样对照档两场积水复演误差)）。

## 判定规则

设同站两个有雨小时为 `h1 < h2`（雨量均 > 0）：

1. 两小时之间（不含端点）出现**连续 6 小时零雨** → **分场** `split`；
2. 否则 → **同场** `same`；
3. 现有读数不足以判定 → **待补查** `undetermined`，返回最少需要补查的小时
   （以连续时段表示）。查回这些读数后，**无论补到零还是有雨，都能得到
   同场或分场的确定结论**。

### 为什么补查清单是“最少且充分”的（区间法，不逐小时展开）

- 已知有雨小时把 `(h1, h2)` 切成若干个“无已知有雨”的连续段；
- **短段（长度 < 6 小时）**：物理上容纳不下 6 小时窗口，段内缺报永不参与
  判定，无需补查；
- **长段（长度 ≥ 6）且已含连续 6 个已知零雨**：已可直接判定分场；
- **其余长段**：段内每一个缺报小时都必须补查。必要性证明：若漏掉某个缺报
  小时 `x`，把其余补查点全部报为有雨、`x` 保持缺报，则该段内任何潜在的
  全零 6 小时窗口要么被有雨点击穿、要么仍含缺报 `x`，结果仍是不可判定。
  因此该段缺报全集是唯一的最小解；各长段相互独立，取并集即为全局最小解。
- 充分性：全部补查后，每个长段要么出现连续 6 零（分场），要么被补回的有雨
  打断（同场），结论必然确定。

所有运算（合并、相交、相减、连续段识别）都在 `[起, 止]` 整数闭区间上进行，
10 万小时断档也只产生单个区间对象（见 `tests/test_large_gap.py`）。

## 数据与接口要点

- 时间一律使用带时区的 UTC 整点（如 `2026-06-01T08:00:00Z`），内部以
  unix 小时序号（整点时间戳 // 3600）存储；
- 读数按 `(station_id, hour)` 唯一，补报为插入、重复报送为更正，每次变更
  都写 `reading_history` 留痕；
- **无效报送整批退回**：批内重复 `(站, 小时)`、负雨量、非整点、重判夹带别站
  数据等，均在单事务内回滚，不写任何数据；
- **任一端点改成零（或缺报）即无法复判**：重判返回 `409`，不产生判定记录；
  若通过批量报送把端点更正为零，报送成功但响应带 `anchor_zero_warnings`；
- 重判支持两种方式：`persist=true` 先入库再以库内最新读数重判并留痕；
  `persist=false` 只用提交数据试判，不改库、不留判定记录；
- 判定确定（same/split）后单据自动关闭，历次判定可按单查询。

### 端点一览

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/health` | 健康检查 |
| POST | `/readings/batch` | 成批补报/更正（整批事务） |
| GET | `/readings?station_id=&start=&end=` | 查区间读数 |
| GET | `/readings/history?station_id=&hour=` | 单小时更正历史 |
| POST | `/cases` | 对两个有雨小时开复盘单并判定 |
| GET | `/cases/{id}` | 按单号查原判及原补查清单 |
| POST | `/cases/{id}/rejudge` | 用现行已提交雨量重判/试判 |
| GET | `/cases/{id}/judgments` | 该单历次判定 |
| POST | `/rain-samples` | 两场逐小时配对取样，成功发不可变档；零配对返回分场缺报 |
| GET | `/rain-samples` | 全部取样档摘要（新档在前） |
| GET | `/rain-samples/{archive_id}` | 凭档号取回取样当时冻结的配对与逐时雨量 |

交互式文档：服务启动后访问 `/docs`。完整可试请求见
[`examples/api-requests.md`](examples/api-requests.md)，
可执行脚本见 [`examples/demo_requests.py`](examples/demo_requests.py)；
雨量取样的热身缺报补齐前后演示见
[`examples/rain-sample-api.md`](examples/rain-sample-api.md) 与
[`examples/demo_rain_sample.py`](examples/demo_rain_sample.py)。

## 雨量取样对照档（两场积水复演误差）

建模员对照两场积水复演的误差时，需要把两场在同一相对时刻的逐时雨量配成
样本。取样请求 `POST /rain-samples` 传入：

- `event_a_start` / `event_b_start`：两场各自的 UTC **起算整点**（带时区，
  非整点 422；其他时区的整点会归一到 UTC 小时序号）；
- `compare_hours`（N ≥ 1）：比较小时数；
- `warmup_hours`（W ≥ 0，默认 0）：每对当小时**紧邻其前**的热身小时数；
- `station_ids`：两场共用的站号列表（自动去重，空表/空串/超长 422）；
- `source`：可选来源说明。

### 配对与完整性规则

- 第 `i` 对（`i = 0..N-1`）配 A 场 `起算A + i` 与 B 场 `起算B + i`，
  两侧绝对时刻通常不同日期；
- 第 `i` 对要求**两场 × 每个站**在区间
  `[起算场 + i - W, 起算场 + i]`（当小时 + 前 W 个热身小时，两端包含）
  内**都有实报行**；`rain_mm = 0` 也算实报，缺行才算缺报；
- 判定全程用区间运算（`app/sample.py`）：缺报小时合并为连续段，一个缺报
  偏移 `r` 会使配对序号 `[r, r+W]` 失效，汇总所有场/站的失效区间取补集即
  合格对，不逐对×逐小时展开（10 万小时网格有规模测试）。

### 成功：发档（201）

至少一对凑齐时，在**单事务同一份读数快照**上计算并写入三张表
（`rain_sample_archives` / `rain_sample_pairs` / `rain_sample_items`），
返回 `RainSampleArchiveOut`：

- `pairs`：合格配对的 `pair_index` 与两侧 UTC 时刻（仅合格对，按序号升序）；
- `rainfall`：复演用逐时雨量，只覆盖**合格配对窗口的并集**，按
  `(event, station_id, hour)` 唯一——**每场每站每小时只交付一次**
  （相邻配对窗口重叠，如偏移 0 既是第 0 对当小时又是第 1 对热身）；
- 每条雨量带 `roles`：`comparison`（某对当小时）和/或 `warmup`（某对
  热身时段）；
- `archive_id` 即档号；`GET /rain-samples/{id}` 返回与建档响应完全一致的
  冻结内容，`GET /rain-samples` 返回摘要列表。

### 零配对：只按场次返回缺报（422，不发档）

一对也凑不齐时返回 `422`，`detail.code = "no_qualified_pair"`，
`detail.missing_by_event` 按 `A`/`B` 两场给出：所需并集
`[起算-W, 起算+N-1]` 的 `required_start/end`，以及每个**有缺报的站**的
`missing_hours` 连续时段（`HourRange`）。建模员据此补报后用同一请求重取即可。
部分配对合格时仍正常发档，档内只含合格对。

### 快照与重取样

- 档内雨量在生成时复制冻结，之后 `/readings/batch` 的补报/更正只改
  `readings` 现行表，**旧档号永远取回当时内容**；取数期间服务照常接收报送；
- 改 `warmup_hours`（或任何参数）重取样，只要成功就**生成新档号**，
  新旧档互不影响；演示脚本完整跑通“零配对缺报 → 补热身 → 发档 #1 →
  更正冻结值 → 旧档不变 → 同参重取发 #2 → 改 W=1 发 #3 → 旧档仍可查”。

```bash
# 快速试跑（服务已在 127.0.0.1:8000）
python examples/demo_rain_sample.py
```

## 用 Docker Compose 启动

```bash
docker compose up --build -d
curl -s http://127.0.0.1:8000/health
python examples/demo_requests.py          # 同场/分场复核演示（仅用标准库）
python examples/demo_rain_sample.py        # 两场雨量取样：热身缺报补齐前后 + 旧档快照
```

SQLite 数据文件位于容器内 `/data/rain.db`，通过命名卷 `rain-data` 持久化，
可用环境变量 `RAIN_DB_PATH` 覆盖路径。新增的取样档表与既有表在同一库内，
服务启动时 `CREATE TABLE IF NOT EXISTS` 自动建表，无需迁移脚本。

## 本地开发与测试（无 Docker 时）

```bash
pip install -r requirements.txt
pip install -r requirements-dev.txt
RAIN_DB_PATH=/tmp/rain.db uvicorn app.main:app --reload
pytest            # 74 项测试：判定规则穷举证明、10 万小时断档压力、
                  # 雨量取样区间对拍/穷举与 API 端到端
```

## 目录结构

```
app/
  intervals.py   # 闭区间集合运算（不逐小时展开）
  judge.py       # 同场/分场/补查清单核心判定
  sample.py      # 两场逐小时配对、热身覆盖判定与取样计划（区间法）
  times.py       # UTC 整点 <-> 小时序号
  models.py      # Pydantic 模型
  db.py          # SQLite 表结构、事务、历史留痕、取样档快照表
  main.py        # FastAPI 路由
tests/           # 逻辑穷举测试、API 端到端测试、长断档压力测试、取样测试
examples/        # curl 清单与可执行 demo 脚本（含雨量取样热身补齐前后）
```

## 未完成/约束说明

- 交付环境未安装 Docker（也无 root/sudo 与 docker 守护进程），Compose 文件沿用
  仓库标准语法、未在本机实际 `docker compose build`；本次改用与容器相同的
  `uvicorn app.main:app`（Python 3.11 + 锁定依赖）启动实测，两个 demo 脚本与
  文档中的 30 条 curl 核对均在实时服务上通过；
- 未做鉴权/多租户与分页，定位为内网作业服务；取样档雨量响应在超长比较窗口
  （上限 10 万小时 × 多站）时体积较大，调用方应按需缩小 N/W 或站表；
- “连续 6 小时零雨”阈值集中在 `app/judge.py` 的 `ZERO_RUN_HOURS`，
  目前未做成按单可配置项；取样的热身长度 W 已按请求可配置；
- 零配对目前以 HTTP 422 + 结构化 `detail` 返回（不建档）；若后续需要把
  “缺报报告”本身也留档，可再增加独立的取样尝试记录表。
