"""HTTP endpoint that returns a working LMS bearer token.

GET /token?force=false    -> {token, fetched_at, expires_at, cached}
GET /healthz              -> {ok: true}

Auth: callers must send `X-API-Key: <TOKEN_API_KEY>`. Server reads the expected
value from the `TOKEN_API_KEY` env var (loaded from `.env` via python-dotenv).

Run:
    uvicorn token_api:app --host 127.0.0.1 --port 8765
"""

import os
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.responses import JSONResponse

import auth

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass

app = FastAPI(title="Testbook EMI Token API", docs_url="/docs", redoc_url=None)


def _parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except (TypeError, ValueError):
        return None


def require_api_key(x_api_key: str | None = Header(default=None)):
    expected = os.environ.get("TOKEN_API_KEY")
    if not expected:
        raise HTTPException(
            status_code=500,
            detail="TOKEN_API_KEY not configured on server",
        )
    if x_api_key != expected:
        raise HTTPException(
            status_code=401,
            detail="invalid or missing X-API-Key",
        )


@app.get("/")
def root():
    return {
        "service": "Testbook EMI Token API",
        "endpoints": {
            "health": "/healthz",
            "token": "/token",
            "docs": "/docs",
        },
    }


@app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/token", dependencies=[Depends(require_api_key)])
def get_token_endpoint(force: bool = Query(False)):
    try:
        cached = False
        if not force:
            entry = auth.read_cache()
            expires = _parse_iso(entry.get("expires_at")) if entry else None
            if entry and expires and expires > datetime.now(timezone.utc):
                cached = True

        token = auth.get_token(force=force)
        entry = auth.read_cache() or {}
        return {
            "token": token,
            "fetched_at": entry.get("fetched_at"),
            "expires_at": entry.get("expires_at"),
            "cached": cached,
        }
    except auth.LoginNotConfigured as e:
        return JSONResponse(
            status_code=500,
            content={"error": str(e), "kind": "not_configured"},
        )
    except auth.LoginFailed as e:
        return JSONResponse(
            status_code=502,
            content={"error": str(e), "kind": "login_failed"},
        )
