"""雨量取样 API 端到端测试：每用例独立临时 SQLite。"""
from __future__ import annotations

import os
import tempfile
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

_tmp = tempfile.mkdtemp(prefix="rain_sample_test_")
os.environ["RAIN_DB_PATH"] = os.path.join(_tmp, "sample_test.db")

from app import db, times  # noqa: E402
from app.main import app  # noqa: E402

# 两场固定的 UTC 起算整点（2026-07-01 / 2026-07-15 00:00Z）
A_START = times.dt_to_hour(datetime(2026, 7, 1, 0, 0, tzinfo=timezone.utc))
B_START = times.dt_to_hour(datetime(2026, 7, 15, 0, 0, tzinfo=timezone.utc))
B_START_06 = times.dt_to_hour(datetime(2026, 7, 15, 6, 0, tzinfo=timezone.utc))


@pytest.fixture()
def client():
    path = tempfile.mktemp(prefix="rain_sample_case_", suffix=".db", dir=_tmp)
    old = db.DB_PATH
    db.DB_PATH = path
    db.init_db(path)
    with TestClient(app) as c:
        yield c
    db.DB_PATH = old
    for suffix in ("", "-wal", "-shm"):
        try:
            os.remove(path + suffix)
        except OSError:
            pass


def iso(hour: int) -> str:
    return times.hour_to_iso(hour)


def reading(station: str, hour: int, rain: float):
    return {"station_id": station, "hour": iso(hour), "rain_mm": rain}


def sample_request(**overrides):
    body = {
        "event_a_start": iso(A_START),
        "event_b_start": iso(B_START),
        "compare_hours": 2,
        "warmup_hours": 3,
        "station_ids": ["RS-01", "RS-02"],
    }
    body.update(overrides)
    return body


def seed_window(client, stations, starts, rel_lo, rel_hi, value=None,
                zero_rels=()):
    """为每场每个站报送相对起算点 [rel_lo, rel_hi] 的全部小时。

    value(rel) 决定雨量；zero_rels 中的相对小时强制报零（验证零雨算实报）。
    """
    readings = []
    for label, start in starts:
        for st in stations:
            for rel in range(rel_lo, rel_hi + 1):
                if rel in zero_rels:
                    rain = 0.0
                elif value is not None:
                    rain = value(rel)
                else:
                    rain = round(0.5 + (rel % 7) * 0.3, 2)
                readings.append(reading(st, start + rel, rain))
    r = client.post("/readings/batch", json={"source": "seed", "readings": readings})
    assert r.status_code == 201, r.text
    return readings


STARTS = (("A", A_START), ("B", B_START))
STATIONS = ["RS-01", "RS-02"]


# ------------------------------------------------------------- 成功取样 / 建档

def test_sample_full_window_creates_archive_and_dedupes_rainfall(client):
    # N=2 W=3：所需并集为相对偏移 -3..1（共 5 小时），全部报齐
    seed_window(client, STATIONS, STARTS, -3, 1, zero_rels=(-3,))

    r = client.post("/rain-samples", json=sample_request())
    assert r.status_code == 201, r.text
    body = r.json()

    assert body["archive_id"] >= 1
    assert body["compare_hours"] == 2 and body["warmup_hours"] == 3
    assert body["station_ids"] == STATIONS
    assert body["pair_count"] == 2
    assert body["pairs"] == [
        {"pair_index": 0, "event_a_hour": iso(A_START), "event_b_hour": iso(B_START)},
        {"pair_index": 1, "event_a_hour": iso(A_START + 1),
         "event_b_hour": iso(B_START + 1)},
    ]

    # 2 场 × 2 站 × 5 小时 = 20 条，且 (event, station, hour) 唯一
    assert body["rainfall_count"] == 20
    rain = body["rainfall"]
    assert len(rain) == 20
    keys = {(x["event"], x["station_id"], x["hour"]) for x in rain}
    assert len(keys) == 20

    # 零雨热身小时如实交付为 0.0，角色为 warmup
    zero_item = next(x for x in rain
                     if x["event"] == "A" and x["station_id"] == "RS-01"
                     and x["hour"] == iso(A_START - 3))
    assert zero_item["rain_mm"] == 0.0
    assert zero_item["roles"] == ["warmup"]

    # 起算当小时既是第 0 对 comparison，又是第 1 对的热身小时
    anchor = next(x for x in rain
                  if x["event"] == "A" and x["station_id"] == "RS-01"
                  and x["hour"] == iso(A_START))
    assert set(anchor["roles"]) == {"comparison", "warmup"}

    # 按档号取回的内容与建档响应一致
    g = client.get(f"/rain-samples/{body['archive_id']}")
    assert g.status_code == 200
    assert g.json() == body

    # 列表含摘要
    lst = client.get("/rain-samples").json()
    assert len(lst) == 1
    assert lst[0]["archive_id"] == body["archive_id"]
    assert lst[0]["pair_count"] == 2 and lst[0]["rainfall_count"] == 20


def test_sample_zero_rain_only_still_qualifies(client):
    # 整个窗口全部零雨：零雨也是实报，两对都应成立
    seed_window(client, ["RS-01"], STARTS, -1, 0,
                value=lambda _rel: 0.0)
    r = client.post("/rain-samples",
                    json=sample_request(compare_hours=1, warmup_hours=1,
                                        station_ids=["RS-01"]))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["pair_count"] == 1
    assert body["rainfall_count"] == 4  # 2 场 × 1 站 × 2 小时
    assert all(x["rain_mm"] == 0.0 for x in body["rainfall"])


def test_sample_partial_qualification_archives_only_qualified_pair(client):
    # N=3 W=2，只报比较网格偏移 0,1,2：仅第 2 对（窗口 [0,2]）凑得齐
    seed_window(client, STATIONS, STARTS, 0, 2)

    r = client.post("/rain-samples",
                    json=sample_request(compare_hours=3, warmup_hours=2))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["pair_count"] == 1
    assert body["pairs"][0]["pair_index"] == 2
    assert body["pairs"][0]["event_a_hour"] == iso(A_START + 2)
    assert body["pairs"][0]["event_b_hour"] == iso(B_START + 2)

    # 档内雨量只覆盖合格对窗口 [0,2]：2 场 × 2 站 × 3 小时 = 12
    assert body["rainfall_count"] == 12
    hours_a = {x["hour"] for x in body["rainfall"] if x["event"] == "A"}
    assert hours_a == {iso(A_START), iso(A_START + 1), iso(A_START + 2)}

    # 偏移 0 在唯一合格对（i=2, W=2）中只是热身；偏移 2 是当小时
    off0 = next(x for x in body["rainfall"]
                if x["event"] == "A" and x["station_id"] == "RS-01"
                and x["hour"] == iso(A_START))
    off2 = next(x for x in body["rainfall"]
                if x["event"] == "A" and x["station_id"] == "RS-01"
                and x["hour"] == iso(A_START + 2))
    assert off0["roles"] == ["warmup"]
    assert off2["roles"] == ["comparison"]


def test_duplicate_station_ids_are_deduped(client):
    seed_window(client, ["RS-01"], STARTS, -3, 1)
    r = client.post("/rain-samples",
                    json=sample_request(station_ids=["RS-01", "RS-01"]))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["station_ids"] == ["RS-01"]
    assert body["rainfall_count"] == 10  # 2 场 × 1 站 × 5 小时


# ------------------------------------------------------------- 零配对：分场缺报

def test_sample_no_pair_returns_missing_by_event_without_archive(client):
    # 只报比较小时偏移 0,1；W=3 时第 0 对缺 -3,-2,-1，第 1 对缺 -2,-1 → 零对
    seed_window(client, STATIONS, STARTS, 0, 1)

    r = client.post("/rain-samples", json=sample_request())
    assert r.status_code == 422
    detail = r.json()["detail"]
    assert detail["code"] == "no_qualified_pair"
    assert "热身" in detail["message"]

    missing = detail["missing_by_event"]
    assert [e["event"] for e in missing] == ["A", "B"]
    for ev, start in (("A", A_START), ("B", B_START)):
        entry = next(e for e in missing if e["event"] == ev)
        assert entry["required_start"] == iso(start - 3)
        assert entry["required_end"] == iso(start + 1)
        assert {s["station_id"] for s in entry["stations"]} == set(STATIONS)
        for st in entry["stations"]:
            assert st["missing_hours"] == [
                {"start": iso(start - 3), "end": iso(start - 1), "hours": 3}]

    # 零配对不产生档
    assert client.get("/rain-samples").json() == []
    assert client.get("/rain-samples/1").status_code == 404


def test_sample_no_pair_reports_only_missing_stations(client):
    # RS-01 全报齐，RS-02 完全没报 → 缺报清单只含 RS-02
    seed_window(client, ["RS-01"], STARTS, -3, 1)
    r = client.post("/rain-samples", json=sample_request())
    assert r.status_code == 422
    missing = r.json()["detail"]["missing_by_event"]
    for entry in missing:
        assert [s["station_id"] for s in entry["stations"]] == ["RS-02"]
        assert entry["stations"][0]["missing_hours"] == [
            {"start": entry["required_start"], "end": entry["required_end"],
             "hours": 5}]


# ------------------------------------------------------------- 快照不可变 / 重取样

def test_archive_is_frozen_when_readings_corrected_afterwards(client):
    seed_window(client, ["RS-01"], STARTS, -3, 1)

    r1 = client.post("/rain-samples",
                     json=sample_request(station_ids=["RS-01"]))
    assert r1.status_code == 201, r1.text
    arc1 = r1.json()
    key = ("A", "RS-01", iso(A_START))
    old_value = next(x["rain_mm"] for x in arc1["rainfall"]
                     if (x["event"], x["station_id"], x["hour"]) == key)

    # 取数期间照常接收补报/更正
    r = client.post("/readings/batch", json={"readings": [
        reading("RS-01", A_START, 9.9)]})
    assert r.status_code == 201

    # 旧档仍是当时内容
    got1 = client.get(f"/rain-samples/{arc1['archive_id']}").json()
    assert next(x["rain_mm"] for x in got1["rainfall"]
                if (x["event"], x["station_id"], x["hour"]) == key) == old_value
    assert old_value != 9.9

    # 同参数重取样 → 新档，用现行已提交雨量
    r2 = client.post("/rain-samples",
                     json=sample_request(station_ids=["RS-01"]))
    assert r2.status_code == 201
    arc2 = r2.json()
    assert arc2["archive_id"] != arc1["archive_id"]
    assert next(x["rain_mm"] for x in arc2["rainfall"]
                if (x["event"], x["station_id"], x["hour"]) == key) == 9.9

    # 旧档号依旧取回旧内容；列表为两份新档在前
    assert client.get(f"/rain-samples/{arc1['archive_id']}").json()[
        "rainfall_count"] == arc1["rainfall_count"]
    listing = client.get("/rain-samples").json()
    assert [a["archive_id"] for a in listing] == [arc2["archive_id"],
                                                  arc1["archive_id"]]


def test_change_warmup_length_each_success_new_archive_old_kept(client):
    seed_window(client, STATIONS, STARTS, -3, 1)

    r_w3 = client.post("/rain-samples", json=sample_request(warmup_hours=3))
    assert r_w3.status_code == 201, r_w3.text
    arc_w3 = r_w3.json()
    assert arc_w3["warmup_hours"] == 3 and arc_w3["rainfall_count"] == 20

    # 改小热身长度重取样：窗口并集缩为相对 -1..1（3 小时）
    r_w1 = client.post("/rain-samples", json=sample_request(warmup_hours=1))
    assert r_w1.status_code == 201, r_w1.text
    arc_w1 = r_w1.json()
    assert arc_w1["archive_id"] != arc_w3["archive_id"]
    assert arc_w1["warmup_hours"] == 1
    assert arc_w1["pair_count"] == 2
    assert arc_w1["rainfall_count"] == 12  # 2 场 × 2 站 × 3 小时

    # 旧档不受影响
    old = client.get(f"/rain-samples/{arc_w3['archive_id']}").json()
    assert old["warmup_hours"] == 3 and old["rainfall_count"] == 20
    new = client.get(f"/rain-samples/{arc_w1['archive_id']}").json()
    assert new["warmup_hours"] == 1 and new["rainfall_count"] == 12


def test_backfill_warmup_turns_failure_into_new_archive(client):
    """演示场景的 API 版：热身缺报 → 422 分场缺报 → 补齐 → 重取样成功。"""
    # 补齐前：只有比较小时
    seed_window(client, STATIONS, STARTS, 0, 1)
    r = client.post("/rain-samples", json=sample_request())
    assert r.status_code == 422
    assert len(r.json()["detail"]["missing_by_event"]) == 2

    # 补齐两场各站热身小时 -3,-2,-1（含零雨）
    seed_window(client, STATIONS, STARTS, -3, -1,
               value=lambda rel: 0.0 if rel == -2 else 1.5)
    r = client.post("/rain-samples", json=sample_request())
    assert r.status_code == 201, r.text
    arc = r.json()
    assert arc["pair_count"] == 2 and arc["rainfall_count"] == 20


# ------------------------------------------------------------- 校验 / 404

def test_get_unknown_archive_404(client):
    assert client.get("/rain-samples/999").status_code == 404


@pytest.mark.parametrize("overrides", [
    {"compare_hours": 0},
    {"compare_hours": -2},
    {"warmup_hours": -1},
    {"station_ids": []},
    {"station_ids": [""]},
    {"station_ids": ["x" * 65]},
    {"event_a_start": "2026-07-01T00:30:00Z"},   # 非整点
])
def test_invalid_sample_requests_rejected(client, overrides):
    r = client.post("/rain-samples", json=sample_request(**overrides))
    assert r.status_code == 422, (overrides, r.status_code, r.text)


def test_other_timezone_integer_hour_accepted_and_normalized_to_utc(client):
    # 08:00+02:00 == 06:00Z，是 UTC 整点；配对时刻按 UTC 序号计算
    seed_window(client, STATIONS, (("A", A_START), ("B", B_START_06)), -3, 1)
    r = client.post("/rain-samples", json=sample_request(
        event_b_start="2026-07-15T08:00:00+02:00"))
    assert r.status_code == 201, r.text
    body = r.json()
    assert body["event_b_start"] == iso(B_START_06)
    assert body["pairs"][0]["event_b_hour"] == iso(B_START_06)


def test_naive_datetime_rejected(client):
    r = client.post("/rain-samples", json=sample_request(
        event_a_start="2026-07-01T00:00:00"))
    assert r.status_code == 422


def test_missing_required_field_rejected(client):
    body = sample_request()
    del body["station_ids"]
    r = client.post("/rain-samples", json=body)
    assert r.status_code == 422


def test_health_still_ok(client):
    assert client.get("/health").json() == {"status": "ok"}
