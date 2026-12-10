"""FastAPI application entrypoint."""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import settings
from .db import init_db
from .security import BasicAuthMiddleware
from .static import SPAStaticFiles


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title=settings.app_name, version="0.1.0", lifespan=lifespan)

_auth_user = settings.basic_auth_user.strip()
_auth_password = settings.basic_auth_password
if bool(_auth_user) != bool(_auth_password):
    raise RuntimeError(
        "Set both BASIC_AUTH_USER and BASIC_AUTH_PASSWORD, or neither."
    )
if _auth_user:
    app.add_middleware(
        BasicAuthMiddleware,
        username=_auth_user,
        password=_auth_password,
        exempt_paths={"/api/health"},
    )

# Added last so CORS headers are also present on 401 responses.
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/health")
def health() -> dict:
    return {"status": "ok", "app": settings.app_name, "version": app.version}


# Routers are attached here as they are implemented.
from .api import wallets, transactions, imports, prices, reports, balances, maintenance  # noqa: E402

for _router in (wallets, transactions, imports, prices, reports, balances, maintenance):
    app.include_router(_router.router)

# Production single-container deployment: FastAPI serves the built React app.
# Mounted last so every /api route wins over the static handler.
_static_dir = Path(settings.static_dir).expanduser() if settings.static_dir else None
if _static_dir and _static_dir.is_dir() and (_static_dir / "index.html").is_file():
    app.mount(
        "/",
        SPAStaticFiles(directory=_static_dir, html=True),
        name="spa",
    )
