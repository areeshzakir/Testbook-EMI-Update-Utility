# Testbook EMI Update Utility

Internal CLI for updating Testbook learner EMI installment plans by phone-number lookup.

## What it does

1. Pulls the live transactions CSV from the Testbook queries endpoint.
2. Finds the learner record by phone (10-digit suffix match).
3. Validates sale-amount and EMI-plan math against configurable tolerances (±₹10 sale, ±₹100 plan total).
4. Fires `POST /api/v2/admin/emi/{emiId}/update-installments` with a Bearer token.
5. Logs every fired update to `audit.jsonl` so you can revert.
6. (Once `auth.py` is wired) auto-handles login via email + password + TOTP, caches the token, and refreshes on 401.

## One-time setup

```bash
git clone ...                     # if not already
cd testbook-emi-update-utility
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

cp .env.example .env              # then fill in LMS_EMAIL, LMS_PASSWORD
```

### Recover the TOTP seed

The auto-login needs the base32 secret your Google Authenticator app uses for the LMS account.

1. On your phone: Google Authenticator → top-right menu → **Transfer accounts** → **Export accounts** → select the LMS entry → it shows a QR code.
2. Take a photo of the QR (or screenshot if exporting from a tablet).
3. Either:
   - Decode it on your machine: `python decode_totp.py --qr ~/Downloads/qr.png` (needs `pip install pyzbar pillow`).
   - Or use any QR reader to copy the `otpauth-migration://offline?data=...` URI, then: `python decode_totp.py --uri 'otpauth-migration://...'`
4. Copy the printed base32 secret for the LMS account into `.env` as `LMS_TOTP_SEED=...`.

### Capture the login endpoint (one-time)

Until this is done, `auth.py` cannot perform auto-login and you'll need to pass `--token` manually.

1. Open the LMS portal login page with DevTools → Network → Preserve log.
2. Log in normally (email + password + Authenticator code).
3. In Network, find the POST request that returns a JSON containing the bearer token. Note:
   - Full URL
   - Request headers (especially `Content-Type`)
   - Request body shape (form-urlencoded? JSON? what field names for email/password/totp?)
   - Response shape (where in the JSON does the bearer live?)
4. Drop those details into the plan / pass them along — `auth.login()` body gets filled with the right HTTP call.
5. Set `LMS_LOGIN_URL=...` in `.env`.

## Daily use

```bash
# First time (or after token expiry)
python cli.py login                       # caches the bearer

# Single-record update
python cli.py update \
  --phone 6305774800 \
  --sale 150000 --down 16500 \
  --emi 10270 --tenure 13 \
  [--dry-run]

# Batch — pipe in pasted blocks (blank line between records)
python cli.py batch < records.txt
# or interactively:
python cli.py batch       # paste, then Ctrl-D

# Revert the most recent update for an EMI ID
python cli.py undo --emi-id 60a1b2...
```

## Manual token fallback (works today)

While the auto-login isn't wired up:

```bash
python cli.py update --phone ... --sale ... --down ... --emi ... --tenure ... \
  --token "Bearer eyJhbG..."
```

Or set `LMS_BEARER=...` in `.env`.

## Files

| File | Role |
|---|---|
| `cli.py` | Subcommand dispatcher. `update`/`batch`/`undo`/`login`/`decode-totp`. |
| `update_emi.py` | Reusable lib: CSV fetch, phone lookup, math checks, `fire_update`, `TokenExpired`. |
| `auth.py` | Token cache + `login()` (login body pending endpoint capture). |
| `batch.py` | Multi-block stdin parser. |
| `audit.py` | JSONL append + `last_for_emi_id` + `undo` helper. |
| `decode_totp.py` | Authenticator export → base32 seed. |
| `SKILL.md` | Claude Code skill spec — same workflow, invoked via the Claude CLI. |

## Audit log

`audit.jsonl` (gitignored, per-machine) — one JSON object per fired update. Schema:

```json
{
  "ts": "2026-05-01T12:34:56+00:00",
  "kind": "update",
  "emi_id": "...",
  "learner_name": "...",
  "before": {"emi": 10000, "tenure": 12},
  "after":  {"emi": 10270, "tenure": 13},
  "http_status": 200,
  "response_body": "{\"success\":true,...}"
}
```

`undo` re-fires `before` and appends a new line with `kind=undo`.
