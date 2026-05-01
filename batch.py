"""Batch parser + runner for pasted multi-record EMI update blocks.

Input format (read from stdin): one or more learner blocks separated by blank
lines. Each block uses the labels documented in SKILL.md:

    Learner Name: ...
    Contact / Mobile: 9876543210
    Email: optional@x.com
    Sale Amount: 150000
    Down Payment: 16500
    EMI Amount: 10270
    EMI Tenure: 13

Required keys per block: phone, sale, down, emi, tenure.
"""

import re
import sys

LABEL_MAP = {
    "phone": ("contact / mobile", "contact", "mobile", "phone"),
    "name": ("learner name", "name"),
    "email": ("email",),
    "sale": ("sale amount", "course fee", "offered fees", "fees", "sale"),
    "down": ("down payment", "down"),
    "emi": ("emi amount per month", "emi per month", "emi amount", "emi"),
    "tenure": ("emi tenure", "tenure", "installments", "months"),
}

# Flatten and sort by alias length desc so "emi tenure" wins over "emi".
_ALIAS_TABLE: list[tuple[str, str]] = sorted(
    ((alias, canon) for canon, aliases in LABEL_MAP.items() for alias in aliases),
    key=lambda x: -len(x[0]),
)


def _norm(label: str) -> str:
    # Drop parenthesised qualifiers ("EMI Amount (per month)" -> "EMI Amount").
    label = re.sub(r"\s*\(.*?\)\s*", " ", label)
    return re.sub(r"\s+", " ", label.strip().lower())


def _to_canonical(label: str) -> str | None:
    """Resolve a (possibly slash-separated) label to a canonical key.

    SKILL.md documents label combos like `Sale Amount / Course Fee / Offered Fees`,
    `Contact / Mobile`, and `EMI Tenure (months / installments)`. Users paste those
    verbatim. Try the whole normalized label first, then each `/`-separated fragment.
    """
    n = _norm(label)
    for alias, canon in _ALIAS_TABLE:
        if n == alias:
            return canon
    if "/" in n:
        for fragment in n.split("/"):
            fragment = fragment.strip()
            for alias, canon in _ALIAS_TABLE:
                if fragment == alias:
                    return canon
    return None


def parse_blocks(text: str) -> list[dict]:
    """Split on blank lines; parse `Label: value` lines per block."""
    blocks = re.split(r"\n\s*\n", text.strip())
    records = []
    for raw in blocks:
        rec = {}
        for line in raw.splitlines():
            if ":" not in line:
                continue
            label, _, value = line.partition(":")
            canon = _to_canonical(label)
            if canon is None:
                continue
            rec[canon] = value.strip()
        if rec:
            records.append(rec)
    return records


def coerce_amount(s: str) -> float:
    """₹1,50,000 / Rs. 1,50,000 / INR 150000 / 150000.00 -> 150000.0

    Handles common Indian currency prefixes (Rs / Rs. / INR / ₹), thousand
    separators (commas), and decimal points. The naive `re.sub(r'[^\\d.\\-]', '')`
    approach kept the dot in `Rs.` and produced `.150000` -> 0.15 — strip
    currency tokens FIRST, then drop commas, only then strip remaining junk.
    """
    if not s:
        raise ValueError(f"could not parse number from {s!r}")
    cleaned = re.sub(r"(?i)\b(rs|inr|usd|eur|gbp)\b\.?", "", s)
    cleaned = re.sub(r"[₹$€£]", "", cleaned)  # ₹ $ € £
    cleaned = cleaned.replace(",", "")
    cleaned = re.sub(r"[^\d.\-]", "", cleaned)
    if not cleaned or cleaned in (".", "-", "-.", ".-"):
        raise ValueError(f"could not parse number from {s!r}")
    return float(cleaned)


def coerce_int(s: str) -> int:
    return int(coerce_amount(s))


def coerce_phone(s: str) -> str:
    digits = re.sub(r"\D", "", s or "")
    if len(digits) < 10:
        raise ValueError(f"phone needs 10 digits, got {s!r}")
    return digits[-10:]


def normalize_record(rec: dict) -> dict:
    """Validate + coerce types. Raises ValueError on missing/bad fields."""
    missing = [k for k in ("phone", "sale", "down", "emi", "tenure") if k not in rec]
    if missing:
        raise ValueError(f"missing fields {missing} in record {rec!r}")
    return {
        "name": rec.get("name"),
        "email": rec.get("email"),
        "phone": coerce_phone(rec["phone"]),
        "sale": coerce_amount(rec["sale"]),
        "down": coerce_amount(rec["down"]),
        "emi": coerce_int(rec["emi"]),
        "tenure": coerce_int(rec["tenure"]),
    }


def read_stdin() -> str:
    if sys.stdin.isatty():
        print("Paste records (blank line between blocks). End with Ctrl-D:", file=sys.stderr)
    return sys.stdin.read()
