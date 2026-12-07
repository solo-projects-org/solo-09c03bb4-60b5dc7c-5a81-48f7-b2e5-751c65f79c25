"""Pydantic 请求/响应模型。"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from pydantic import BaseModel, Field, field_validator


class ReadingIn(BaseModel):
    station_id: str = Field(..., min_length=1, max_length=64)
    hour: datetime
    rain_mm: float = Field(..., ge=0)


class BatchSubmit(BaseModel):
    source: str = Field(default="manual", max_length=64, description="报送来源/批次说明")
    readings: List[ReadingIn] = Field(..., min_length=1)


class BatchItemResult(BaseModel):
    station_id: str
    hour: str
    rain_mm: float
    action: str  # inserted | corrected
    previous_rain_mm: Optional[float] = None


class BatchResponse(BaseModel):
    batch_id: int
    accepted: int
    corrected: int
    inserted: int
    anchor_zero_warnings: List[str] = Field(default_factory=list)
    items: List[BatchItemResult]


class CaseCreate(BaseModel):
    station_id: str = Field(..., min_length=1, max_length=64)
    first_hour: datetime
    second_hour: datetime


class HourRange(BaseModel):
    start: str
    end: str
    hours: int


class CaseResponse(BaseModel):
    case_id: int
    station_id: str
    first_hour: str
    second_hour: str
    status: str  # open | closed
    verdict: str  # same | split | undetermined
    reason: str
    split_window: Optional[HourRange] = None
    needed_hours: List[HourRange] = Field(default_factory=list)
    needed_count: int
    batch_id: Optional[int] = Field(
        description="产生当前判定的批次；非持久化试判时为 null")


class RejudgeSubmit(BaseModel):
    readings: List[ReadingIn] = Field(..., min_length=1)
    persist: bool = Field(
        default=False,
        description="true=先把本批报送入库再重判；false=只用提交数据试判，不改库",
    )
    source: str = Field(default="rejudge", max_length=64)


class RejudgeResponse(BaseModel):
    case_id: int
    verdict: str
    reason: str
    split_window: Optional[HourRange] = None
    needed_hours: List[HourRange] = Field(default_factory=list)
    needed_count: int
    persisted_batch_id: Optional[int] = None


class ReadingOut(BaseModel):
    station_id: str
    hour: str
    rain_mm: float


class HistoryEntry(BaseModel):
    batch_id: int
    changed_at: str
    rain_mm: float
    previous_rain_mm: Optional[float]


# ------------------------------------------------------------- 雨量取样对照档

class RainSampleRequest(BaseModel):
    """两场积水复演的逐小时雨量取样请求。

    第 i 对（i 从 0 开始）把 A 场 ``event_a_start + i`` 与 B 场
    ``event_b_start + i`` 配成一对；每对要求两场所有站在当小时及紧邻其前
    ``warmup_hours`` 个热身小时都有实报（零雨也算）。
    """

    event_a_start: datetime = Field(..., description="第一场 UTC 起算整点，如 2026-07-01T00:00:00Z")
    event_b_start: datetime = Field(..., description="第二场 UTC 起算整点，如 2026-07-15T00:00:00Z")
    compare_hours: int = Field(..., ge=1, le=100_000, description="比较小时数 N，从各自起算点开始逐小时配对")
    warmup_hours: int = Field(default=0, ge=0, le=100_000, description="每对当小时紧邻其前的热身小时数 W")
    station_ids: List[str] = Field(..., min_length=1, description="两场共用的站号列表")
    source: str = Field(default="rain-sample", max_length=64, description="取样来源/说明")

    @field_validator("station_ids")
    @classmethod
    def _normalize_station_ids(cls, value: List[str]) -> List[str]:
        cleaned: List[str] = []
        for station in value:
            if not isinstance(station, str) or not station.strip():
                raise ValueError("站号不能为空字符串")
            station = station.strip()
            if len(station) > 64:
                raise ValueError(f"站号长度不能超过 64：{station}")
            if station not in cleaned:  # 重复站号去重，保证每站只处理一次
                cleaned.append(station)
        return cleaned


class SamplePairOut(BaseModel):
    pair_index: int
    event_a_hour: str
    event_b_hour: str


class SampleRainItemOut(BaseModel):
    event: str = Field(..., description="场次标签 A / B")
    station_id: str
    hour: str
    rain_mm: float
    roles: List[str] = Field(
        default_factory=list,
        description="该小时在本档中的用途：comparison=某对当小时；warmup=某对热身时段")


class RainSampleArchiveOut(BaseModel):
    archive_id: int
    created_at: str
    source: str
    event_a_start: str
    event_b_start: str
    compare_hours: int
    warmup_hours: int
    station_ids: List[str]
    pair_count: int
    pairs: List[SamplePairOut]
    rainfall_count: int
    rainfall: List[SampleRainItemOut]


class RainSampleSummaryOut(BaseModel):
    archive_id: int
    created_at: str
    source: str
    event_a_start: str
    event_b_start: str
    compare_hours: int
    warmup_hours: int
    station_ids: List[str]
    pair_count: int
    rainfall_count: int


class MissingStationOut(BaseModel):
    station_id: str
    missing_hours: List[HourRange]


class EventMissingOut(BaseModel):
    event: str
    required_start: str
    required_end: str
    stations: List[MissingStationOut]


class NoQualifiedPairDetail(BaseModel):
    """零配对时 HTTP 422 的结构化 detail：只按场次返回缺报站号和时段。"""

    code: str = "no_qualified_pair"
    message: str
    missing_by_event: List[EventMissingOut]
