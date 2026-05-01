"""Decode Google Authenticator export QR / migration URI to base32 TOTP seeds.

Authenticator exports look like:
    otpauth-migration://offline?data=<base64-protobuf>

This script accepts the URI directly (`--uri ...`) or a QR image (`--qr path.png`,
requires `pyzbar` + Pillow installed). It hand-rolls the protobuf decode so the
only required runtime dep is the stdlib.

Usage:
    python decode_totp.py --uri 'otpauth-migration://offline?data=...'
    python decode_totp.py --qr ~/Downloads/IMG_1234.PNG

Output:
    Account: <name>  Issuer: <issuer>  Secret: <BASE32>

Paste the matching secret into `.env` as `LMS_TOTP_SEED=...` (no spaces).
"""

import argparse
import base64
import sys
import urllib.parse


# Minimal protobuf wire-format decoder (just enough for MigrationPayload) ---


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7


def _iter_fields(buf: bytes):
    """Yield (field_number, wire_type, value) tuples."""
    pos = 0
    while pos < len(buf):
        tag, pos = _read_varint(buf, pos)
        field = tag >> 3
        wire = tag & 0x07
        if wire == 0:
            val, pos = _read_varint(buf, pos)
            yield field, wire, val
        elif wire == 2:
            length, pos = _read_varint(buf, pos)
            yield field, wire, buf[pos:pos + length]
            pos += length
        else:
            raise ValueError(f"unsupported wire type {wire}")


def _decode_otp_param(buf: bytes) -> dict:
    """OtpParameters: secret=1(bytes), name=2(str), issuer=3(str)."""
    out = {"secret": b"", "name": "", "issuer": ""}
    for field, _, val in _iter_fields(buf):
        if field == 1:
            out["secret"] = val
        elif field == 2:
            out["name"] = val.decode("utf-8", errors="replace")
        elif field == 3:
            out["issuer"] = val.decode("utf-8", errors="replace")
    return out


def decode_migration(uri: str) -> list[dict]:
    """Parse otpauth-migration:// URI, return list of {name, issuer, secret_b32}."""
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "otpauth-migration":
        raise ValueError(f"expected otpauth-migration scheme, got {parsed.scheme!r}")
    qs = urllib.parse.parse_qs(parsed.query)
    data = qs.get("data", [None])[0]
    if not data:
        raise ValueError("no `data` query parameter found in URI")
    raw = base64.b64decode(data + "=" * (-len(data) % 4))
    accounts = []
    for field, _, val in _iter_fields(raw):
        if field == 1 and isinstance(val, (bytes, bytearray)):
            params = _decode_otp_param(val)
            accounts.append({
                "name": params["name"],
                "issuer": params["issuer"],
                "secret_b32": base64.b32encode(params["secret"]).decode().rstrip("="),
            })
    return accounts


def decode_qr_image(path: str) -> list[str]:
    """Read URIs from a QR image file. Lazy-imports pyzbar + Pillow."""
    try:
        from PIL import Image
        from pyzbar.pyzbar import decode as zbar_decode
    except ImportError as e:
        raise SystemExit(
            f"QR image input needs pyzbar + Pillow installed: {e}.\n"
            "Either `pip install pyzbar pillow` or pass the URI directly via --uri."
        )
    img = Image.open(path)
    return [d.data.decode("utf-8") for d in zbar_decode(img)]


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--uri", help="otpauth-migration:// URI")
    src.add_argument("--qr", help="path to QR image (needs pyzbar + Pillow)")
    args = p.parse_args()

    uris = [args.uri] if args.uri else decode_qr_image(args.qr)
    if not uris:
        print("✗ no URI found", file=sys.stderr)
        return 1

    print()
    for u in uris:
        accounts = decode_migration(u)
        for acc in accounts:
            issuer = acc["issuer"] or "(no issuer)"
            print(f"  {issuer:<30}  {acc['name']:<40}  {acc['secret_b32']}")
    print()
    print("Copy the secret for the LMS account into .env as LMS_TOTP_SEED=<value>.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
