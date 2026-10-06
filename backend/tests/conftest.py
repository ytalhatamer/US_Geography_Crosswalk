"""Builds a tiny crosswalk store with hand-computable numbers via the real pipeline."""
import pytest
from fastapi.testclient import TestClient

from backend.database import Store
from pipeline.build_store import build

# Tract 01001020100: pop 1000 -> 600 in ZCTA 36067, 400 in 36003
# Tract 01001020200: pop 500  -> all in 36067
# Tract 01003010100: pop 0    -> not in a ZCTA, afact blank (zero-weight source)
TRACT_ZCTA = """\
"county","tract","zcta","CountyName","ZIPName","pop20","afact"
"County code","Tract","ZIP","County name","ZIP name","Total population","factor"
"01001","0201.00","36067","Autauga AL","Prattville, AL",600,0.6 
"01001","0201.00","36003","Autauga AL","Autaugaville, AL",400,0.4 
"01001","0202.00","36067","Autauga AL","Prattville, AL",500,1 
"01003","0101.00"," ","Baldwin AL","[not in a ZCTA]",0, 
"""
COUNTY_TRACT = """\
"county","tract","CountyName","pop20","afact"
"County code","Tract","County name","Total population","factor"
"01001","0201.00","Autauga AL",1000,0.6667 
"01001","0202.00","Autauga AL",500,0.3333 
"01003","0101.00","Baldwin AL",0, 
"""

# ZCTA 36003 straddles AL/GA: 400 people in Autauga AL (0.8), 100 in Appling GA (0.2).
# The blank ZCTA is Geocorr's "[not in a ZCTA]" bucket, here with people in it.
# ZCTA 01001 (Agawam, MA) has the same code as County 01001 (Autauga, AL), as in the real data.
ZCTA_COUNTY = """\
"zcta","county","CountyName","ZIPName","pop20","afact"
"ZIP","County code","County name","ZIP name","Total population","factor"
"36067","01001","Autauga AL","Prattville, AL",1100,1 
"36003","01001","Autauga AL","Autaugaville, AL",400,0.8 
"36003","13001","Appling GA","Autaugaville, AL",100,0.2 
"01001","25013","Hampden MA","Agawam, MA",17000,1 
" ","01003","Baldwin AL","[not in a ZCTA]",20,1 
"""


def write_fixture_csvs(src):
    src.mkdir(parents=True, exist_ok=True)
    (src / "CensusTract_ZCTA_Population.csv").write_text(TRACT_ZCTA, encoding="utf-8")
    (src / "County_CensusTract_Population.csv").write_text(COUNTY_TRACT, encoding="utf-8")
    (src / "ZCTA_County_Population.csv").write_text(ZCTA_COUNTY, encoding="utf-8")


@pytest.fixture(scope="session")
def store_dir(tmp_path_factory):
    root = tmp_path_factory.mktemp("store")
    write_fixture_csvs(root / "csv")
    build(root / "csv", root / "data", allow_partial=True)
    return root / "data"


@pytest.fixture(scope="session")
def client(store_dir):
    from backend.main import app
    app.state.store = Store(store_dir)
    with TestClient(app) as c:
        yield c
