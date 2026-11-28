"""Single source of truth for geographies, weights and states used by Geocorr 2022.

Imported by the downloader, the store builder and the API.
"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import permutations


UNASSIGNED_MIN_WIDTH = 5


@dataclass(frozen=True)
class Component:
    column: str         # column name in the Geocorr CSV header row
    width: int          # zero-padded width inside the GEOID
    chars: str = r"\d"  # regex class of allowed characters (SLD codes have letters, e.g. VT "A-1")


@dataclass(frozen=True)
class Geography:
    token: str                        # used in filenames and the API, e.g. "CensusTract"
    code: str                         # Geocorr form value (g1_/g2_)
    label: str
    components: tuple[Component, ...]
    name_column: str | None = None    # descriptive name column in the CSV, if any
    unassigned_codes: tuple[str, ...] = ()  # extra last-part codes meaning "[not in any X]"

    @property
    def geoid_length(self) -> int:
        return sum(c.width for c in self.components)

    @property
    def geoid_pattern(self) -> str:
        """Regex (full match) for a valid GEOID, e.g. \\d{2}[0-9A-Z-]{3} for state legislative districts."""
        return "".join(f"{c.chars}{{{c.width}}}" for c in self.components)

    @property
    def numeric(self) -> bool:
        return all(c.chars == r"\d" for c in self.components)

    def has_unassigned_code(self, last_part: str) -> bool:
        """Geocorr marks "[not in any X]" with 99999 on 5-digit codes (block group 9 is real)
        and with ZZ / ZZZ on congressional / state legislative districts."""
        if last_part.upper() in self.unassigned_codes:
            return True
        return self.components[-1].width >= UNASSIGNED_MIN_WIDTH and set(last_part) == {"9"}

    def build_geoid(self, row: dict[str, str]) -> str | None:
        """Build the GEOID from a CSV row; None when the area is unassigned (e.g. "[not in a ZCTA]")."""
        parts = []
        for comp in self.components:
            raw = row[comp.column].strip().replace(".", "")
            if not raw:
                return None
            parts.append(raw.zfill(comp.width))
        if self.has_unassigned_code(parts[-1]):
            return None
        return "".join(parts)


_STATE = Component("state", 2)
_COUNTY = Component("county", 5)
_TRACT = Component("tract", 6)
_SLD_CHARS = "[0-9A-Z-]"  # Vermont uses letters ("ADD", "A-1"); Nebraska has no lower house (blank)

GEOGRAPHIES: tuple[Geography, ...] = (
    Geography("CensusBlockGroup", "blockgroup", "Census block group",
              (_COUNTY, _TRACT, Component("blockgroup", 1))),
    Geography("CensusTract", "tract", "Census tract", (_COUNTY, _TRACT)),
    Geography("ZCTA", "zcta", "ZIP Code Tabulation Area", (Component("zcta", 5),), "ZIPName"),
    Geography("County", "county", "County", (_COUNTY,), "CountyName"),
    Geography("Place", "place", "Place / city / town / village / CDP",
              (_STATE, Component("place", 5)), "PlaceName"),
    # The 2025 school district vintages are listed on the Geocorr form but fail server-side
    # ("ERROR: Variable SDUNI25 not found", verified 2026-10-02), so the 2020 vintages are used.
    Geography("UnifiedSchoolDistrict", "sduni20", "Unified school district",
              (_STATE, Component("sduni20", 5)), "uschlnm20"),
    Geography("ElementarySchoolDistrict", "sdelem20", "Elementary school district",
              (_STATE, Component("sdelem20", 5)), "eschlnm20"),
    Geography("SecondarySchoolDistrict", "sdsec20", "Secondary school district",
              (_STATE, Component("sdsec20", 5)), "sschlnm20"),
    Geography("PUMA", "puma22", "Public-use microdata area (2022)",
              (_STATE, Component("puma22", 5)), "PUMA22name"),
    Geography("CBSA", "cbsa23", "Core-based statistical area (2023)",
              (Component("cbsa23", 5),), "CBSAName23"),
    # ZZ = no district defined (water-only areas in CT, IL, NH; zero weight).
    Geography("CD119", "cd119", "119th Congress district", (_STATE, Component("cd119", 2)),
              unassigned_codes=("ZZ",)),
    Geography("CD120", "cd120", "120th Congress district", (_STATE, Component("cd120", 2)),
              unassigned_codes=("ZZ",)),
    Geography("SLDU", "sldu26", "State legislative district \u2013 upper (2026)",
              (_STATE, Component("sldu26", 3, _SLD_CHARS)), unassigned_codes=("ZZZ",)),
    Geography("SLDL", "sldl26", "State legislative district \u2013 lower (2026)",
              (_STATE, Component("sldl26", 3, _SLD_CHARS)), unassigned_codes=("ZZZ",)),
)

GEOGRAPHY_BY_TOKEN = {g.token: g for g in GEOGRAPHIES}


@dataclass(frozen=True)
class Weight:
    token: str   # used in filenames and the API
    code: str    # Geocorr wtvar value, also the weight column name in the CSV
    label: str
    resolution: float = 0.0  # rounding step of the weight values in Geocorr CSVs (0 = exact counts)


WEIGHTS: tuple[Weight, ...] = (
    Weight("Population", "pop20", "Population (2020 census)"),
    Weight("LandArea", "LandSQMI", "Land area (square miles)", resolution=0.0001),
    Weight("HousingUnits", "hus20", "Housing units (2020 census)"),
)

WEIGHT_BY_TOKEN = {w.token: w for w in WEIGHTS}

# Geocorr state selector values: all 50 states + DC + PR.
STATES: tuple[str, ...] = (
    "Al01", "Ak02", "Az04", "Ar05", "Ca06", "Co08", "Ct09", "De10", "Dc11", "Fl12",
    "Ga13", "Hi15", "Id16", "Il17", "In18", "Ia19", "Ks20", "Ky21", "La22", "Me23",
    "Md24", "Ma25", "Mi26", "Mn27", "Ms28", "Mo29", "Mt30", "Ne31", "Nv32", "Nh33",
    "Nj34", "Nm35", "Ny36", "Nc37", "Nd38", "Oh39", "Ok40", "Or41", "Pa42", "Pr72",
    "Ri44", "Sc45", "Sd46", "Tn47", "Tx48", "Ut49", "Vt50", "Va51", "Wa53", "Wv54",
    "Wi55", "Wy56",
)


def pairs() -> list[tuple[Geography, Geography]]:
    """All ordered (source, target) pairs, excluding self-pairs."""
    return list(permutations(GEOGRAPHIES, 2))


def crosswalk_filename(source: Geography, target: Geography, weight: Weight) -> str:
    return f"{source.token}_{target.token}_{weight.token}.csv"
