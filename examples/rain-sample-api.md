# 雨量取样 API 演示（两场积水复演误差对照）

建模员要对照**两场**积水复演的误差：传入两场各自的 UTC 起算整点、比较小时数
`compare_hours`（N）、热身小时数 `warmup_hours`（W）和站号列表，服务从各自
起算点开始**逐小时配对**（第 i 对 = A 场 `起算A+i` ↔ B 场 `起算B+i`，
i=0..N-1）。每一对要求两场、每个站在**当小时**和**紧邻其前的 W 个热身小时**
（区间 `[起算+i-W, 起算+i]`）都有实报；**零雨也算实报**（读数行存在即可）。

- 至少凑齐 1 对：`POST /rain-samples` 返回 **201** 和一份**不可变取样档**
  （档号 `archive_id`），档内列出合格配对的两侧时刻，以及复演用的逐时雨量；
  雨量按 `(场次, 站号, 小时)` 去重，**每场每站每小时只交付一次**
  （相邻配对的热身窗口互相重叠）。
- 一对也凑不齐：返回 **422**，`detail` 中**只按场次**给出缺报的站号和连续时段，
  不产生档。
- 每份档都冻结在生成时的已提交雨量上；之后 `/readings/batch` 照常接收补报/更正，
  旧档号 `GET /rain-samples/{id}` 永远取回当时内容。改热身长度重取样每次都发新档。

启动（Docker Compose）：

```bash
docker compose up --build -d
curl -s http://127.0.0.1:8000/health
```

下面的 curl 按**全新数据卷**顺序执行（站号 `RS-W01/RS-W02`，
A 场起算 `2026-07-01T00:00:00Z`，B 场起算 `2026-07-15T00:00:00Z`，N=2，W=3）。
可重复运行的等价脚本见 [`demo_rain_sample.py`](demo_rain_sample.py)
（每次用时间戳站号标签，内置 27 项关键断言）。

## 1. 先报送两场的比较小时（偏移 0、1），热身时段暂缺

```bash
curl -s -X POST http://127.0.0.1:8000/readings/batch \
  -H 'Content-Type: application/json' \
  -d '{
    "source": "sample-demo-comparison",
    "readings": [
      {"station_id": "RS-W01", "hour": "2026-07-01T00:00:00Z", "rain_mm": 1.2},
      {"station_id": "RS-W01", "hour": "2026-07-01T01:00:00Z", "rain_mm": 0.0},
      {"station_id": "RS-W02", "hour": "2026-07-01T00:00:00Z", "rain_mm": 2.0},
      {"station_id": "RS-W02", "hour": "2026-07-01T01:00:00Z", "rain_mm": 3.0},
      {"station_id": "RS-W01", "hour": "2026-07-15T00:00:00Z", "rain_mm": 0.8},
      {"station_id": "RS-W01", "hour": "2026-07-15T01:00:00Z", "rain_mm": 1.6},
      {"station_id": "RS-W02", "hour": "2026-07-15T00:00:00Z", "rain_mm": 4.0},
      {"station_id": "RS-W02", "hour": "2026-07-15T01:00:00Z", "rain_mm": 0.0}
    ]
  }'
```

## 2. 热身缺报时取样 → HTTP 422，只按场次返回缺报站号和时段

W=3 时第 0 对需要偏移 -3,-2,-1,0，第 1 对需要 -2,-1,0,1；热身三小时全部缺报，
因此零配对。缺报时段按所需并集 `[起算-3, 起算+1]` 减去已报小时合并成连续区间：

```bash
curl -s -X POST http://127.0.0.1:8000/rain-samples \
  -H 'Content-Type: application/json' \
  -d '{
    "event_a_start": "2026-07-01T00:00:00Z",
    "event_b_start": "2026-07-15T00:00:00Z",
    "compare_hours": 2,
    "warmup_hours": 3,
    "station_ids": ["RS-W01", "RS-W02"],
    "source": "sample-demo-before-warmup"
  }'
```

关键响应（HTTP 422）：

```json
{
  "detail": {
    "code": "no_qualified_pair",
    "message": "没有任何一对小时满足两场全部 2 个站在当小时及紧邻其前 3 小时热身时段均有实报（零雨也算实报）；请按下列分场缺报时段补报后重新取样",
    "missing_by_event": [
      {
        "event": "A",
        "required_start": "2026-06-30T21:00:00Z",
        "required_end": "2026-07-01T01:00:00Z",
        "stations": [
          {"station_id": "RS-W01", "missing_hours": [
            {"start": "2026-06-30T21:00:00Z", "end": "2026-06-30T23:00:00Z", "hours": 3}]},
          {"station_id": "RS-W02", "missing_hours": [
            {"start": "2026-06-30T21:00:00Z", "end": "2026-06-30T23:00:00Z", "hours": 3}]}
        ]
      },
      {
        "event": "B",
        "required_start": "2026-07-14T21:00:00Z",
        "required_end": "2026-07-15T01:00:00Z",
        "stations": [
          {"station_id": "RS-W01", "missing_hours": [
            {"start": "2026-07-14T21:00:00Z", "end": "2026-07-14T23:00:00Z", "hours": 3}]},
          {"station_id": "RS-W02", "missing_hours": [
            {"start": "2026-07-14T21:00:00Z", "end": "2026-07-14T23:00:00Z", "hours": 3}]}
        ]
      }
    ]
  }
}
```

## 3. 按清单补齐两场各站的热身小时（含零雨）

```bash
curl -s -X POST http://127.0.0.1:8000/readings/batch \
  -H 'Content-Type: application/json' \
  -d '{
    "source": "sample-demo-backfill-warmup",
    "readings": [
      {"station_id": "RS-W01", "hour": "2026-06-30T21:00:00Z", "rain_mm": 0.0},
      {"station_id": "RS-W01", "hour": "2026-06-30T22:00:00Z", "rain_mm": 0.5},
      {"station_id": "RS-W01", "hour": "2026-06-30T23:00:00Z", "rain_mm": 0.9},
      {"station_id": "RS-W02", "hour": "2026-06-30T21:00:00Z", "rain_mm": 0.0},
      {"station_id": "RS-W02", "hour": "2026-06-30T22:00:00Z", "rain_mm": 1.4},
      {"station_id": "RS-W02", "hour": "2026-06-30T23:00:00Z", "rain_mm": 1.7},
      {"station_id": "RS-W01", "hour": "2026-07-14T21:00:00Z", "rain_mm": 0.0},
      {"station_id": "RS-W01", "hour": "2026-07-14T22:00:00Z", "rain_mm": 0.5},
      {"station_id": "RS-W01", "hour": "2026-07-14T23:00:00Z", "rain_mm": 0.9},
      {"station_id": "RS-W02", "hour": "2026-07-14T21:00:00Z", "rain_mm": 0.0},
      {"station_id": "RS-W02", "hour": "2026-07-14T22:00:00Z", "rain_mm": 1.4},
      {"station_id": "RS-W02", "hour": "2026-07-14T23:00:00Z", "rain_mm": 1.7}
    ]
  }'
```

## 4. 同一请求重新取样 → 201，生成档 #1

```bash
curl -s -X POST http://127.0.0.1:8000/rain-samples \
  -H 'Content-Type: application/json' \
  -d '{
    "event_a_start": "2026-07-01T00:00:00Z",
    "event_b_start": "2026-07-15T00:00:00Z",
    "compare_hours": 2,
    "warmup_hours": 3,
    "station_ids": ["RS-W01", "RS-W02"],
    "source": "sample-demo-after-warmup"
  }' | python3 -m json.tool
```

响应要点（完整 `rainfall` 共 20 条 = 2 场 × 2 站 × 5 个并集小时，此处只列结构）：

```json
{
  "archive_id": 1,
  "created_at": "2026-12-07T22:40:00Z",
  "source": "sample-demo-after-warmup",
  "event_a_start": "2026-07-01T00:00:00Z",
  "event_b_start": "2026-07-15T00:00:00Z",
  "compare_hours": 2,
  "warmup_hours": 3,
  "station_ids": ["RS-W01", "RS-W02"],
  "pair_count": 2,
  "pairs": [
    {"pair_index": 0,
     "event_a_hour": "2026-07-01T00:00:00Z",
     "event_b_hour": "2026-07-15T00:00:00Z"},
    {"pair_index": 1,
     "event_a_hour": "2026-07-01T01:00:00Z",
     "event_b_hour": "2026-07-15T01:00:00Z"}
  ],
  "rainfall_count": 20,
  "rainfall": [
    {"event": "A", "station_id": "RS-W01",
     "hour": "2026-06-30T21:00:00Z", "rain_mm": 0.0, "roles": ["warmup"]},
    {"event": "A", "station_id": "RS-W01",
     "hour": "2026-07-01T00:00:00Z", "rain_mm": 1.2,
     "roles": ["comparison", "warmup"]}
  ]
}
```

`roles` 表示该小时在本档中的用途：`comparison` 是某对的当小时，`warmup` 是某对的
热身小时；相邻配对窗口重叠时同一小时同时带两个角色，但雨量条目只有一条。

## 5. 凭旧档号取回当时内容

```bash
curl -s http://127.0.0.1:8000/rain-samples/1 | python3 -m json.tool
```

## 6. 取数期间照常接收补报/更正；旧档不变，重取样发新档

```bash
# 把档 #1 中冻结的 A 场 RS-W01 起算当小时 1.2 更正为 9.9
curl -s -X POST http://127.0.0.1:8000/readings/batch \
  -H 'Content-Type: application/json' \
  -d '{"readings": [
    {"station_id": "RS-W01", "hour": "2026-07-01T00:00:00Z", "rain_mm": 9.9}
  ]}'

# 旧档 #1 仍是 1.2（快照）
curl -s http://127.0.0.1:8000/rain-samples/1 \
  | python3 -c 'import sys,json; a=json.load(sys.stdin);
print([x for x in a["rainfall"] if x["event"]=="A" and x["station_id"]=="RS-W01"
       and x["hour"]=="2026-07-01T00:00:00Z"])'

# 同参数再取样 → 新档 #2，该小时采用现行值 9.9
curl -s -X POST http://127.0.0.1:8000/rain-samples \
  -H 'Content-Type: application/json' \
  -d '{
    "event_a_start": "2026-07-01T00:00:00Z",
    "event_b_start": "2026-07-15T00:00:00Z",
    "compare_hours": 2,
    "warmup_hours": 3,
    "station_ids": ["RS-W01", "RS-W02"]
  }' | python3 -c 'import sys,json; a=json.load(sys.stdin);
print(a["archive_id"], a["pair_count"], a["rainfall_count"],
      [x["rain_mm"] for x in a["rainfall"] if x["event"]=="A"
       and x["station_id"]=="RS-W01" and x["hour"]=="2026-07-01T00:00:00Z"])'
# 期望：2 2 20 [9.9]
```

## 7. 改热身长度 W=1 重取样 → 又一份新档，覆盖小时更少

```bash
curl -s -X POST http://127.0.0.1:8000/rain-samples \
  -H 'Content-Type: application/json' \
  -d '{
    "event_a_start": "2026-07-01T00:00:00Z",
    "event_b_start": "2026-07-15T00:00:00Z",
    "compare_hours": 2,
    "warmup_hours": 1,
    "station_ids": ["RS-W01", "RS-W02"]
  }' | python3 -c 'import sys,json; a=json.load(sys.stdin);
print(a["archive_id"], a["warmup_hours"], a["pair_count"], a["rainfall_count"])'
# 期望：3 1 2 12  （窗口并集缩为相对偏移 -1..1，共 3 小时 × 2 场 × 2 站）

# 旧档 #1（W=3，20 条）仍可原样取回
curl -s http://127.0.0.1:8000/rain-samples/1 \
  | python3 -c 'import sys,json; a=json.load(sys.stdin);
print(a["archive_id"], a["warmup_hours"], a["rainfall_count"])'
# 期望：1 3 20
```

## 8. 档列表、404 与参数校验

```bash
curl -s http://127.0.0.1:8000/rain-samples | python3 -m json.tool   # 全部档，新档在前
curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/rain-samples/999999  # 404

# compare_hours=0 / 负热身 / 空站表 / 非整点 → 422
curl -s -o /dev/null -w '%{http_code}\n' -X POST http://127.0.0.1:8000/rain-samples \
  -H 'Content-Type: application/json' \
  -d '{"event_a_start":"2026-07-01T00:00:00Z","event_b_start":"2026-07-15T00:00:00Z",
       "compare_hours":0,"warmup_hours":3,"station_ids":["RS-W01"]}'
```

交互式文档（含全部字段与模型）：服务启动后访问 <http://127.0.0.1:8000/docs>，
`POST /rain-samples` 与 `GET /rain-samples/{archive_id}` 可直接在线试调。
