"""雨量取样 API 演示：热身缺报补齐前后 + 旧档快照取回（标准库，无需第三方）。

用法：
  python examples/demo_rain_sample.py                 # 默认 http://127.0.0.1:8000
  BASE_URL=http://其它地址:端口 python examples/demo_rain_sample.py
  DEMO_RUN=固定标签 python examples/demo_rain_sample.py  # 固定站号标签（默认按时间生成）

剧情（两场积水复演，站号带本次运行标签，重复运行互不干扰）：
  A 场起算 2026-07-01T00:00Z，B 场起算 2026-07-15T00:00Z；
  比较 2 小时（N=2），热身 3 小时（W=3），站 RS-<run>-01/02。
  1) 只报比较小时（偏移 0,1）→ 一对也凑不齐 → 422 分场缺报清单；
  2) 补齐热身小时（偏移 -3,-2,-1，含零雨）→ 重取样成功，发新档 #1；
  3) 更正档内一个已冻结雨量 → 旧档 #1 内容不变（快照）；
  4) 同参数再取样 → 新档 #2 用现行雨量；
  5) 改热身长度 W=1 重取样 → 新档 #3，覆盖小时变少；旧档 #1 仍可取回。

脚本内置关键断言，全部通过时退出码 0。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

BASE = os.environ.get("BASE_URL", "http://127.0.0.1:8000").rstrip("/")
RUN = os.environ.get("DEMO_RUN", time.strftime("%m%d%H%M%S"))
ST1, ST2 = f"RS-{RUN}-01", f"RS-{RUN}-02"

A0 = datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc)
B0 = datetime(2026, 7, 15, 0, 0, tzinfo=timezone.utc)
N, W = 2, 3

failures: list[str] = []
checks = 0


def check(cond: bool, title: str) -> None:
    global checks
    checks += 1
    print(f"[{'PASS' if cond else 'FAIL'}] {title}")
    if not cond:
        failures.append(title)


def call(method: str, path: str, payload=None):
    data = None if payload is None else json.dumps(payload).encode()
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode())
    except urllib.error.URLError as exc:
        print(f"无法连接 {BASE}：{exc.reason}\n请先启动服务（docker compose up --build -d "
              f"或 uvicorn app.main:app --port 8000）")
        sys.exit(2)


def show(title, status, body):
    print(f"\n=== {title} -> HTTP {status}")
    print(json.dumps(body, ensure_ascii=False, indent=2))


def iso(base: datetime, offset: int) -> str:
    return (base + timedelta(hours=offset)).strftime("%Y-%m-%dT%H:%M:%SZ")


def reading(station: str, base: datetime, offset: int, rain: float):
    return {"station_id": station, "hour": iso(base, offset), "rain_mm": rain}


def sample_body(warmup: int = W, compare: int = N, stations=None):
    return {
        "source": f"demo-rain-sample-{RUN}",
        "event_a_start": iso(A0, 0),
        "event_b_start": iso(B0, 0),
        "compare_hours": compare,
        "warmup_hours": warmup,
        "station_ids": stations or [ST1, ST2],
    }


def rain_of(archive: dict, event: str, station: str, hour_iso: str) -> float | None:
    for item in archive["rainfall"]:
        if (item["event"], item["station_id"], item["hour"]) == (event, station, hour_iso):
            return item["rain_mm"]
    return None


def main() -> int:
    print(f"BASE={BASE}  RUN={RUN}  stations={ST1},{ST2}")

    status, health = call("GET", "/health")
    show("0. 健康检查", status, health)
    check(status == 200 and health.get("status") == "ok", "GET /health 正常")

    # 1) 补齐前：只报比较小时偏移 0,1（其中含零雨，证明零雨也是实报）
    seed = {
        "source": f"demo-seed-comparison-{RUN}",
        "readings": [
            reading(ST1, A0, 0, 1.2), reading(ST1, A0, 1, 0.0),
            reading(ST2, A0, 0, 2.0), reading(ST2, A0, 1, 3.0),
            reading(ST1, B0, 0, 0.8), reading(ST1, B0, 1, 1.6),
            reading(ST2, B0, 0, 4.0), reading(ST2, B0, 1, 0.0),
        ],
    }
    status, body = call("POST", "/readings/batch", seed)
    show("1. 报送比较小时（热身时段尚缺）", status,
         {"batch_id": body.get("batch_id"), "inserted": body.get("inserted"),
          "accepted": body.get("accepted")} if status == 201 else body)
    check(status == 201 and body.get("inserted") == 8, "比较小时 8 条读数入库")

    # 2) 首次取样：零配对 → 422 + 分场缺报
    status, body = call("POST", "/rain-samples", sample_body())
    show("2. 热身缺报时取样（预期 422 + 分场缺报清单）", status, body)
    check(status == 422, "零配对返回 422")
    detail = body.get("detail", {})
    check(detail.get("code") == "no_qualified_pair", "detail.code=no_qualified_pair")
    missing = detail.get("missing_by_event", [])
    check([e.get("event") for e in missing] == ["A", "B"], "缺报按 A/B 两场返回")
    for event, base in (("A", A0), ("B", B0)):
        entry = next((e for e in missing if e["event"] == event), {})
        stations_missing = {s["station_id"]: s["missing_hours"]
                            for s in entry.get("stations", [])}
        check(set(stations_missing) == {ST1, ST2}, f"{event} 场列出两个缺报站")
        expected_range = {"start": iso(base, -W), "end": iso(base, -1), "hours": W}
        check(all(ranges == [expected_range] for ranges in stations_missing.values()),
              f"{event} 场缺报时段恰为热身 [-{W}, -1] 三小时")

    # 3) 补齐热身小时 -3,-2,-1（每站每场 3 条，共 12 条；-3 报零）
    warm_seed = {
        "source": f"demo-backfill-warmup-{RUN}",
        "readings": [
            *[reading(ST1, base, rel, (0.0 if rel == -3 else 0.5 + 0.2 * (rel + 3)))
              for base in (A0, B0) for rel in (-3, -2, -1)],
            *[reading(ST2, base, rel, (0.0 if rel == -3 else 1.1 + 0.3 * (rel + 3)))
              for base in (A0, B0) for rel in (-3, -2, -1)],
        ],
    }
    status, body = call("POST", "/readings/batch", warm_seed)
    show("3. 补齐两场各站热身小时（含零雨）", status,
         {"batch_id": body.get("batch_id"), "inserted": body.get("inserted")}
         if status == 201 else body)
    check(status == 201 and body.get("inserted") == 12, "热身 12 条补报入库")

    # 4) 同参数重取样 → 新档 #1，两对齐全，雨量 2×2×5=20 条去重
    status, arc1 = call("POST", "/rain-samples", sample_body())
    show("4. 热身补齐后重取样（新档 #1）", status, arc1)
    check(status == 201, "补齐后取样成功 201")
    check(arc1.get("pair_count") == 2, "档 #1 含 2 个配对")
    check(arc1.get("rainfall_count") == 20, "档 #1 雨量 20 条（2场×2站×5小时去重）")
    check(arc1.get("pairs") == [
        {"pair_index": 0, "event_a_hour": iso(A0, 0), "event_b_hour": iso(B0, 0)},
        {"pair_index": 1, "event_a_hour": iso(A0, 1), "event_b_hour": iso(B0, 1)},
    ], "档 #1 两侧时刻逐小时配对正确")
    arc1_id = arc1.get("archive_id")

    status, got = call("GET", f"/rain-samples/{arc1_id}")
    check(status == 200 and got == arc1, "凭档号 GET 取回与建档响应完全一致")

    # 5) 更正档内已冻结的 A/ST1/A0 雨量 1.2 → 9.9（取数期间照常接收补报）
    status, body = call("POST", "/readings/batch", {
        "source": f"demo-correction-{RUN}",
        "readings": [reading(ST1, A0, 0, 9.9)],
    })
    show("5. 更正现行读数 A/ST1/起算当小时 1.2 -> 9.9", status,
         {"batch_id": body.get("batch_id"), "corrected": body.get("corrected")}
         if status == 201 else body)
    check(status == 201 and body.get("corrected") == 1, "更正报送成功")

    status, old = call("GET", f"/rain-samples/{arc1_id}")
    frozen_value = rain_of(old, "A", ST1, iso(A0, 0))
    check(frozen_value == 1.2, f"旧档 #{arc1_id} 仍冻结原值 1.2（实际 {frozen_value}）")

    # 6) 同参数再次取样 → 新档 #2，使用现行雨量 9.9
    status, arc2 = call("POST", "/rain-samples", sample_body())
    show("6. 更正后同参数再取样（新档 #2）", status,
         {"archive_id": arc2.get("archive_id"), "pair_count": arc2.get("pair_count"),
          "rainfall_count": arc2.get("rainfall_count"),
          "a_st1_anchor": rain_of(arc2, "A", ST1, iso(A0, 0))} if status == 201 else arc2)
    check(status == 201 and arc2.get("archive_id") != arc1_id, "每次成功都发新档")
    check(rain_of(arc2, "A", ST1, iso(A0, 0)) == 9.9, "新档 #2 采用更正后的 9.9")
    arc2_id = arc2.get("archive_id")

    # 7) 改热身长度 W=1 重取样 → 新档 #3，窗口并集缩为 -1..1（3 小时）→ 12 条
    status, arc3 = call("POST", "/rain-samples", sample_body(warmup=1))
    show("7. 改热身长度 W=1 重取样（新档 #3）", status,
         {"archive_id": arc3.get("archive_id"), "warmup_hours": arc3.get("warmup_hours"),
          "pair_count": arc3.get("pair_count"),
          "rainfall_count": arc3.get("rainfall_count")} if status == 201 else arc3)
    check(status == 201, "W=1 取样成功")
    check(arc3.get("warmup_hours") == 1 and arc3.get("pair_count") == 2,
          "档 #3 记录 W=1 且仍有 2 对")
    check(arc3.get("rainfall_count") == 12, "档 #3 雨量 12 条（2场×2站×3小时）")
    arc3_id = arc3.get("archive_id")

    # 8) 旧档号仍取回当时内容；列表包含本次三个档且新档在前
    status, old1 = call("GET", f"/rain-samples/{arc1_id}")
    check(status == 200 and old1.get("rainfall_count") == 20
          and rain_of(old1, "A", ST1, iso(A0, 0)) == 1.2,
          f"旧档 #{arc1_id} 内容保持当时快照（20 条、1.2）")
    status, listing = call("GET", "/rain-samples")
    ids = [a["archive_id"] for a in listing] if status == 200 else []
    check(arc1_id in ids and arc2_id in ids and arc3_id in ids
          and arc3_id > arc2_id > arc1_id, f"档列表含本次三档且按新→旧排序：{ids[:5]}…")

    # 9) 404 与参数校验
    status, body = call("GET", "/rain-samples/99999999")
    check(status == 404, "不存在的档号返回 404")
    status, body = call("POST", "/rain-samples", sample_body(compare=0))
    check(status == 422, "compare_hours=0 被 422 拒绝")
    bad_hour_body = {**sample_body(), "event_a_start": "2026-07-01T00:30:00Z"}
    status, body = call("POST", "/rain-samples", bad_hour_body)
    check(status == 422, "非整点起算时间被 422 拒绝")

    print(f"\n完成 {checks} 项关键检查，失败 {len(failures)} 项。")
    if failures:
        print("失败项：")
        for f in failures:
            print("  -", f)
        return 1
    print("全部关键请求自检通过 ✅")
    print(f"本次档号：#1={arc1_id}（W=3 快照）  #2={arc2_id}（更正后）  "
          f"#3={arc3_id}（W=1）；可用 GET {BASE}/rain-samples/<档号> 复验。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
