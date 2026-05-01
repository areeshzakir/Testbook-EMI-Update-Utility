"""Append-only audit log + undo for EMI updates.

Every fired update is appended as one JSON object per line to `audit.jsonl`
at the repo root. Undo reads the most recent entry for an emi_id and re-fires
update-installments with the *before* values, then logs the undo.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import update_emi

AUDIT_PATH = Path(os.environ.get("EMI_AUDIT_PATH", Path(__file__).parent / "audit.jsonl"))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def record_update(*, emi_id: str, learner_name: str | None,
                  before: dict, after: dict,
                  http_status: int, response_body: str,
                  kind: str = "update") -> dict:
    """Append one audit line. Returns the recorded dict."""
    entry = {
        "ts": _now_iso(),
        "kind": kind,
        "emi_id": emi_id,
        "learner_name": learner_name,
        "before": before,
        "after": after,
        "http_status": http_status,
        "response_body": response_body,
    }
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with AUDIT_PATH.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return entry


def iter_entries() -> list[dict]:
    if not AUDIT_PATH.exists():
        return []
    out = []
    with AUDIT_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return out


def _entry_succeeded(entry: dict) -> bool:
    """True if the entry recorded an actually-applied mutation.

    Successful = HTTP 200 AND response body parses to JSON with `success: true`.
    Failed attempts (non-200, or 200 + success:false) are stored for diagnostic
    value but must not be undo targets — they didn't change LMS state, so
    re-firing their `before` would skip past the last good plan.
    """
    if entry.get("http_status") != 200:
        return False
    body = entry.get("response_body")
    if not isinstance(body, str):
        return False
    try:
        return json.loads(body).get("success") is True
    except (json.JSONDecodeError, AttributeError):
        return False


def last_for_emi_id(emi_id: str, *, only_successful: bool = False) -> dict | None:
    """Most recent audit entry for emi_id, or None.

    `only_successful=True` skips entries whose API call returned non-200 or
    `{success: false}`. Use this for undo target selection so failed attempts
    don't poison the rollback chain. Defaults False for backward compatibility.
    """
    matches = [e for e in iter_entries() if e.get("emi_id") == emi_id]
    if only_successful:
        matches = [e for e in matches if _entry_succeeded(e)]
    return matches[-1] if matches else None


def undo(emi_id: str, token: str) -> tuple[int, str, dict]:
    """Re-fire update-installments with the previous plan's *before* values.

    Returns (http_status, response_body, recorded_entry).
    Raises LookupError if no prior audit entry exists for emi_id.
    """
    prev = last_for_emi_id(emi_id)
    if prev is None:
        raise LookupError(f"no audit entry found for emi_id={emi_id}")
    before = prev["before"]
    revert_emi = int(before["emi"])
    revert_tenure = int(before["tenure"])
    status, body = update_emi.fire_update(emi_id, revert_emi, revert_tenure, token)
    entry = record_update(
        emi_id=emi_id,
        learner_name=prev.get("learner_name"),
        before=prev["after"],
        after={"emi": revert_emi, "tenure": revert_tenure},
        http_status=status,
        response_body=body,
        kind="undo",
    )
    return status, body, entry
