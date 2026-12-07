"""取样核心逻辑测试：与朴素逐小时参考实现对拍，并做小规模穷举。

另含区间法规模测试：10 万小时断档/大热身窗口下不逐对展开。
"""
from __future__ import annotations

import itertools
import random
import time

import pytest

from app.sample import SampleSpec, interval_contains, plan_sample, role_intervals


def make_spec(n: int, w: int, stations=("S1",)) -> SampleSpec:
    return SampleSpec(event_a_start=10_000, event_b_start=20_000,
                     compare_hours=n, warmup_hours=w, station_ids=tuple(stations))


def naive_qualified(spec: SampleSpec, readings: dict) -> list[int]:
    """朴素参考：逐对 × 每场每站 × 窗口逐小时查键存在性。"""
    qualified = []
    for i in range(spec.compare_hours):
        ok = True
        for label, start in (("A", spec.event_a_start),
                             ("B", spec.event_b_start)):
            for station in spec.station_ids:
                for rel in range(i - spec.warmup_hours, i + 1):
                    if (label, station, start + rel) not in readings:
                        ok = False
        if ok:
            qualified.append(i)
    return qualified


def naive_rainfall(spec: SampleSpec, readings: dict, qualified: list[int]) -> dict:
    out = {}
    for i in qualified:
        for label, start in (("A", spec.event_a_start),
                             ("B", spec.event_b_start)):
            for station in spec.station_ids:
                for rel in range(i - spec.warmup_hours, i + 1):
                    key = (label, station, start + rel)
                    out[key] = readings[key]
    return out


@pytest.mark.parametrize("n,w", [
    (1, 0), (1, 1), (1, 2),
    (2, 0), (2, 1), (2, 2),
    (3, 0), (3, 1), (3, 2),
])
def test_plan_matches_naive_for_all_presence_patterns(n, w):
    """对两场并集 U=[-W, N-1] 的每个小时枚举 缺报/实报 两种状态。

    实报值取 0 或正数交替，顺带验证零雨与有雨同等视为实报。
    """
    spec = make_spec(n, w)
    union_rels = list(range(-w, n))  # U 的相对偏移，长度 n+w
    # 每场各有 n+w 个小时位，两场独立枚举
    for bits_a in itertools.product((0, 1), repeat=len(union_rels)):
        for bits_b in itertools.product((0, 1), repeat=len(union_rels)):
            readings = {}
            for label, start, bits in (
                    ("A", spec.event_a_start, bits_a),
                    ("B", spec.event_b_start, bits_b)):
                for rel, present in zip(union_rels, bits):
                    if present:
                        # 偶位报零雨、奇位报有雨，验证值原样冻结
                        readings[(label, "S1", start + rel)] = (
                            0.0 if rel % 2 == 0 else 2.5)
            plan = plan_sample(spec, readings)
            expected_q = naive_qualified(spec, readings)
            assert plan.qualified_indices == expected_q

            expected_rain = naive_rainfall(spec, readings, expected_q)
            assert plan.rainfall == expected_rain
            # 每键只出现一次（字典天然去重），且值与提交一致
            assert len(plan.rainfall) == len(expected_rain)

            # 缺报清单与实际缺键一致（按场/站/区间）
            for event_missing in plan.missing_by_event:
                start = (spec.event_a_start if event_missing.event == "A"
                         else spec.event_b_start)
                missing_pts = {
                    start + rel for rel in union_rels
                    if (event_missing.event, "S1", start + rel) not in readings}
                listed = {h for s, e in event_missing.stations[0].intervals
                          for h in range(s, e + 1)} if event_missing.stations else set()
                assert listed == missing_pts


def test_plan_random_multi_station_matches_naive():
    rng = random.Random(20261207)
    for _ in range(300):
        n = rng.randint(1, 8)
        w = rng.randint(0, 6)
        stations = ("S1", "S2", "S3")
        spec = make_spec(n, w, stations)
        readings = {}
        for label, start in (("A", spec.event_a_start),
                             ("B", spec.event_b_start)):
            for st in stations:
                for rel in range(-w, n):
                    if rng.random() < 0.65:
                        readings[(label, st, start + rel)] = rng.choice(
                            [0.0, 0.0, rng.uniform(0.1, 20.0)])
        plan = plan_sample(spec, readings)
        expected_q = naive_qualified(spec, readings)
        assert plan.qualified_indices == expected_q
        assert plan.rainfall == naive_rainfall(spec, readings, expected_q)

        # 缺报报告覆盖所有站，且只列有缺报的站
        for em in plan.missing_by_event:
            starts = {"A": spec.event_a_start, "B": spec.event_b_start}
            for ms in em.stations:
                assert ms.intervals  # 非空才会出现
                for s, e in ms.intervals:
                    for h in range(s, e + 1):
                        assert (em.event, ms.station_id, h) not in readings


def test_all_pairs_qualified_when_everything_reported():
    n, w = 5, 2
    spec = make_spec(n, w)
    readings = {}
    for label, start in (("A", spec.event_a_start),
                         ("B", spec.event_b_start)):
        for rel in range(-w, n):
            readings[(label, "S1", start + rel)] = 1.0
    plan = plan_sample(spec, readings)
    assert plan.qualified_indices == list(range(n))
    # 交付并集 = [-W, N-1] 共 N+W 小时 × 2 场 × 1 站
    assert len(plan.rainfall) == 2 * (n + w)
    assert plan.missing_by_event[0].stations == []


def test_role_intervals_overlap_roles():
    # 合格对 0、2，W=2：comparison=[0,0]∪[2,2]；
    # warmup 各对为 [-2,-1] 与 [0,1]，相邻被 normalize 合并为 [-2,1]
    comp, warm = role_intervals([0, 2], 2)
    assert comp == [(0, 0), (2, 2)]
    assert warm == [(-2, 1)]
    assert interval_contains(comp, 0) and interval_contains(warm, 0)
    assert not interval_contains(comp, 1) and interval_contains(warm, 1)
    assert interval_contains(comp, 2) and not interval_contains(warm, 2)
    # W=0 没有热身区间
    comp0, warm0 = role_intervals([1, 2], 0)
    assert comp0 == [(1, 2)] and warm0 == []


def test_huge_window_and_grid_uses_intervals_not_expansion():
    n, w = 100_000, 24
    spec = make_spec(n, w, ("S1", "S2"))
    start = time.perf_counter()
    plan = plan_sample(spec, {})  # 全部缺报
    elapsed = time.perf_counter() - start
    assert plan.qualified_indices == []
    assert plan.rainfall == {}
    # 每场每站只有一个缺报大区间，且失效配对区间为单个 [0, N-1]
    for em in plan.missing_by_event:
        assert len(em.stations) == 2
        for ms in em.stations:
            assert ms.intervals == [(em.start_hour, em.end_hour)]
    assert plan.qualified_pair_intervals == []
    assert elapsed < 1.0


def test_huge_grid_partial_coverage_compact():
    n, w = 100_000, 0
    spec = make_spec(n, w)
    # 仅中间一个小时有报 → 只有该序号配对合格（W=0）
    readings = {("A", "S1", spec.event_a_start + 50_000): 1.0,
                ("B", "S1", spec.event_b_start + 50_000): 1.0}
    plan = plan_sample(spec, readings)
    assert plan.qualified_indices == [50_000]
    assert plan.qualified_pair_intervals == [(50_000, 50_000)]
    assert set(plan.rainfall) == {
        ("A", "S1", spec.event_a_start + 50_000),
        ("B", "S1", spec.event_b_start + 50_000)}
