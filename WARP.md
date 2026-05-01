# Testbook EMI Update Utility — Agent Rules

## ⚠️ This is a financial system

Every update changes a student's EMI installment plan — wrong values mean a student pays more or less than promised. Treat every operation as irreversible.

## Mandatory rules

0. **Never plan — just execute.** This system is fully configured. Do NOT create plans, design documents, or setup proposals. When the user pastes a message, immediately parse it and start the update workflow. The infrastructure, secrets, and auth are already set up.
1. **Always dry-run first.** Run `python cli.py update ... --dry-run` before every real update. No exceptions.
2. **Never fire without explicit user confirmation.** The user must say "yes", "go", "confirm", "proceed", or "do it" before any non-dry-run execution.
3. **Never use `--force`** unless the user explicitly says "force" or "override". Tolerance violations exist for a reason.
4. **Never guess ambiguous values.** If a phone number, amount, or field mapping is unclear from the user's message, ask for clarification. A wrong guess here has real financial consequences.
5. **Never echo or log the bearer token.** Auth is handled automatically by `auth.py`. Do not print token values in any output.
6. **Report everything in-thread.** When triggered from Slack, post all results (success summaries, errors, questions) directly in the Slack thread. Never say "check the run link" or "see the dashboard" — the user should not need to leave Slack.

## Entry point

The CLI entry point is `cli.py` in the repo root (`Testbook-EMI-Update-Utility/`):

```bash
cd Testbook-EMI-Update-Utility && python cli.py update \
  --phone <phone> --sale <sale> --down <down> \
  --emi <emi> --tenure <tenure> [--dry-run]
```

Do NOT run `update_emi.py` directly — it is a library with no `__main__`.

## Authentication

Auth is automatic via TOTP-based login. The environment has `LMS_EMAIL`, `LMS_PASSWORD`, and `LMS_TOTP_SEED` injected as secrets. The CLI resolves tokens in this order:

1. `--token` CLI arg (manual override)
2. `LMS_BEARER` env var
3. Cached token (~11 hour TTL)
4. Auto-login via email + password + TOTP

On 401, the CLI auto-refreshes and retries once. If auth fails completely, report the error and stop — do not loop.

## Parsing user messages

Users paste unstructured WhatsApp messages. See the SKILL.md in `.warp/skills/emi-update/` for detailed parsing rules covering:
- Indian currency formats (lakh, k, ₹, Rs.)
- Hindi/Hinglish terms
- Field inference from context
- Ambiguity handling
