#!/usr/bin/env python3
"""Fetch a Testbook LMS bearer token from the hosted token endpoint (Vercel).

The endpoint URL is not treated as secret and is kept as a default in this
helper. The API key is secret and must come from the `TOKEN_ENDPOINT_API_KEY`
environment variable or the local `.token_endpoint.env` file (legacy
`.railway_token_endpoint.env` is still read as a fallback). A non-empty
`TOKEN_ENDPOINT_API_KEY` environment variable takes precedence over the file,
so a rotated key can be delivered without editing the file. The endpoint URL
is NOT env-overridable when pinned in the file — the API key is sent to it, so
the file stays authoritative to avoid redirecting the key to another host. The
URL must be https://.

This helper intentionally never logs the API key. By default it prints the
bearer token so it can be used in shell command substitution. Use `--cache` to
write it to the standard auth.py token cache instead.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

try:
    import auth
except ImportError:  # pragma: no cover
    auth = None

DEFAULT_TOKEN_ENDPOINT_URL = "https://testbook-emi-update-utility-areesh-2609s-projects.vercel.app/token"
CONFIG_PATH = Path(__file__).with_name(".token_endpoint.env")
LEGACY_CONFIG_PATH = Path(__file__).with_name(".railway_token_endpoint.env")
DEFAULT_TTL = timedelta(hours=11)


def load_private_config(path: Path = CONFIG_PATH) -> dict[str, str]:
    """Load endpoint config without requiring a private file for the URL."""
    values: dict[str, str] = {}

    if path == CONFIG_PATH and not path.exists() and LEGACY_CONFIG_PATH.exists():
        path = LEGACY_CONFIG_PATH

    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()

    # A non-empty TOKEN_ENDPOINT_API_KEY in the environment overrides a stale
    # key on disk: this is how a rotated key is delivered (e.g. via a secrets
    # manager) without editing the config file. Strip first so a whitespace-only
    # value can't shadow a real file key. The URL is deliberately NOT
    # env-overridable when pinned in the file — the API key is sent to it as an
    # X-API-Key header, so letting the ambient environment redirect the request
    # would turn a poisoned env var into a key-exfiltration vector. The file
    # (mode 0600) stays authoritative for the endpoint; env only fills the URL
    # when the file omits it (falling back to the built-in default).
    env_api_key = os.environ.get("TOKEN_ENDPOINT_API_KEY", "").strip()
    if env_api_key:
        values["TOKEN_ENDPOINT_API_KEY"] = env_api_key

    values.setdefault("TOKEN_ENDPOINT_URL", os.environ.get("TOKEN_ENDPOINT_URL", DEFAULT_TOKEN_ENDPOINT_URL))
    values.setdefault("TOKEN_ENDPOINT_API_KEY", "")

    url = values.get("TOKEN_ENDPOINT_URL", "").strip()
    values["TOKEN_ENDPOINT_URL"] = url
    if not url.startswith("https://"):
        raise RuntimeError(
            f"refusing to send the API key over a non-HTTPS endpoint: {url!r}. "
            "TOKEN_ENDPOINT_URL must start with https://."
        )

    if not values.get("TOKEN_ENDPOINT_API_KEY"):
        raise RuntimeError(
            "missing token endpoint config: TOKEN_ENDPOINT_API_KEY. "
            f"Create {path} with TOKEN_ENDPOINT_API_KEY=... or export the variable. "
            "TOKEN_ENDPOINT_URL is optional because the default endpoint is built in."
        )

    return values


def extract_token(text: str) -> str:
    text = text.strip()
    try:
        body = json.loads(text)
        for key in ("token", "bearer", "access_token", "accessToken"):
            value = body.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
        data = body.get("data")
        if isinstance(data, dict):
            for key in ("token", "bearer", "access_token", "accessToken"):
                value = data.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    except json.JSONDecodeError:
        pass

    if text.lower().startswith("bearer "):
        return text[7:].strip()
    return text


def jwt_expiry(token: str) -> datetime | None:
    try:
        _, payload_b64, _ = token.split(".", 2)
        payload_b64 += "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64.encode()))
        exp = claims.get("exp")
        if isinstance(exp, (int, float)):
            return datetime.fromtimestamp(exp, tz=timezone.utc)
        if isinstance(exp, str):
            return datetime.fromisoformat(exp.replace("Z", "+00:00"))
    except Exception:
        return None
    return None


def fetch_token() -> str:
    cfg = load_private_config()
    response = requests.get(
        cfg["TOKEN_ENDPOINT_URL"],
        headers={"X-API-Key": cfg["TOKEN_ENDPOINT_API_KEY"]},
        timeout=30,
        # requests does not strip custom headers across a cross-host redirect,
        # so a 30x could forward the X-API-Key to another host. The token
        # endpoint never redirects; treat any 3xx as an error instead.
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise RuntimeError(f"token endpoint HTTP {response.status_code}: {response.text[:200]}")

    token = extract_token(response.text)
    if not token:
        raise RuntimeError("token endpoint returned an empty token")
    return token


def main() -> int:
    parser = argparse.ArgumentParser(description="Fetch bearer token from the hosted token endpoint.")
    parser.add_argument("--cache", action="store_true", help="write token to auth.py cache instead of printing it")
    args = parser.parse_args()

    token = fetch_token()
    if args.cache:
        if auth is None:
            raise RuntimeError("auth.py could not be imported, cannot write cache")
        expires_at = jwt_expiry(token) or (datetime.now(timezone.utc) + DEFAULT_TTL)
        auth.write_cache(token, expires_at=expires_at)
        print(f"token cached at {auth.CACHE_PATH}")
    else:
        print(token)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
