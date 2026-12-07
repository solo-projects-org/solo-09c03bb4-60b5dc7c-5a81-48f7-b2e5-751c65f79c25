"""雨量取样核心：两场逐小时配对与覆盖判定。

场景：建模员要对照两场积水复演的误差。给定两场各自的 UTC 起算整点
``start_a`` / ``start_b``、比较小时数 ``N``、热身小时数 ``W`` 与站号列表，
从各自起算点开始逐小时配对：

    第 i 对（i = 0..N-1）：A 场时刻 start_a + i，B 场时刻 start_b + i。

第 i 对要求**每场每站**在当小时及其紧邻其前的 W 个热身小时
（绝对小时区间 ``[start_E + i - W, start_E + i]``，两端包含）都有实报；
零雨读数也算实报（只要 readings 表中存在该 (站, 小时) 行）。

实现沿用本仓库的区间法，不逐对×逐小时展开：

- 对每个 (场次, 站)，把所需并集 ``[start_E-W, start_E+N-1]`` 内的缺报
  小时合并成连续区间；
- 一个缺报绝对小时 ``m``（相对起算点偏移 ``r = m - start_E``）落在第 i 对
  窗口 ``[i-W, i]`` 内当且仅当 ``i ∈ [r, r+W]``；故一个缺报段
  ``[r_lo, r_hi]`` 使配对序号区间 ``[r_lo, r_hi+W]`` 失效（裁剪到
  ``[0, N-1]``）；
- 汇总两场所有站的失效序号区间并求并，其在 ``[0, N-1]`` 上的补集即合格对；
- 档内逐时雨量只取**合格配对**窗口的并集，按 ``(场次, 站, 小时)`` 去重，
  因此每场每站每小时只交付一次。

本模块只做纯计算；取数与冻结持久化在 ``app/db.py`` / ``app/main.py``。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Mapping, Tuple

from . import intervals as iv

# (场次标签, 站号, 绝对小时序号) -> 该小时已提交雨量
ReadingKey = Tuple[str, str, int]


@dataclass(frozen=True)
class SampleSpec:
    event_a_start: int
    event_b_start: int
    compare_hours: int
    warmup_hours: int
    station_ids: Tuple[str, ...]


@dataclass
class MissingStation:
    """单个站在某场所需时段内的缺报连续区间（绝对小时坐标）。"""

    station_id: str
    intervals: List[Tuple[int, int]]


@dataclass
class EventMissing:
    """按场次汇总的缺报站号与时段。"""

    event: str  # "A" | "B"
    start_hour: int  # 所需并集起点 = 起算点 - W
    end_hour: int  # 所需并集终点 = 起算点 + N - 1
    stations: List[MissingStation]


@dataclass
class SamplePlan:
    qualified_indices: List[int]
    qualified_pair_intervals: List[Tuple[int, int]]
    # 去重后的交付雨量：键 (event, station, hour)
    rainfall: Dict[ReadingKey, float]
    missing_by_event: List[EventMissing]


def plan_sample(
    spec: SampleSpec,
    readings: Mapping[ReadingKey, float],
) -> SamplePlan:
    """依据某一时刻的已提交读数快照计算取样计划。

    ``readings`` 只需包含两场所需并集范围内的读数（缺键即缺报）。
    返回合格配对序号、去重雨量以及零配对时用于退回的分场缺报清单。
    """
    n, w = spec.compare_hours, spec.warmup_hours
    if n < 1:
        raise ValueError("compare_hours 必须 >= 1")
    if w < 0:
        raise ValueError("warmup_hours 不能为负")
    if not spec.station_ids:
        raise ValueError("station_ids 不能为空")

    events: Tuple[Tuple[str, int], ...] = (
        ("A", spec.event_a_start),
        ("B", spec.event_b_start),
    )

    bad_pair_intervals: List[Tuple[int, int]] = []
    missing_by_event: List[EventMissing] = []

    for label, start in events:
        union_lo = start - w
        union_hi = start + n - 1
        event_missing: List[MissingStation] = []

        for station in spec.station_ids:
            reported_pts = sorted(
                h
                for (lab, st, h) in readings
                if lab == label and st == station and union_lo <= h <= union_hi
            )
            reported_iv = iv.points_to_intervals(reported_pts)
            missing_iv = iv.subtract([(union_lo, union_hi)], reported_iv)

            if missing_iv:
                event_missing.append(MissingStation(station, missing_iv))

            for ms, me in missing_iv:
                # 缺报段换算为相对本场起算点的偏移区间
                r_lo, r_hi = ms - start, me - start
                # 该缺报段命中的配对序号并集 = [r_lo, r_hi + W]
                p_lo = max(0, r_lo)
                p_hi = min(n - 1, r_hi + w)
                if p_lo <= p_hi:
                    bad_pair_intervals.append((p_lo, p_hi))

        missing_by_event.append(
            EventMissing(
                event=label,
                start_hour=union_lo,
                end_hour=union_hi,
                stations=event_missing,
            )
        )

    bad = iv.normalize(bad_pair_intervals)
    qualified_iv = iv.subtract([(0, n - 1)], bad)
    qualified_indices = [i for s, e in qualified_iv for i in range(s, e + 1)]

    # 合格配对各自窗口 [i-W, i]（相对偏移）的并集；档内雨量只覆盖这里
    window_iv = iv.normalize([(i - w, i) for i in qualified_indices])

    rainfall: Dict[ReadingKey, float] = {}
    for label, start in events:
        for rel_s, rel_e in window_iv:
            for rel in range(rel_s, rel_e + 1):
                hour = start + rel
                for station in spec.station_ids:
                    key = (label, station, hour)
                    if key not in readings:
                        # 覆盖判定已保证合格窗口内全部有读数；到这里说明取数不一致
                        raise KeyError(f"合格配对窗口内缺少读数：{key}")
                    rainfall[key] = float(readings[key])

    return SamplePlan(
        qualified_indices=qualified_indices,
        qualified_pair_intervals=qualified_iv,
        rainfall=rainfall,
        missing_by_event=missing_by_event,
    )


def role_intervals(
    pair_indices: List[int], warmup_hours: int
) -> Tuple[List[Tuple[int, int]], List[Tuple[int, int]]]:
    """由存档配对序号推导每个交付小时的角色区间（坐标为相对起算点偏移）。

    返回 ``(comparison_iv, warmup_iv)``：
    - comparison：偏移等于某个合格配对序号（即该对的“当小时”）；
    - warmup：落在某个合格配对的 ``[i-W, i-1]`` 热身段内。
    同一小时可同时具有两种角色（相邻配对的窗口重叠）。
    """
    comparison = iv.normalize([(i, i) for i in pair_indices])
    warmup: List[Tuple[int, int]] = []
    if warmup_hours > 0:
        warmup = iv.normalize([(i - warmup_hours, i - 1) for i in pair_indices])
    return comparison, warmup


def interval_contains(intervals: List[Tuple[int, int]], x: int) -> bool:
    """有序不相交区间列表上的点包含判定。"""
    for s, e in intervals:
        if s <= x <= e:
            return True
        if s > x:
            return False
    return False
