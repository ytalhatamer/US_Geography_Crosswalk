"""Request/response models. Geography and weight enums come from pipeline.registry.

Examples use real values from the built store so the docs show what the API actually returns.
"""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from pipeline.registry import GEOGRAPHIES, WEIGHTS

GeoType = Enum("GeoType", {g.token: g.token for g in GEOGRAPHIES}, type=str)
WeightType = Enum("WeightType", {w.token: w.token for w in WEIGHTS}, type=str)

MAX_LOOKUP_IDS = 50_000


class GeographyInfo(BaseModel):
    token: str = Field(description="Name used in URLs and request bodies", examples=["CensusTract"])
    label: str = Field(examples=["Census tract"])
    geocorr_code: str = Field(description="Geocorr 2022 code it was downloaded as", examples=["tract"])
    geoid_length: int = Field(description="Characters in a GEOID of this type", examples=[11])
    has_boundaries: bool = Field(description="Map tiles exist for this type (frontend/tiles/{token}.pmtiles), "
                                             "so the map app can draw it", examples=[True])


class WeightInfo(BaseModel):
    token: str = Field(examples=["Population"])
    label: str = Field(examples=["Population (2020 census)"])
    geocorr_code: str = Field(examples=["pop20"])


class Catalog(BaseModel):
    geographies: list[GeographyInfo]
    weights: list[WeightInfo]
    available_pairs: int = Field(description="(weight, source, target) crosswalks loaded; 546 when complete",
                                 examples=[546])
    build_id: str = Field(description="Changes whenever the data is rebuilt; also the ETag",
                          examples=["1791009931"])


class GeographyRecord(BaseModel):
    geo_type: str = Field(examples=["County"])
    geoid: str = Field(examples=["01001"])
    name: str | None = Field(examples=["Autauga AL"])
    state_fips: str | None = Field(description="NULL for ZCTA and CBSA, which can cross state lines",
                                   examples=["01"])


class GeographyPage(BaseModel):
    geo_type: str = Field(examples=["ZCTA"])
    total: int = Field(description="Matches before limit/offset", examples=[1])
    items: list[GeographyRecord]


class GeoidMatches(BaseModel):
    geoid: str = Field(examples=["01001"])
    matches: list[GeographyRecord] = Field(
        description="Every geography type with this exact GEOID; empty if none",
        examples=[[{"geo_type": "County", "geoid": "01001", "name": "Autauga AL", "state_fips": "01"},
                   {"geo_type": "ZCTA", "geoid": "01001", "name": "Agawam, MA", "state_fips": None}]])


class CrosswalkRow(BaseModel):
    source_geoid: str = Field(examples=["01001020100"])
    target_geoid: str | None = Field(
        description="NULL for the part of the source outside every target area", examples=["36067"])
    target_name: str | None = Field(
        description='Target name, or "[not in any ZCTA]" etc. when target_geoid is NULL',
        examples=["Prattville, AL"])
    weight_value: float = Field(
        description="Population, housing units or land sq. mi. in the source ∩ target intersection",
        examples=[1775])
    afact: float | None = Field(
        description="Share of the source's weight in the target, exact (recomputed from weights). "
                    "Sums to 1 per source. NULL when the source has zero total weight.",
        examples=[1.0])
    afact_geocorr: float | None = Field(description="Geocorr's published afact, rounded to 4 decimals",
                                        examples=[1.0])
    afact_reverse: float | None = Field(description="Share of the target's weight coming from this source",
                                        examples=[0.0645])


class CrosswalkResponse(BaseModel):
    source: str = Field(examples=["CensusTract"])
    target: str = Field(examples=["ZCTA"])
    weight: str = Field(examples=["Population"])
    rows: list[CrosswalkRow]
    not_found: list[str] = Field(description="Well-formed IDs with no rows in this crosswalk",
                                 examples=[[]])


class LookupRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"ids": ["01001020100", "01001020200"], "weight": "Population"}]})

    weight: WeightType = WeightType.Population
    ids: list[str] = Field(min_length=1, max_length=MAX_LOOKUP_IDS,
                           description=f"Source GEOIDs, up to {MAX_LOOKUP_IDS:,}")
    include_unassigned: bool = Field(True, description='Include "[not in any …]" rows')


class ApportionRequest(BaseModel):
    model_config = ConfigDict(json_schema_extra={"examples": [
        {"source": "CensusTract", "target": "ZCTA", "weight": "Population", "method": "sum",
         "values": {"01001020100": 100, "01001020200": 50}}]})

    source: GeoType
    target: GeoType
    weight: WeightType = WeightType.Population
    values: dict[str, float] = Field(min_length=1, max_length=MAX_LOOKUP_IDS,
                                     description="Source GEOID → value")
    method: Literal["sum", "mean"] = Field(
        "sum",
        description="`sum` for counts (Σ value × afact). `mean` for rates, medians and other "
                    "averages (weighted by intersection weight).",
    )


class ApportionedValue(BaseModel):
    target_geoid: str = Field(examples=["36067"])
    target_name: str | None = Field(examples=["Prattville, AL"])
    value: float | None = Field(examples=[150.0])
    source_count: int = Field(description="Source areas that contributed", examples=[2])


class ApportionResponse(BaseModel):
    source: str = Field(examples=["CensusTract"])
    target: str = Field(examples=["ZCTA"])
    weight: str = Field(examples=["Population"])
    method: str = Field(examples=["sum"])
    results: list[ApportionedValue]
    unassigned_value: float = Field(description="sum: value that falls outside every target area",
                                    examples=[0.0])
    not_found: list[str] = Field(description="Well-formed source IDs not in this crosswalk",
                                 examples=[[]])
    zero_weight: list[str] = Field(
        description="sum: sources with zero total weight, so their value could not be distributed",
        examples=[[]])
