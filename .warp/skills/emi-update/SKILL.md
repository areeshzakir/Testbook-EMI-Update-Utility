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

## Parsing Unstructured Messages (WhatsApp / Free-Form)

The user will often paste raw WhatsApp messages that do NOT follow the structured format above. You must intelligently extract the 5 required fields. Rules:

### Phone number extraction
- Look for any 10-digit Indian mobile number (starts with 6/7/8/9)
- Strip country code prefixes: +91, 91, 0
- If multiple phone numbers appear, ask which one is the learner's contact

### Indian currency parsing
These are all equivalent — normalize to plain integers:
- "1.5 lakh" / "1.5L" / "1,50,000" / "₹150000" / "Rs. 1,50,000" / "INR 150000" → **150000**
- "16.5k" / "16,500" / "₹16500" → **16500**
- "10.27k" / "10,270" / "₹10270" → **10270**
- NEVER confuse "1.5 lakh" (150000) with "15000" — this is a 10x error with financial consequences

### Field inference from context
Map informal terms to the 5 required fields:
- **Sale amount**: "total fee", "course fee", "offered fees", "package", "deal amount", "total amount", "offered price"
- **Down payment**: "advance", "token amount", "first payment", "down", "upfront", "initial payment", "paid amount"
- **EMI amount**: "monthly", "per month", "kist", "installment amount", "EMI"
- **Tenure**: "months", "installments", "mahina", "kist count", "number of EMIs", "duration"

### Hindi / Hinglish handling
- "mahina" / "mahine" = months
- "kist" / "kisht" / "kiston" = installments
- "fees" / "fee" = sale amount
- "jama" = down payment / deposit

### Ambiguity rules
- If a field is genuinely unclear or could mean two different things, ASK — do not guess
- If a number appears without context (e.g., just "10270"), ask what it represents
- If the message mentions EMI date changes, flag that this endpoint cannot change `firstEmi_dueOn`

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
- Auth can be supplied by the tested hosted token endpoint helper (Vercel), then by `auth.py` (TOTP-based auto-login). Manual `--token` from the user is only a last-resort fallback.

### Preferred token source — hosted token endpoint (Vercel)

For this user's future EMI updates, **do not ask the user for a bearer token first**. A private token endpoint hosted on Vercel should be used whenever a live write needs authentication or when a cached bearer has expired.

The endpoint details are stored in the local private, gitignored file `.token_endpoint.env` (legacy filename `.railway_token_endpoint.env` is still read as a fallback) with:

```bash
TOKEN_ENDPOINT_URL=https://testbook-emi-update-utility-areesh-2609s-projects.vercel.app/token
TOKEN_ENDPOINT_API_KEY=<private API key already configured locally>
```

Use the local helper to fetch and cache a fresh bearer without printing it:

```bash
cd Testbook-EMI-Update-Utility
python3 fetch_token.py --cache
```

(`fetch_railway_token.py` is a deprecated compat shim that forwards to `fetch_token.py`.)

Then run the confirmed live update normally. The CLI will read the cached token from `~/.cache/testbook-emi/token.json` through `auth.cached_token()`. If the API returns HTTP 401 because the bearer expired, fetch a fresh token again with `python3 fetch_token.py --cache` and retry once. **Never echo the endpoint API key or bearer token in user-facing output.**

## Safety-First Execution Protocol

**This is a financial system. Every update has real monetary consequences for students. Follow this protocol without exception.**

### Step 1: Parse & echo back
Extract the 5 required fields from the user's message. Print them back clearly:

```
📋 Here's what I extracted:
  Phone:        9876543210
  Sale Amount:  ₹1,50,000
  Down Payment: ₹16,500
  EMI/month:    ₹10,270
  Tenure:       13 months

Does this look correct? I will run a dry run by default if these values are complete and unambiguous; correct any value before I do.
```

If the extracted values are complete and unambiguous, do **not** ask the user to separately request a dry run. Proceed directly to the dry-run step by default. If any required field is missing or ambiguous, ask for clarification before running the dry run.

### Step 2: Default dry-run
After extracting a complete, unambiguous record from the user's message, run the CLI with `--dry-run` automatically:

```bash
cd Testbook-EMI-Update-Utility && python cli.py update \
  --phone 9876543210 \
  --sale 150000 --down 16500 \
  --emi 10270 --tenure 13 \
  --dry-run
```

Report the full dry-run output to the user including:
- Matched learner details (name, course, EMI ID, status)
- Math check results (all flags and issues)

### Step 3: Handle math check outcomes

**If all checks pass (exit code 0):**
Report the dry-run result and ask for final confirmation to fire the real update. Do not fire the live update merely because the dry run passed.

**If tolerance violated (exit code 3):**
Present the issue clearly with options:
```
⚠️ EMI plan total ₹1,33,510 (13 × ₹10,270) deviates from remaining ₹1,33,500 by ₹10.

This is within ±₹100 tolerance — flagged but not blocking.

OR (if outside tolerance):

❌ EMI plan total ₹1,40,000 deviates from remaining ₹1,33,500 by ₹6,500.
   Exceeds ±₹100 tolerance.

Suggested corrections:
  Option A: Keep 13 months, adjust EMI to ₹10,269/month (total: ₹1,33,497)
  Option B: Keep ₹10,270/month, adjust tenure to 13 months (total: ₹1,33,510)
  Option C: Provide your own override

Which option? (Reply A, B, C, or "force" to proceed as-is)
```

**If no match (exit code 1):**
```
❌ No learner found for phone 9876543210. Please verify the number.
```

**If multiple matches (exit code 2):**
List all matches and ask the user to pick by EMI ID.

**If auth failure (exit code 4):**
First refresh the cached bearer with the token helper and retry once:

```bash
cd Testbook-EMI-Update-Utility
python3 fetch_token.py --cache
```

If the retry still fails, report:

```text
🔑 Authentication failed. The token endpoint and CLI retry could not produce an accepted bearer.
Possible causes: token-service outage, endpoint API key rotation, LMS auth contract change, account lock, or endpoint returning an expired token.
Please check the token service or provide a manual token as a temporary fallback.
```

### Step 4: Fire the update
Only after explicit user confirmation given **after the dry-run result has been reported** ("yes", "go", "confirm", "do it", "proceed"):

```bash
cd Testbook-EMI-Update-Utility && python cli.py update \
  --phone 9876543210 \
  --sale 150000 --down 16500 \
  --emi 10270 --tenure 13
```

### Step 5: Post-update summary
After a successful update (HTTP 200 + success:true), post the full summary:

```
✅ EMI Updated Successfully

  Learner:       Rahul Kumar
  Phone:         9876543210
  Email:         rahul@example.com
  EMI ID:        60a1b2c3d4e5f6...
  Course:        Testbook Pass Pro
  Sale Amount:   ₹1,50,000
  Down Payment:  ₹16,500
  Remaining:     ₹1,33,500
  Tenure:        13 months
  EMI/month:     ₹10,270
  First EMI:     2026-06-01
  BD:            Priya Sharma / North Team

  ⚠️ Sale amount differed by ₹5 from query (within tolerance)
```

Use ⚠️ next to any flagged fields. Use ✏️ next to any adjusted values.

### Critical safety rules
- **NEVER use --force** unless the user explicitly says "force" or "override"
- **NEVER skip the dry-run step** — every complete and unambiguous update request must be previewed automatically before any live write
- **NEVER fire an update without the user saying "yes"/"go"/"confirm"/"proceed" after reviewing the dry-run result**
- **NEVER guess a phone number or amount** — if unclear, ask
- **NEVER echo the bearer token** in output

## Workflow

For every record the user provides, follow these steps in order. When the user pastes a complete unstructured WhatsApp EMI-update message, default to running the dry run after extraction instead of waiting for the user to ask for it.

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

Once the dry run has been shown to the user and the user explicitly confirms the live write, execute via `cli.py`:

```bash
cd Testbook-EMI-Update-Utility && python cli.py update \
  --phone <phone> \
  --sale <sale> --down <down> \
  --emi <emi> --tenure <tenure>
```

Before a live write, prefer `python3 fetch_token.py --cache` so the CLI has a fresh bearer from the hosted token endpoint (Vercel). The helper already knows the endpoint URL; it only needs `TOKEN_ENDPOINT_API_KEY` from the gitignored local config file or environment. Then the CLI uses the standard token cache. If a write returns HTTP 401, run the helper again and retry once. The older TOTP login path remains a fallback only when the token endpoint is unavailable.

### 5. Report back in the standard summary format

After every successful update, post the summary table described in the Safety-First Execution Protocol above.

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
- **Token handling**: prefer the hosted token helper (`fetch_token.py`) for this user. The helper stores the endpoint URL in code and requires only the private API key at runtime. If token refresh still fails, report the error clearly — do not retry in a loop.
- **Idempotency**: the endpoint overwrites the plan. Re-firing with the same params is safe but unnecessary.
- **Method**: must be POST. Other methods return 405.
- **Audit log**: `audit.jsonl` is written per-run but ephemeral in cloud containers. For persistent audit trail, use the local CLI.

## Helper CLI

The repo ships `cli.py` that bundles lookup + math checks + update + auto-login + batch + audit + undo. Subcommands:

```bash
python cli.py login                          # force fresh login + cache token
python cli.py update --phone N --sale S --down D --emi E --tenure T  [--dry-run]
python cli.py batch  [--dry-run]              # reads multi-block stdin
python cli.py undo   --emi-id <id>            # revert most recent update
python cli.py decode-totp --uri 'otpauth-migration://...'   # one-time setup
```

`update_emi.py` is now a reusable library (no `__main__`). Math-check tolerances and behaviour are unchanged from the prior workflow.

### Token lifecycle

The preferred token path for this user is the hosted token endpoint helper (Vercel). Run `python3 fetch_token.py --cache` before any confirmed live update to cache a current bearer at `~/.cache/testbook-emi/token.json`. The helper has the endpoint URL built in as a non-secret default and reads only the private API key from the local gitignored `.token_endpoint.env` file (legacy `.railway_token_endpoint.env` also read) or the `TOKEN_ENDPOINT_API_KEY` environment variable.

If a cached bearer is expired or rejected, fetch again with the helper and retry the write once. Only if the token endpoint is unavailable should you fall back to the older TOTP auto-login path or ask for a manual token.

Legacy TOTP auto-login credentials are read from environment variables: `LMS_EMAIL`, `LMS_PASSWORD`, `LMS_TOTP_SEED`. The bearer is cached at `~/.cache/testbook-emi/token.json`. The TOTP seed is recovered once via Google Authenticator's "Transfer accounts → Export" flow and decoded with `cli.py decode-totp`.

### Audit + undo

Every fired update is appended to `audit.jsonl` (gitignored). `cli.py undo --emi-id <id>` reads the most recent entry for that emi_id and re-fires the previous plan, recording the undo as a new audit line tagged `kind=undo`.

### Batch

`cli.py batch` reads from stdin. Format: one or more learner blocks separated by blank lines, using the labels listed under "Required Inputs" above. Each record runs the same lookup → math → fire pipeline; failures don't abort the batch — they show in the summary table at the end.
