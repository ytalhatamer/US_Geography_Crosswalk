"""The toolkit talks to the real backend app in-process (httpx.ASGITransport) over the same
fixture store as the API tests: County 01001 (Autauga AL) and ZCTA 01001 (Agawam, MA) share a
code, ZCTA 36003 straddles AL/GA."""
import httpx
import pytest

from backend.database import Store
from backend.main import app
from backend.tests.conftest import write_fixture_csvs
from mcp_server.toolkit import Toolkit
from pipeline.build_store import build


@pytest.fixture(scope="session")
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session")
def mcp_store(tmp_path_factory):
    root = tmp_path_factory.mktemp("mcp_store")
    write_fixture_csvs(root / "csv")
    build(root / "csv", root / "data", allow_partial=True)
    store = Store(root / "data")
    yield store
    store.close()


@pytest.fixture
async def kit(mcp_store, monkeypatch, tmp_path):
    # ASGITransport skips the app lifespan, so install the store directly (restored afterwards).
    monkeypatch.setattr(app.state, "store", mcp_store, raising=False)
    client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
    toolkit = Toolkit(client, files_dir=tmp_path)
    yield toolkit
    await toolkit.aclose()
