import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from backend import docs, errors
from backend.api import endpoints
from backend.database import Store

FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Tests may install their own store before startup.
    if not getattr(app.state, "store", None):
        app.state.store = Store()
    yield
    app.state.store.close()


app = FastAPI(
    title="US Geography Crosswalk API",
    version="1.0.0",
    summary="Weighted crosswalks between US census, postal, school, metro and congressional geographies.",
    description=docs.DESCRIPTION,
    openapi_tags=docs.TAGS,
    # Relative: the reference page resolves it against wherever the API is hosted.
    servers=[{"url": "/", "description": "This server"}],
    license_info={"name": "MIT", "identifier": "MIT"},
    lifespan=lifespan,
)
errors.install(app)

app.add_middleware(GZipMiddleware, minimum_size=1000)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o for o in os.environ.get("CROSSWALK_CORS_ORIGINS", "").split(",") if o],
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)


@app.middleware("http")
async def cache_headers(request: Request, call_next):
    """Data is immutable per build: GETs are cacheable and revalidated by build ETag."""
    if request.method != "GET" or not request.url.path.startswith("/api/"):
        return await call_next(request)
    etag = f'"{request.app.state.store.build_id}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers={"ETag": etag})
    response = await call_next(request)
    if response.status_code == 200:
        response.headers["ETag"] = etag
        response.headers["Cache-Control"] = "public, max-age=3600"
    return response


app.include_router(endpoints.router, prefix="/api/v1")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/reference", include_in_schema=False)
async def reference():
    """Main API reference (Scalar). Swagger UI is at /docs and ReDoc at /redoc."""
    return docs.reference_page()


@app.get("/favicon.svg", include_in_schema=False)
async def favicon():
    return Response(docs.FAVICON_SVG, media_type="image/svg+xml",
                    headers={"Cache-Control": "public, max-age=86400"})


@app.get("/errors", include_in_schema=False)
async def error_codes():
    return errors.errors_page()


@app.get("/", include_in_schema=False)
async def root():
    return FileResponse(FRONTEND_DIR / "index.html")
