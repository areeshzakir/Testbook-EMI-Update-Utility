#!/usr/bin/env python3
"""
Testbook EMI installment update helper.

Workflow:
  1. Pull the live transactions CSV from the queries endpoint.
  2. Find the learner record by phone number.
  3. Run sale-amount and EMI-plan math checks against tolerances.
  4. If clean (or --force), fire POST to the admin update-installments endpoint.

Usage:
  python update_emi.py --phone 6305774800 \
      --sale 150000 --down 16500 --emi 10270 --tenure 13 \
      --token "Bearer eyJhbG..." \
      [--dry-run] [--sale-tolerance 10] [--emi-tolerance 100] [--force]

Exit codes:
  0  update fired successfully (or dry-run completed cleanly)
  1  no matching record found
  2  multiple records matched (rerun with --emi-id <id> to pick one)
  3  math-check tolerance violated; corrected plan printed
  4  HTTP / auth failure on update
  5  bad input
"""

import argparse
import csv
import io
import json
import re
import sys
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


def fetch_csv(url: str) -> str:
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

    # Sale amount check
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

    # Down-payment check
    down_delta = stated_down - query_paid
    if down_delta != 0:
        flags.append(
            f"Down-payment differs from query paidAmount by {fmt_inr(down_delta)} "
            f"(stated {fmt_inr(stated_down)} vs query {fmt_inr(query_paid)})."
        )

    # EMI plan check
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
        return e.code, e.read().decode("utf-8", errors="replace")


def main():
    p = argparse.ArgumentParser(description="Update Testbook learner EMI installments.")
    p.add_argument("--phone", required=True, help="10-digit learner phone number")
    p.add_argument("--sale", type=float, required=True, help="stated sale amount")
    p.add_argument("--down", type=float, required=True, help="stated down payment")
    p.add_argument("--emi", type=int, required=True, help="stated per-month EMI")
    p.add_argument("--tenure", type=int, required=True, help="stated number of installments")
    p.add_argument("--token", help="Bearer token (with or without 'Bearer ' prefix)")
    p.add_argument("--emi-id", help="explicit EMI ID (skip phone lookup if multiple matches)")
    p.add_argument("--sale-tolerance", type=float, default=10, help="sale amount ± tolerance (default 10)")
    p.add_argument("--emi-tolerance", type=float, default=100, help="EMI plan total ± tolerance (default 100)")
    p.add_argument("--dry-run", action="store_true", help="run lookup + checks but skip the update")
    p.add_argument("--force", action="store_true", help="fire even if tolerances are violated")
    args = p.parse_args()

    print(f"→ Fetching transactions CSV…")
    csv_text = fetch_csv(QUERY_CSV_URL)

    print(f"→ Searching for phone …{args.phone[-10:]}")
    rows = find_records_by_phone(csv_text, args.phone)

    if not rows:
        print("✗ No matching record found.")
        return 1

    if args.emi_id:
        rows = [r for r in rows if r.get("emiId") == args.emi_id]
        if not rows:
            print(f"✗ No record with phone match AND emiId={args.emi_id}")
            return 1

    if len(rows) > 1:
        print(f"⚠️  {len(rows)} matching records — rerun with --emi-id <id>:")
        for r in rows:
            print(f"   • {r.get('emiId')}  {r.get('StudentName')}  "
                  f"{r.get('courseName')}  total={r.get('TotalAmount')}  "
                  f"paid={r.get('paidAmount')}  status={r.get('status')}")
        return 2

    row = rows[0]
    emi_id = row.get("emiId")
    print(f"✓ Match: {row.get('StudentName')}  contact={row.get('StudentContact')}  emiId={emi_id}")
    print(f"  course   : {row.get('courseName')}")
    print(f"  status   : {row.get('status')}  mandate={row.get('mandateStatus')}")
    print(f"  total    : {fmt_inr(row.get('TotalAmount') or 0)}  "
          f"paid={fmt_inr(row.get('paidAmount') or 0)}")
    print(f"  due/last : {row.get('firstEmi_dueOn')}  →  {row.get('lastEmiDate')}")

    query_total = float(row.get("TotalAmount") or 0)
    query_paid = float(row.get("paidAmount") or 0)
    res = math_check(
        stated_sale=args.sale,
        stated_down=args.down,
        stated_emi=args.emi,
        stated_tenure=args.tenure,
        query_total=query_total,
        query_paid=query_paid,
        sale_tol=args.sale_tolerance,
        emi_tol=args.emi_tolerance,
    )

    print()
    print(f"→ Math checks (sale ±{fmt_inr(args.sale_tolerance)}, "
          f"emi ±{fmt_inr(args.emi_tolerance)}):")
    print(f"  remaining  : {fmt_inr(res['remaining'])}")
    print(f"  plan total : {fmt_inr(res['plan_total'])}  "
          f"(Δ {fmt_inr(res['plan_delta'])})")
    for f in res["flags"]:
        print(f"  ⚠️  {f}")
    for i in res["issues"]:
        print(f"  ✗ {i}")

    if res["issues"] and not args.force:
        if res["suggestions"]:
            print()
            print("Suggested corrected plans:")
            for label, s in res["suggestions"].items():
                print(f"  • {label}: {s['tenure']} × {fmt_inr(s['emi'])} "
                      f"= {fmt_inr(s['total'])}  (Δ {fmt_inr(s['delta_vs_remaining'])})")
        print()
        print("Tolerances violated. Re-run with corrected --emi/--tenure, or --force to override.")
        return 3

    if args.dry_run:
        print()
        print(f"✓ Dry-run OK — would POST: emiId={emi_id}, "
              f"installmentAmount={args.emi}, numberOfInstallments={args.tenure}")
        return 0

    if not args.token:
        print("✗ --token is required to fire the update (or use --dry-run).")
        return 5

    print()
    print(f"→ POST update-installments  emiId={emi_id}  "
          f"installmentAmount={args.emi}  numberOfInstallments={args.tenure}")
    status, body = fire_update(emi_id, args.emi, args.tenure, args.token)
    print(f"  HTTP {status}")
    print(f"  {body.strip()}")
    if status == 200:
        try:
            parsed = json.loads(body)
            if parsed.get("success") is True:
                return 0
        except json.JSONDecodeError:
            pass
    if status == 401:
        print("  → Bearer token rejected. Get a fresh one from the admin panel.")
    return 4


if __name__ == "__main__":
    sys.exit(main())
