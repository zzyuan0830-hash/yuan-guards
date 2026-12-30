# Dedup gate

`guards.dedup_gate` is a fail-closed pre-send check. It reads a JSON ledger plus one or more sent-check and draft-record files. If a required source is missing, stale, unreadable, or disagrees with another source, the gate returns `BLOCK` or `NEEDS_REVIEW` instead of guessing.

`ALLOW` means the configured sources were present and consistent. It is not permission to send mail or create a card. The tool never sends email.

## 1-minute example

From the repository root:

```bash
bash examples/dedup_gate/run_example.sh
```

That script validates the synthetic ledger, then checks `new-prospect@buyer-example.com` against two fictional mailboxes, `sales@example.com` and `ops@example.com`. Expected verdict: `ALLOW`.

Manual equivalent:

```bash
python3 -m guards.dedup_gate validate --ledger examples/dedup_gate/ledger.json

python3 -m guards.dedup_gate check \
  --config examples/dedup_gate/config.json \
  --email new-prospect@buyer-example.com \
  --round intro
```

## Verdicts and exit codes

| Verdict | Exit code | Meaning |
|---|---|---|
| `ALLOW` | 0 | Required sources are present; no duplicate, conflict, or pending draft matched |
| `NEEDS_REVIEW` | 2 | An unverified pending or unsent draft matched |
| `BLOCK` | 3 | Missing/stale source, duplicate send, conflicting status, or incomplete coverage |
| validate failed | 1 | Ledger structure or source hash check failed |
| usage error | 4 | Invalid CLI arguments |

Every `check` response is JSON with `decision`, `reason_codes`, `reasons`, `matched_record_ids`, and `next_step`.

Common reason codes:

- `missing_ledger` / `invalid_ledger` / `source_missing` / `source_changed`
- `missing_sent_source` / `missing_draft_source` / `invalid_draft_source` / `stale_source`
- `duplicate_contact`
- `conflicting_status`
- `pending_draft`
- `coverage_incomplete`
- `query_mismatch`
- `unknown_sent_status`

## Configuration

Pass paths on the CLI, or put them in a JSON config file. Relative paths in the config resolve against the config file directory. Nothing is hardcoded.

```json
{
  "ledger": "ledger.json",
  "sent_checks": ["sent_checks.json"],
  "draft_records": ["drafts.json"],
  "required_mailboxes": ["sales@example.com", "ops@example.com"],
  "require_draft_records": true,
  "max_age_hours": 72
}
```

CLI flags override config values:

```bash
python3 -m guards.dedup_gate check \
  --ledger ledger.json \
  --sent-checks sent_a.json \
  --sent-checks sent_b.json \
  --draft-records drafts.json \
  --mailbox sales@example.com \
  --mailbox ops@example.com \
  --email prospect@buyer-example.com \
  --round intro \
  --max-age-hours 72
```

`--mailbox` is required at least once, either on the CLI or in `required_mailboxes`. `--sent-checks` may be repeated. If `max_age_hours` is set, `generated_at` on the ledger and `checked_at` on each sent-check file must be present and recent.

## Ledger shape

```json
{
  "schema_version": "1.0",
  "generated_at": "2026-01-15T12:00:00Z",
  "coverage_complete": true,
  "coverage_gaps": [],
  "source_files": [{"path": "sources/sent_export.json", "sha256": "..."}],
  "records": [
    {
      "record_id": "R0001",
      "account_name": "Northwind Buyer",
      "recipient_email": "prospect@buyer-example.com",
      "alt_emails": [],
      "thread_id": "thread-1",
      "round_or_purpose": "intro",
      "mailbox_scope": "sales@example.com",
      "source_file": "sources/sent_export.json",
      "recorded_time": "2026-01-10T09:00:00Z",
      "raw_status": "sent",
      "status": "sent",
      "conflict_flag": false,
      "notes": ""
    }
  ]
}
```

Allowed `status` values: `needs_review`, `pending_unconfirmed`, `sent`, `void`, `draft_unsent`.

Matching uses the query email, recorded alternate emails, corporate domain (public mailbox domains such as `example.com` are not expanded), thread id, and account name when a record has no email.

## Sent-check shape

```json
{
  "query_email": "prospect@buyer-example.com",
  "checked_at": "2026-01-15T12:00:00Z",
  "mailboxes": {
    "sales@example.com": {
      "available": true,
      "checked": true,
      "same_round_sent": false
    }
  }
}
```

Each required mailbox must appear with `available: true`, `checked: true`, and `same_round_sent` set to a JSON boolean `true` or `false`. Numeric values such as `1` are rejected.

If two sent-check files report different results for the same required mailbox, the gate returns `BLOCK` with `conflicting_status` and keeps both results as conflicting evidence.

Draft-record sources must contain object records whose `status` is a string from the allowed ledger statuses. Non-object entries, missing statuses, unknown statuses, and non-string statuses return `BLOCK` with `invalid_draft_source`.

For duplicate and conflict checks, the gate trims both round values and looks for the requested text anywhere in the recorded round, ignoring case. A missing or blank `--round` keeps all matching sends in scope. A blank or unknown recorded round also stays in scope. A known different round can be excluded.

`upsert` stores `conflict_flag: false` when that field is omitted, so the ledger remains valid.

Ledger entries and `upsert` records require a string `status` from the allowed set. If the ledger fails validation, `check` returns the structured JSON `BLOCK` result and does not attempt to match malformed records.

## What this does not do

- It does not query Gmail or any live mailbox.
- It does not send messages or create drafts.
- It does not treat a missing source as “no duplicate found”.
