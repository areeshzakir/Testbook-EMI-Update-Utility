#!/usr/bin/env python3
"""Testbook EMI update CLI.

Subcommands:
    emi login               # force a fresh login + cache token
    emi update --phone N --sale ... [--dry-run]
    emi batch  [--dry-run]   # reads stdin
    emi undo   --emi-id <id>
    emi decode-totp --uri ... | --qr ...
"""

import argparse
import json
import os
import sys
from pathlib import Path

import audit
import auth
import batch
import decode_totp
import update_emi
from update_emi import (
    QUERY_CSV_URL,
    TokenExpired,
    fetch_csv,
    find_records_by_phone,
    fire_update,
    fmt_inr,
    math_check,
)

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent / ".env")
except ImportError:
    pass


class AuthFailed(Exception):
    """Raised when auto-login + retry both fail. Caller decides whether to
    abort, mark a single record failed, or break a batch loop."""


def _safe_int(value) -> int | None:
    """Tolerant numeric parser. Returns None for blank, None, 0, or non-numeric.

    Source CSV columns like `firstEmi_amountToPay` and `Total_emis` are
    sometimes blank, '0', or even 'N/A'. Recording those as `None` in the
    audit log is correct (the prior plan is unknown, so we can't undo).
    Letting raw `int(float(...))` traceback on bad input is not.
    """
    if value is None:
        return None
    try:
        n = int(float(value))
    except (TypeError, ValueError):
        return None
    return n or None


def _api_succeeded(status: int, body: str) -> bool:
    """True only if HTTP 200 AND JSON body has `success: true`.

    The Testbook admin endpoint can return HTTP 200 with `{"success": false, ...}`
    on application-level rejections (e.g. invalid emi_id, plan locked). Treating
    those as success would silently skip failed updates.
    """
    if status != 200:
        return False
    try:
        return json.loads(body).get("success") is True
    except (json.JSONDecodeError, AttributeError):
        return False


def _resolve_token(arg_token: str | None, allow_login: bool = True) -> str:
    """Pick the bearer: explicit arg > env var > cache > login().

    Raises AuthFailed on any login problem so callers can map to a controlled
    exit code instead of bubbling up a traceback.
    """
    if arg_token:
        return arg_token
    env = os.environ.get("LMS_BEARER")
    if env:
        return env
    cached = auth.cached_token()
    if cached:
        return cached
    if not allow_login:
        raise AuthFailed("no token available; pass --token or run `emi login`")
    try:
        return auth.login()
    except auth.LoginError as e:
        raise AuthFailed(str(e)) from e


def _refresh_token() -> str:
    """Force a fresh login. Used as 401 retry."""
    auth.clear_cache()
    return auth.login()


def _fire_with_retry(emi_id: str, emi_amount: int, tenure: int,
                     token: str) -> tuple[int, str, str]:
    """fire_update + one auto-refresh retry on TokenExpired.

    Returns (status, body, token_used).
    """
    try:
        status, body = fire_update(emi_id, emi_amount, tenure, token)
        return status, body, token
    except TokenExpired:
        try:
            new_token = _refresh_token()
        except auth.LoginError as e:
            raise AuthFailed(f"token rejected; auto-login failed: {e}") from e
        try:
            status, body = fire_update(emi_id, emi_amount, tenure, new_token)
            return status, body, new_token
        except TokenExpired as e:
            raise AuthFailed(
                "token rejected twice (after auto-login). "
                "Likely causes: bad TOTP seed, password changed, account locked, "
                f"or LMS auth contract changed. Underlying response: {e}"
            ) from e


# Subcommand: login -----------------------------------------------------------


def cmd_login(args: argparse.Namespace) -> int:
    try:
        token = auth.login()
    except auth.LoginNotConfigured as e:
        print(f"✗ {e}", file=sys.stderr)
        return 5
    except auth.LoginFailed as e:
        print(f"✗ login failed: {e}", file=sys.stderr)
        return 4
    print(f"✓ token cached at {auth.CACHE_PATH}")
    print(f"  bearer prefix: {token[:20]}…")
    return 0


# Subcommand: update ----------------------------------------------------------


class _RecordSelection:
    """Discriminated outcome of `_select_one_record`. Lets the caller map
    each case to its own exit code + message instead of collapsing all
    no-row outcomes onto a single None."""

    class Found:
        def __init__(self, row: dict) -> None: self.row = row

    class NotFound: ...
    class FilteredOut:
        def __init__(self, emi_id: str) -> None: self.emi_id = emi_id

    class Ambiguous:
        def __init__(self, rows: list[dict]) -> None: self.rows = rows


def _select_one_record(rows: list[dict], emi_id: str | None):
    """Pick exactly one row. Return a `_RecordSelection.*` instance describing
    the outcome:
      Found       — exactly one match (post --emi-id filter if supplied)
      NotFound    — phone matched zero rows
      FilteredOut — phone matched, but --emi-id filter zeroed the set
      Ambiguous   — multiple matches and no --emi-id supplied
    """
    if not rows:
        return _RecordSelection.NotFound()
    if emi_id:
        filtered = [r for r in rows if r.get("emiId") == emi_id]
        if not filtered:
            return _RecordSelection.FilteredOut(emi_id)
        if len(filtered) > 1:
            return _RecordSelection.Ambiguous(filtered)
        return _RecordSelection.Found(filtered[0])
    if len(rows) > 1:
        return _RecordSelection.Ambiguous(rows)
    return _RecordSelection.Found(rows[0])


def _print_ambiguous(rows: list[dict]) -> None:
    print(f"⚠️  {len(rows)} matching records — rerun with --emi-id <id>:")
    for r in rows:
        print(f"   • {r.get('emiId')}  {r.get('StudentName')}  "
              f"{r.get('courseName')}  total={r.get('TotalAmount')}  "
              f"paid={r.get('paidAmount')}  status={r.get('status')}")


def _print_match(row: dict) -> None:
    print(f"✓ Match: {row.get('StudentName')}  contact={row.get('StudentContact')}  "
          f"emiId={row.get('emiId')}")
    print(f"  course   : {row.get('courseName')}")
    print(f"  status   : {row.get('status')}  mandate={row.get('mandateStatus')}")
    print(f"  total    : {fmt_inr(row.get('TotalAmount') or 0)}  "
          f"paid={fmt_inr(row.get('paidAmount') or 0)}")
    print(f"  due/last : {row.get('firstEmi_dueOn')}  →  {row.get('lastEmiDate')}")


def _print_math(args: argparse.Namespace, res: dict) -> None:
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
    if res["issues"] and res["suggestions"]:
        print()
        print("Suggested corrected plans:")
        for label, s in res["suggestions"].items():
            print(f"  • {label}: {s['tenure']} × {fmt_inr(s['emi'])} "
                  f"= {fmt_inr(s['total'])}  (Δ {fmt_inr(s['delta_vs_remaining'])})")


def cmd_update(args: argparse.Namespace) -> int:
    print(f"→ Fetching transactions CSV…")
    csv_text = fetch_csv(QUERY_CSV_URL)
    print(f"→ Searching for phone …{args.phone[-10:]}")
    rows = find_records_by_phone(csv_text, args.phone)
    sel = _select_one_record(rows, args.emi_id)
    if isinstance(sel, _RecordSelection.NotFound):
        print(f"✗ No record found for phone …{args.phone[-10:]}.", file=sys.stderr)
        return 1
    if isinstance(sel, _RecordSelection.FilteredOut):
        print(
            f"✗ Phone matched, but no record has emiId={sel.emi_id}. "
            f"Drop --emi-id to see the available matches.",
            file=sys.stderr,
        )
        return 1
    if isinstance(sel, _RecordSelection.Ambiguous):
        _print_ambiguous(sel.rows)
        return 2
    row = sel.row
    _print_match(row)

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
    _print_math(args, res)

    if res["issues"] and not args.force:
        print()
        print("Tolerances violated. Re-run with corrected --emi/--tenure, or --force to override.")
        return 3

    if args.dry_run:
        print()
        print(f"✓ Dry-run OK — would POST: emiId={row.get('emiId')}, "
              f"installmentAmount={args.emi}, numberOfInstallments={args.tenure}")
        return 0

    try:
        token = _resolve_token(args.token)
    except AuthFailed as e:
        print(f"✗ {e}", file=sys.stderr)
        return 4
    emi_id = row.get("emiId")
    print()
    print(f"→ POST update-installments  emiId={emi_id}  "
          f"installmentAmount={args.emi}  numberOfInstallments={args.tenure}")

    before = {
        "emi": _safe_int(row.get("firstEmi_amountToPay")),
        "tenure": _safe_int(row.get("Total_emis")),
    }
    try:
        status, body, _ = _fire_with_retry(emi_id, args.emi, args.tenure, token)
    except AuthFailed as e:
        print(f"✗ auth failed: {e}", file=sys.stderr)
        return 4
    print(f"  HTTP {status}")
    print(f"  {body.strip()}")

    audit.record_update(
        emi_id=emi_id,
        learner_name=row.get("StudentName"),
        before=before,
        after={"emi": args.emi, "tenure": args.tenure},
        http_status=status,
        response_body=body,
    )

    return 0 if _api_succeeded(status, body) else 4


# Subcommand: batch -----------------------------------------------------------


def cmd_batch(args: argparse.Namespace) -> int:
    text = batch.read_stdin()
    blocks = batch.parse_blocks(text)
    if not blocks:
        print("✗ no records parsed from stdin", file=sys.stderr)
        return 5

    records = []
    for i, raw in enumerate(blocks, 1):
        try:
            records.append(batch.normalize_record(raw))
        except ValueError as e:
            print(f"✗ block {i}: {e}", file=sys.stderr)
            return 5

    print(f"→ {len(records)} record(s) parsed. Fetching transactions CSV…")
    csv_text = fetch_csv(QUERY_CSV_URL)

    if args.dry_run:
        token = None
    else:
        try:
            token = _resolve_token(args.token)
        except AuthFailed as e:
            print(f"✗ {e}", file=sys.stderr)
            return 4
    summary = []

    for i, rec in enumerate(records, 1):
        print()
        print(f"── Record {i}/{len(records)}: {rec.get('name') or rec['phone']} ──")
        rows = find_records_by_phone(csv_text, rec["phone"])
        if not rows:
            print("✗ no match")
            summary.append((rec, None, "no_match"))
            continue
        if len(rows) > 1:
            print(f"⚠️  {len(rows)} matches — skipping (use single `update` with --emi-id)")
            summary.append((rec, None, "ambiguous"))
            continue
        row = rows[0]
        _print_match(row)

        res = math_check(
            stated_sale=rec["sale"], stated_down=rec["down"],
            stated_emi=rec["emi"], stated_tenure=rec["tenure"],
            query_total=float(row.get("TotalAmount") or 0),
            query_paid=float(row.get("paidAmount") or 0),
            sale_tol=args.sale_tolerance, emi_tol=args.emi_tolerance,
        )
        _print_math(args, res)

        if res["issues"] and not args.force:
            summary.append((rec, row, "tolerance_violation"))
            continue
        if args.dry_run:
            summary.append((rec, row, "dry_run_ok"))
            continue

        emi_id = row.get("emiId")
        before = {
            "emi": _safe_int(row.get("firstEmi_amountToPay")),
            "tenure": _safe_int(row.get("Total_emis")),
        }
        try:
            status, body, token = _fire_with_retry(emi_id, rec["emi"], rec["tenure"], token)
        except AuthFailed as e:
            # Auth is broken globally; remaining records will all fail the same way.
            # Mark this record + remaining as auth_aborted, break the loop.
            print(f"✗ auth failed: {e}", file=sys.stderr)
            summary.append((rec, row, "auth_aborted"))
            for skipped in records[i:]:
                summary.append((skipped, None, "skipped_auth_aborted"))
            break
        print(f"  HTTP {status}: {body.strip()}")
        audit.record_update(
            emi_id=emi_id,
            learner_name=row.get("StudentName"),
            before=before,
            after={"emi": rec["emi"], "tenure": rec["tenure"]},
            http_status=status,
            response_body=body,
        )
        if _api_succeeded(status, body):
            outcome = "fired_ok"
        elif status == 200:
            outcome = "api_success_false"
        else:
            outcome = f"http_{status}"
        summary.append((rec, row, outcome))

    print()
    print("── Batch summary ──")
    print(f"{'#':<3} {'Phone':<12} {'EMI ID':<28} {'Outcome':<22}")
    failures = 0
    for i, (rec, row, outcome) in enumerate(summary, 1):
        emi_id = (row or {}).get("emiId", "-")
        if outcome not in ("fired_ok", "dry_run_ok"):
            failures += 1
        print(f"{i:<3} {rec['phone']:<12} {emi_id:<28} {outcome:<22}")
    return 6 if failures else 0


# Subcommand: undo ------------------------------------------------------------


def cmd_undo(args: argparse.Namespace) -> int:
    # Skip failed audit entries — re-firing their `before` would skip past
    # the last actually-applied plan and corrupt the rollback chain.
    prev = audit.last_for_emi_id(args.emi_id, only_successful=True)
    if prev is None:
        # Fall back to checking if entries exist at all to give a clearer message
        any_entry = audit.last_for_emi_id(args.emi_id)
        if any_entry is None:
            print(f"✗ no audit entry found for emi_id={args.emi_id}", file=sys.stderr)
        else:
            print(
                f"✗ no SUCCESSFUL audit entry found for emi_id={args.emi_id}. "
                f"All recorded attempts failed (non-200 or success:false). "
                f"Nothing to undo — LMS state is unchanged from before the "
                f"failed attempts.",
                file=sys.stderr,
            )
        return 1
    before = prev.get("before") or {}
    revert_emi = _safe_int(before.get("emi"))
    revert_tenure = _safe_int(before.get("tenure"))
    if revert_emi is None or revert_tenure is None:
        print(
            f"✗ cannot undo emi_id={args.emi_id}: prior plan is missing or "
            f"non-numeric in audit.jsonl (before={before}). Either the source "
            f"CSV was blank when the update was recorded, or the audit line "
            f"was hand-edited. Re-run `update` with the correct numbers "
            f"manually instead.",
            file=sys.stderr,
        )
        return 1
    print(f"→ Reverting emi_id={args.emi_id} to "
          f"emi=₹{revert_emi} tenure={revert_tenure} "
          f"(from prior {prev.get('kind', 'update')} at {prev.get('ts', '?')})")
    if args.dry_run:
        print("✓ Dry-run OK — would re-fire previous plan.")
        return 0
    try:
        token = _resolve_token(args.token)
    except AuthFailed as e:
        print(f"✗ {e}", file=sys.stderr)
        return 4
    try:
        status, body, _ = _fire_with_retry(args.emi_id, revert_emi, revert_tenure, token)
    except AuthFailed as e:
        print(f"✗ auth failed: {e}", file=sys.stderr)
        return 4
    audit.record_update(
        emi_id=args.emi_id,
        learner_name=prev.get("learner_name"),
        before=prev["after"],
        after={"emi": revert_emi, "tenure": revert_tenure},
        http_status=status,
        response_body=body,
        kind="undo",
    )
    print(f"  HTTP {status}: {body.strip()}")
    return 0 if _api_succeeded(status, body) else 4


# Subcommand: decode-totp -----------------------------------------------------


def cmd_decode_totp(args: argparse.Namespace) -> int:
    sys.argv = ["decode_totp.py"]
    if args.uri:
        sys.argv += ["--uri", args.uri]
    if args.qr:
        sys.argv += ["--qr", args.qr]
    return decode_totp.main()


# argparse wiring -------------------------------------------------------------


def _add_tolerance_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--sale-tolerance", type=float, default=10,
                   help="sale amount ± tolerance (default 10)")
    p.add_argument("--emi-tolerance", type=float, default=100,
                   help="EMI plan total ± tolerance (default 100)")


def _add_token_arg(p: argparse.ArgumentParser) -> None:
    p.add_argument("--token", help="Bearer token (with or without 'Bearer ' prefix). "
                                   "Falls back to cache, then auto-login.")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="emi", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    p_login = sub.add_parser("login", help="force a fresh login + cache token")
    p_login.set_defaults(func=cmd_login)

    p_upd = sub.add_parser("update", help="update one EMI plan by phone")
    p_upd.add_argument("--phone", required=True)
    p_upd.add_argument("--sale", type=float, required=True)
    p_upd.add_argument("--down", type=float, required=True)
    p_upd.add_argument("--emi", type=int, required=True)
    p_upd.add_argument("--tenure", type=int, required=True)
    p_upd.add_argument("--emi-id", help="explicit EMI ID (when phone has multiple matches)")
    p_upd.add_argument("--dry-run", action="store_true")
    p_upd.add_argument("--force", action="store_true")
    _add_tolerance_args(p_upd)
    _add_token_arg(p_upd)
    p_upd.set_defaults(func=cmd_update)

    p_batch = sub.add_parser("batch", help="process pasted multi-block records from stdin")
    p_batch.add_argument("--dry-run", action="store_true")
    p_batch.add_argument("--force", action="store_true")
    _add_tolerance_args(p_batch)
    _add_token_arg(p_batch)
    p_batch.set_defaults(func=cmd_batch)

    p_undo = sub.add_parser("undo", help="revert most recent update for an emi_id")
    p_undo.add_argument("--emi-id", required=True)
    p_undo.add_argument("--dry-run", action="store_true")
    _add_token_arg(p_undo)
    p_undo.set_defaults(func=cmd_undo)

    p_dt = sub.add_parser("decode-totp", help="decode Authenticator export to base32 seed")
    src = p_dt.add_mutually_exclusive_group(required=True)
    src.add_argument("--uri")
    src.add_argument("--qr")
    p_dt.set_defaults(func=cmd_decode_totp)

    return p


def main() -> int:
    args = build_parser().parse_args()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
