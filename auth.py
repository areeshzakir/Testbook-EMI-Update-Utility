"""LMS authentication: TOTP-based login + token cache.

Cache lives at `~/.cache/testbook-emi/token.json` with shape:
    {"token": "...", "fetched_at": "<iso>", "expires_at": "<iso?>"}

`get_token(force=False)` returns a usable bearer:
  - if cached + not expired -> cache hit
  - else -> calls `login()` (which fills the cache) and returns the new token

`login()` POSTs email + password + fresh TOTP to the Testbook admin login
endpoint (multipart form-data) and parses the bearer from `data.token` in
the JSON response. Credentials are read from `.env` via python-dotenv.
"""

import base64
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

CACHE_PATH = Path(os.environ.get(
    "EMI_TOKEN_CACHE",
    Path.home() / ".cache" / "testbook-emi" / "token.json",
))

DEFAULT_TTL = timedelta(hours=11)

LOGIN_URL = "https://lms-api.testbook.com/api/v2/admin/login?language=All"
LOGIN_HEADERS = {
    "x-tb-client": "lms,1.0",
    "origin": "https://lms.testbook.com",
    "referer": "https://lms.testbook.com/",
    "accept": "application/json, text/plain, */*",
    "user-agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
    ),
}


class LoginError(RuntimeError):
    """Base class for login failures. Catch this to handle every login path uniformly."""


class LoginNotConfigured(LoginError):
    """Missing required config (.env keys, runtime deps). Recoverable by user fixing config."""


class LoginFailed(LoginError):
    """Live login attempt failed: bad creds, server error, network timeout, contract change."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _parse_iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        return datetime.fromisoformat(s)
    except ValueError:
        return None


def read_cache() -> dict | None:
    if not CACHE_PATH.exists():
        return None
    try:
        return json.loads(CACHE_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def write_cache(token: str, expires_at: datetime | None = None) -> dict:
    if expires_at is None:
        expires_at = _now() + DEFAULT_TTL
    entry = {
        "token": token,
        "fetched_at": _now().isoformat(timespec="seconds"),
        "expires_at": expires_at.isoformat(timespec="seconds"),
    }
    # On serverless hosts the filesystem may be read-only (only /tmp writable);
    # a failed cache write must not lose an already-minted token.
    try:
        CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        CACHE_PATH.write_text(json.dumps(entry, indent=2), encoding="utf-8")
        os.chmod(CACHE_PATH, 0o600)
    except OSError:
        pass
    return entry


def clear_cache() -> None:
    if CACHE_PATH.exists():
        CACHE_PATH.unlink()


def cached_token() -> str | None:
    """Return cached token if present + not expired."""
    entry = read_cache()
    if not entry:
        return None
    expires = _parse_iso(entry.get("expires_at"))
    if expires and expires <= _now():
        return None
    return entry.get("token")


def _jwt_expiry(token: str) -> datetime | None:
    """Best-effort: pull `exp` claim from a JWT. Returns None if not parseable."""
    try:
        _, payload_b64, _ = token.split(".", 2)
        pad = "=" * (-len(payload_b64) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload_b64 + pad))
        exp = claims.get("exp")
        if isinstance(exp, (int, float)):
            return datetime.fromtimestamp(exp, tz=timezone.utc)
        if isinstance(exp, str):
            return datetime.fromisoformat(exp.replace("Z", "+00:00"))
    except (ValueError, KeyError, json.JSONDecodeError, TypeError):
        pass
    return None


def _lenient_b32decode(s: str) -> bytes:
    """Decode base32 leniently, matching Google Authenticator's behaviour.

    Standard base32 requires the input length (before padding) to fall on
    valid group boundaries (2, 4, 5, 7, or 8 chars per 8-char block).
    Google Authenticator and many TOTP apps are more relaxed: they decode
    each character to 5 bits, concatenate, and truncate to whole bytes.
    """
    _B32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    bits = ""
    for c in s.upper():
        idx = _B32.find(c)
        if idx < 0:
            continue  # skip non-base32 chars (spaces, dashes, padding)
        bits += format(idx, "05b")
    n = len(bits) // 8
    return bytes(int(bits[i * 8:(i + 1) * 8], 2) for i in range(n))


def _normalize_totp_seed(seed: str) -> str:
    """Accept a TOTP seed in base32 (possibly with invalid padding) and return
    a well-formed base32 string that pyotp can consume.

    If the seed is already valid base32, return it (with padding). Otherwise
    use a lenient bit-level decode (matching Google Authenticator) and
    re-encode to proper base32.
    """
    padded = seed + "=" * (-len(seed) % 8)
    try:
        base64.b32decode(padded, casefold=True)
        return padded
    except Exception:
        raw = _lenient_b32decode(seed)
        return base64.b32encode(raw).decode()


def _read_env() -> dict[str, str]:
    """Load .env from repo root via python-dotenv (lazy import). Validate required keys."""
    try:
        from dotenv import load_dotenv
        load_dotenv(Path(__file__).parent / ".env")
    except ImportError:
        pass

    required = ("LMS_EMAIL", "LMS_PASSWORD", "LMS_TOTP_SEED")
    missing = [k for k in required if not os.environ.get(k)]
    if missing:
        raise LoginNotConfigured(
            f"missing required .env keys: {', '.join(missing)}. "
            f"Fill them in {Path(__file__).parent / '.env'}."
        )
    return {k: os.environ[k] for k in required}


def login() -> str:
    """POST email + password + fresh TOTP to the LMS admin login endpoint.

    Caches the returned bearer + best-effort expiry, returns the token.
    """
    try:
        import pyotp
        import requests
    except ImportError as e:
        raise LoginNotConfigured(
            f"missing runtime dep ({e}). Run "
            "`pip install -r requirements.txt` in your venv."
        )

    creds = _read_env()

    try:
        seed = creds["LMS_TOTP_SEED"].strip()
        seed = _normalize_totp_seed(seed)
        otp_code = pyotp.TOTP(seed).now()
    except Exception as e:
        raise LoginFailed(f"could not generate TOTP from LMS_TOTP_SEED: {e}") from e

    url = os.environ.get("LMS_LOGIN_URL") or LOGIN_URL

    try:
        resp = requests.post(
            url,
            files={
                "email": (None, creds["LMS_EMAIL"]),
                "password": (None, creds["LMS_PASSWORD"]),
                "otp": (None, otp_code),
            },
            headers=LOGIN_HEADERS,
            timeout=30,
        )
    except requests.RequestException as e:
        raise LoginFailed(f"login network error: {e}") from e

    if resp.status_code != 200:
        raise LoginFailed(
            f"login HTTP {resp.status_code}: {resp.text[:300]}"
        )

    try:
        body = resp.json()
    except ValueError as e:
        raise LoginFailed(f"login response not JSON: {resp.text[:300]}") from e

    if not body.get("success"):
        raise LoginFailed(f"login response success=false: {body}")

    token = (body.get("data") or {}).get("token")
    if not token:
        raise LoginFailed(f"login response missing data.token: {body}")

    write_cache(token, expires_at=_jwt_expiry(token))
    return token


def get_token(force: bool = False) -> str:
    """Return a usable bearer. Uses cache unless force=True."""
    if not force:
        tok = cached_token()
        if tok:
            return tok
    return login()
