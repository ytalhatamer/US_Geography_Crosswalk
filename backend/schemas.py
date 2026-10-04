"""Request/response models. Geography and weight enums come from pipeline.registry."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field

from pipeline.registry import GEOGRAPHIES, WEIGHTS

GeoType = Enum("GeoType", {g.token: g.token for g in GEOGRAPHIES}, type=str)
WeightType = Enum("WeightType", {w.token: w.token for w in WEIGHTS}, type=str)

MAX_LOOKUP_IDS = 50_000


class GeographyInfo(BaseModel):
    token: str
    label: str
    geocorr_code: str
    geoid_length: int


class WeightInfo(BaseModel):
    token: str
    label: str
    geocorr_code: str


class Catalog(BaseModel):
    geographies: list[GeographyInfo]
    weights: list[WeightInfo]
    available_pairs: int
    build_id: str


class GeographyRecord(BaseModel):
    geoid: str
    name: str | None
    state_fips: str | None


class GeographyPage(BaseModel):
    geo_type: str
    total: int
    items: list[GeographyRecord]


class CrosswalkRow(BaseModel):
    source_geoid: str
    target_geoid: str | None = Field(description="NULL when the piece is in no target area")
    target_name: str | None
    weight_value: float = Field(description="Weight (population, housing units or sq. miles) in the intersection")
    afact: float | None = Field(
        description="Share of the source's weight falling in the target (exact, recomputed from "
                    "weights); NULL if the source has zero weight")
    afact_geocorr: float | None = Field(description="Geocorr's published afact, rounded to 4 decimals")
    afact_reverse: float | None = Field(description="Share of the target's weight coming from the source")


class CrosswalkResponse(BaseModel):
    source: str
    target: str
    weight: str
    rows: list[CrosswalkRow]
    not_found: list[str]


class LookupRequest(BaseModel):
    weight: WeightType = WeightType.Population
    ids: list[str] = Field(min_length=1, max_length=MAX_LOOKUP_IDS)
    include_unassigned: bool = True


class ApportionRequest(BaseModel):
    source: GeoType
    target: GeoType
    weight: WeightType = WeightType.Population
    values: dict[str, float] = Field(min_length=1, max_length=MAX_LOOKUP_IDS,
                                     description="source GEOID -> value")
    method: Literal["sum", "mean"] = Field(
        "sum",
        description="sum: counts (value × afact). mean: rates/medians, weighted by intersection weight.",
    )


class ApportionedValue(BaseModel):
    target_geoid: str
    target_name: str | None
    value: float | None
    source_count: int


class ApportionResponse(BaseModel):
    source: str
    target: str
    weight: str
    method: str
    results: list[ApportionedValue]
    unassigned_value: float = Field(description="sum method: value falling outside every target area")
    not_found: list[str]
    zero_weight: list[str] = Field(
        description="sum method: sources with zero total weight, whose value could not be distributed")
