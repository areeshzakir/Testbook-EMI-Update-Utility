"""Testbook EMI installment update — core library.

Reusable helpers consumed by `cli.py`, `batch.py`, and `audit.py`. The
single-record CLI lives in `cli.py emi update`; this module no longer has a
`__main__` block.

Public surface:
    QUERY_CSV_URL, UPDATE_URL_TMPL
    fetch_csv(url) -> str
    find_records_by_phone(csv_text, phone) -> list[dict]
    math_check(...) -> dict
    fire_update(emi_id, emi_amount, tenure, token) -> tuple[int, str]
    fmt_inr(n) -> str
    TokenExpired                  # raised by fire_update on HTTP 401
"""

import csv
import io
import re
import urllib.error
import urllib.parse
import urllib.request

QUERY_CSV_URL = (
    "https://data.testbook.com/api/queries/18351/results.csv"
    "?api_key=Wg8bUe8ijZ1g3OijQGtPVDFRXYaGcYFChODQ65kg"
)
UPDATE_URL_TMPL = (
    "https://api.testbook.com/api/v2/admin/emi/{emi_id}/update-installments"
    "?installmentAmount={emi}&numberOfInstallments={tenure}"
)


class TokenExpired(Exception):
    """Raised when the LMS rejects the bearer (HTTP 401). Callers refresh + retry once."""


def fetch_csv(url: str = QUERY_CSV_URL) -> str:
    with urllib.request.urlopen(url, timeout=60) as resp:
        return resp.read().decode("utf-8", errors="replace")


def find_records_by_phone(csv_text: str, phone: str) -> list[dict]:
    """Return all rows whose StudentContact contains the given 10-digit phone."""
    digits = re.sub(r"\D", "", phone)[-10:]
    if len(digits) != 10:
        raise ValueError(f"phone must contain at least 10 digits, got: {phone!r}")
    reader = csv.DictReader(io.StringIO(csv_text))
    return [
        row
        for row in reader
        if digits in re.sub(r"\D", "", row.get("StudentContact", "") or "")
    ]


def fmt_inr(n) -> str:
    try:
        n = float(n)
    except (TypeError, ValueError):
        return str(n)
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n == int(n):
        s = f"{int(n):,}"
    else:
        s = f"{n:,.2f}"
    return f"{sign}₹{s}"


def math_check(stated_sale, stated_down, stated_emi, stated_tenure,
               query_total, query_paid,
               sale_tol=10, emi_tol=100):
    issues = []
    flags = []
    suggestions = {}

    sale_delta = stated_sale - query_total
    if abs(sale_delta) > sale_tol:
        issues.append(
            f"Sale amount off by {fmt_inr(sale_delta)} "
            f"(stated {fmt_inr(stated_sale)} vs query {fmt_inr(query_total)}); "
            f"exceeds ±{fmt_inr(sale_tol)} tolerance."
        )
    elif sale_delta != 0:
        flags.append(
            f"Sale amount differs by {fmt_inr(sale_delta)} "
            f"(within ±{fmt_inr(sale_tol)} tolerance)."
        )

    down_delta = stated_down - query_paid
    if down_delta != 0:
        flags.append(
            f"Down-payment differs from query paidAmount by {fmt_inr(down_delta)} "
            f"(stated {fmt_inr(stated_down)} vs query {fmt_inr(query_paid)})."
        )

    remaining = stated_sale - stated_down
    plan_total = stated_emi * stated_tenure
    plan_delta = plan_total - remaining
    if abs(plan_delta) > emi_tol:
        ideal_emi = round(remaining / stated_tenure)
        ideal_tenure_for_emi = round(remaining / stated_emi)
        suggestions["keep_tenure"] = {
            "emi": ideal_emi,
            "tenure": stated_tenure,
            "total": ideal_emi * stated_tenure,
            "delta_vs_remaining": ideal_emi * stated_tenure - remaining,
        }
        suggestions["keep_emi"] = {
            "emi": stated_emi,
            "tenure": ideal_tenure_for_emi,
            "total": stated_emi * ideal_tenure_for_emi,
            "delta_vs_remaining": stated_emi * ideal_tenure_for_emi - remaining,
        }
        issues.append(
            f"EMI plan total {fmt_inr(plan_total)} ({stated_tenure} × {fmt_inr(stated_emi)}) "
            f"deviates from remaining {fmt_inr(remaining)} by {fmt_inr(plan_delta)}; "
            f"exceeds ±{fmt_inr(emi_tol)} tolerance."
        )
    elif plan_delta != 0:
        flags.append(
            f"EMI plan total {fmt_inr(plan_total)} differs from remaining "
            f"{fmt_inr(remaining)} by {fmt_inr(plan_delta)} "
            f"(within ±{fmt_inr(emi_tol)} tolerance)."
        )

    return {
        "issues": issues,
        "flags": flags,
        "suggestions": suggestions,
        "remaining": remaining,
        "plan_total": plan_total,
        "plan_delta": plan_delta,
    }


def fire_update(emi_id: str, emi_amount: int, tenure: int, token: str) -> tuple[int, str]:
    """POST update-installments. Raises TokenExpired on HTTP 401 so callers can refresh."""
    url = UPDATE_URL_TMPL.format(
        emi_id=urllib.parse.quote(emi_id, safe=""),
        emi=emi_amount,
        tenure=tenure,
    )
    auth = token if token.lower().startswith("bearer ") else f"Bearer {token}"
    req = urllib.request.Request(url, method="POST", headers={"Authorization": auth})
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="replace")
        if e.code == 401:
            raise TokenExpired(body) from e
        return e.code, body
