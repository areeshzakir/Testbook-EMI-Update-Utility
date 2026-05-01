---
name: testbook-emi-update
description: Update EMI installment plans for Testbook learners by phone-number lookup. Pulls live transaction data from the queries CSV endpoint, finds the learner's EMI ID by phone, runs sale-amount and EMI-plan math checks against configurable tolerances, and fires an authenticated POST to the admin update-installments endpoint. Trigger this skill whenever the user asks to "update EMI", "change EMI plan", "modify installments", or provides a phone number plus an EMI plan (sale amount, down payment, EMI amount, tenure) for a Testbook learner.
---

# Testbook EMI Installment Update

## Overview

This skill automates the recurring workflow of updating a learner's EMI installment plan in Testbook's admin system. The user supplies a phone number plus an EMI plan; the skill looks up the matching record, validates the math, and fires the update.

## Required Inputs (per record)

The user typically pastes a block like this:

```
Learner Name: <name>
Contact / Mobile: <10-digit phone>
Email: <optional>
Sale Amount / Course Fee / Offered Fees: <₹>
Down Payment: <₹>
EMI Amount (per month): <₹>
EMI Tenure (months / installments): <n>
```

Minimum required fields: **phone number, sale amount, down payment, EMI amount, tenure**. Name and email are nice-to-have for verification.

## Endpoints

### Query (read) — pull all transactions

```
GET https://data.testbook.com/api/queries/18351/results.csv?api_key=Wg8bUe8ijZ1g3OijQGtPVDFRXYaGcYFChODQ65kg
```

Refresh this CSV at the start of every session (records are added in real time). The file contains columns including `StudentContact` (stored as `91XXXXXXXXXX`, with India country code prefix), `StudentName`, `StudentEmail`, `TotalAmount`, `paidAmount`, `emiId`, `paymentType`, `mandateStatus`, `firstEmi_dueOn`, etc.

A JSON variant is available at the same path with `.json` if needed.

### Update (write) — change installment plan

```
POST https://api.testbook.com/api/v2/admin/emi/{emiId}/update-installments?installmentAmount={int}&numberOfInstallments={int}
Headers:
  Authorization: Bearer <token>
```

- Method must be **POST**. PATCH/PUT/GET return 405. No body required — params are in the query string.
- Auth header is **mandatory**; without it the endpoint returns 401.
- The Bearer token is short-lived (typically ~12 hours). If the user hasn't shared one this session, or the previous call returned 401, ask the user for a fresh token before proceeding. Tokens can be grabbed from DevTools → Network on the admin panel.

## Workflow

For every record the user provides, follow these steps in order:

### 1. Look up the record by phone

Search the CSV for the 10-digit phone number using a substring match (the stored value is prefixed `91`). **Do not** rely on a strict column-index match — many course names contain commas which break naive CSV column counting. Use a plain string search (e.g. `grep` on the raw line, then parse the matched line with a proper CSV parser).

If no match: report and stop. If multiple matches: present all rows with EMI ID, course, status, total amount, and ask the user to choose.

### 2. Sanity-check the match

Verify the stated learner name roughly matches `StudentName`. Print key fields back to the user: EMI ID, name, contact, course, payment type, status, mandate status, total amount, paid amount, created date, first EMI due date.

### 3. Run math checks

Always perform all three of these checks and report results explicitly:

| Check | Calculation | Tolerance |
|---|---|---|
| Sale Amount | `stated_sale_amount` vs query `TotalAmount` | **±₹10** |
| Down-payment | `stated_down_payment` vs query `paidAmount` | exact match expected; flag any drift |
| EMI plan total | `stated_emi × stated_tenure` vs `(stated_sale − stated_down_payment)` | **±₹100** |

Tolerances are configurable; current values are the defaults agreed with the user. If the user sets new tolerances, update them and stick to the new values for the rest of the session.

#### Behaviour by tolerance band

- **Within tolerance (any check):** flag the deviation in the summary but proceed.
- **Sale amount outside ±₹10:** halt, ask the user which figure to trust (stated vs query) before firing.
- **EMI plan total outside ±₹100:** halt and propose a corrected plan. Compute `(sale − down) ÷ tenure`, round to the nearest rupee, and verify the resulting plan lands within ±₹100. Present a small options table and ask the user to pick one. Common pattern:
  - Option A: keep tenure, adjust EMI to `round((sale − down) ÷ tenure)`
  - Option B: keep EMI, adjust tenure to `round((sale − down) ÷ emi)`
  - Option C: user-provided override

### 4. Fire the update

Once all checks pass (or the user has explicitly approved a corrected plan), execute:

```bash
curl -s -w "\nHTTP_STATUS:%{http_code}\n" \
  -X POST "https://api.testbook.com/api/v2/admin/emi/{emiId}/update-installments?installmentAmount={emi}&numberOfInstallments={tenure}" \
  -H "Authorization: Bearer {token}"
```

Expected success response:
```json
{"success":true,"message":"updated successfully","curTime":"<iso8601>"}
HTTP 200
```

### 5. Report back in the standard summary format

After every successful update, post a single summary table:

| Field | Value |
|---|---|
| BD Name | (from `employeeName` / `employeeTeam` if available) |
| Learner Name | … |
| Learner Contact | … |
| Email | … |
| EMI ID | `…` |
| Sale Amount | ₹… (flag if it differed from query) |
| Down-payment | ₹… |
| Remaining | ₹… |
| Tenure | … months |
| EMI / month | ₹… (flag if adjusted from user's stated value) |
| First EMI Date | (from `firstEmi_dueOn` if present) |

Use ⚠️ and ✏️ markers next to fields that were flagged or auto-corrected. Always make it clear what was changed vs what the user originally specified.

## Field reference (CSV columns of interest)

| Column | Use |
|---|---|
| `StudentContact` | phone lookup key (stored as `91XXXXXXXXXX`) |
| `StudentName` | display + sanity check |
| `StudentEmail` | display |
| `TotalAmount` | sale-amount math check |
| `paidAmount` | down-payment math check |
| `emiId` | path parameter for the update endpoint |
| `status` | overall txn status |
| `paymentType` | should be `TB Nach (Mandate)` for these flows |
| `mandateStatus` | `Failed/Pending` is common pre-update |
| `Total_emis` | current installment count (will be overwritten) |
| `firstEmi_amountToPay` | current per-EMI amount (will be overwritten) |
| `firstEmi_dueOn` | first deduction date (not changed by this endpoint) |
| `lastEmiDate` | last deduction date (not changed by this endpoint) |
| `courseName` / `product` | display |
| `employeeName`, `employeeTeam` | BD attribution |

## Important caveats

- **CSV parsing**: course names contain commas. Use `csv` module in Python or a CSV-aware parser, not raw `awk -F','`. Plain string search (`grep` on the phone number) is the safest first pass.
- **Phone format**: stored as `91XXXXXXXXXX`. Match by the 10-digit suffix; do not require the prefix.
- **EMI deduction date**: this endpoint cannot change `firstEmi_dueOn`. If the user requests a date change, flag that a separate endpoint/process is needed.
- **Token expiry**: if a 401 comes back mid-session, stop and request a fresh token rather than retrying.
- **Idempotency**: the endpoint overwrites the plan. Re-firing with the same params is safe but unnecessary.
- **Method**: must be POST. Other methods return 405.

## Helper CLI

The skill folder ships a small `cli.py` that bundles lookup + math checks + update + auto-login + batch + audit + undo. Subcommands:

```bash
python cli.py login                          # force fresh login + cache token
python cli.py update --phone N --sale S --down D --emi E --tenure T  [--dry-run]
python cli.py batch  [--dry-run]              # reads multi-block stdin
python cli.py undo   --emi-id <id>            # revert most recent update
python cli.py decode-totp --uri 'otpauth-migration://...'   # one-time setup
```

`update_emi.py` is now a reusable library (no `__main__`). Math-check tolerances and behaviour are unchanged from the prior workflow.

### Auto-login

Credentials live in `.env` (gitignored): `LMS_EMAIL`, `LMS_PASSWORD`, `LMS_TOTP_SEED`, `LMS_LOGIN_URL`. The TOTP seed is recovered once via Google Authenticator's "Transfer accounts → Export" flow and decoded with `cli.py decode-totp`.

The bearer is cached at `~/.cache/testbook-emi/token.json`. When `update` or `batch` hits a 401, it auto-refreshes by re-running login and retries once. No manual paste from DevTools needed (once `auth.py` is wired with the LMS endpoint).

While `auth.py` is awaiting endpoint capture, pass `--token` or set `LMS_BEARER` in `.env`.

### Audit + undo

Every fired update is appended to `audit.jsonl` (gitignored). `cli.py undo --emi-id <id>` reads the most recent entry for that emi_id and re-fires the previous plan, recording the undo as a new audit line tagged `kind=undo`.

### Batch

`cli.py batch` reads from stdin. Format: one or more learner blocks separated by blank lines, using the labels listed under "Required Inputs" above. Each record runs the same lookup → math → fire pipeline; failures don't abort the batch — they show in the summary table at the end.
