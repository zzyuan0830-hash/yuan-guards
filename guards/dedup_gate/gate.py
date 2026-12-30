"""Fail-closed pre-send deduplication gate.

If any required ledger, sent, or draft source is missing, stale, unreadable, or
has conflicting status, the gate refuses to guess and returns BLOCK or
NEEDS_REVIEW. ALLOW means the configured sources were complete and consistent;
it is not permission to send.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from typing import Any

STATUS_ENUM = frozenset({
    "needs_review",
    "pending_unconfirmed",
    "sent",
    "void",
    "draft_unsent",
})
PENDING_STATUSES = frozenset({"pending_unconfirmed", "draft_unsent"})
REQUIRED_FIELDS = (
    "record_id",
    "account_name",
    "recipient_email",
    "thread_id",
    "round_or_purpose",
    "mailbox_scope",
    "source_file",
    "recorded_time",
    "raw_status",
    "status",
    "conflict_flag",
    "notes",
)
LEDGER_TOP_LEVEL = (
    "schema_version",
    "generated_at",
    "source_files",
    "records",
    "coverage_gaps",
)
DEFAULT_FREE_DOMAINS = frozenset({
    "gmail.com",
    "aol.com",
    "yahoo.com",
    "hotmail.com",
    "outlook.com",
    "icloud.com",
    "me.com",
    "example.com",
    "example.invalid",
})

EXIT_ALLOW = 0
EXIT_VALIDATE_FAILED = 1
EXIT_NEEDS_REVIEW = 2
EXIT_BLOCK = 3
EXIT_USAGE = 4

VERDICT_EXIT = {
    "ALLOW": EXIT_ALLOW,
    "NEEDS_REVIEW": EXIT_NEEDS_REVIEW,
    "BLOCK": EXIT_BLOCK,
}


def sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: str | None, label: str) -> tuple[Any, str | None]:
    if not path or not os.path.isfile(path):
        return None, f"{label} missing: {path}"
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle), None
    except Exception as exc:  # noqa: BLE001 — fail closed on any parse error
        return None, f"{label} unreadable or corrupt: {exc}"


def parse_time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.timezone.utc)
    return parsed.astimezone(dt.timezone.utc)


def utc_now(now: dt.datetime | None = None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(dt.timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=dt.timezone.utc)
    return now.astimezone(dt.timezone.utc)


def is_stale(timestamp: Any, max_age_hours: float | None, now: dt.datetime) -> bool:
    if max_age_hours is None:
        return False
    parsed = parse_time(timestamp)
    if parsed is None:
        return True
    age = now - parsed
    return age > dt.timedelta(hours=float(max_age_hours)) or age < dt.timedelta(hours=-1)


def domain_of(email: str | None) -> str | None:
    if not email or "@" not in email:
        return None
    return email.split("@", 1)[1].lower()


def normalize_email(email: str | None) -> str | None:
    if not email or not isinstance(email, str):
        return None
    cleaned = email.strip().lower()
    return cleaned or None


def resolve_path(path: str | None, base_dir: str | None) -> str | None:
    if not path:
        return None
    if os.path.isabs(path) or not base_dir:
        return path
    return os.path.normpath(os.path.join(base_dir, path))


def load_config(path: str | None) -> tuple[dict[str, Any], str | None]:
    if not path:
        return {}, None
    data, err = load_json(path, "config file")
    if err:
        return {}, err
    if not isinstance(data, dict):
        return {}, "config file must be a JSON object"
    base_dir = os.path.dirname(os.path.abspath(path))
    resolved = dict(data)
    for key in ("ledger", "sent_checks", "draft_records"):
        value = resolved.get(key)
        if isinstance(value, str):
            resolved[key] = resolve_path(value, base_dir)
        elif isinstance(value, list):
            resolved[key] = [resolve_path(item, base_dir) for item in value if item]
    return resolved, None


def as_path_list(value: Any) -> list[str]:
    if not value:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(item) for item in value if item]
    return []


def load_ledger(path: str | None) -> tuple[dict[str, Any] | None, str | None]:
    data, err = load_json(path, "ledger")
    if err:
        return None, err
    if not isinstance(data, dict) or not isinstance(data.get("records"), list):
        return None, "ledger structure error: missing records array"
    return data, None


def _valid_status(value: Any) -> bool:
    return isinstance(value, str) and value in STATUS_ENUM


def validate(
    path: str | None,
    check_sources: bool = True,
    max_age_hours: float | None = None,
    now: dt.datetime | None = None,
) -> dict[str, Any]:
    ledger, err = load_ledger(path)
    problems: list[str] = []
    if err:
        return {"ok": False, "problems": [err]}
    assert ledger is not None
    for key in LEDGER_TOP_LEVEL:
        if key not in ledger:
            problems.append(f"missing top-level field {key}")
    if "coverage_complete" in ledger and not isinstance(ledger.get("coverage_complete"), bool):
        problems.append("coverage_complete must be a boolean")
    ids: set[str] = set()
    for index, record in enumerate(ledger.get("records", [])):
        if not isinstance(record, dict):
            problems.append(f"records[{index}] is not an object")
            continue
        for key in REQUIRED_FIELDS:
            if key not in record:
                problems.append(f"records[{index}] missing field {key}")
        if not _valid_status(record.get("status")):
            problems.append(f"records[{index}] status not in enum: {record.get('status')!r}")
        if not isinstance(record.get("conflict_flag"), bool):
            problems.append(f"records[{index}] conflict_flag is not a boolean")
        record_id = record.get("record_id")
        if record_id in ids:
            problems.append(f"duplicate record_id: {record_id}")
        ids.add(record_id)
    sources_missing: list[str] = []
    sources_changed: list[str] = []
    if check_sources:
        ledger_dir = os.path.dirname(os.path.abspath(path)) if path else None
        for source in ledger.get("source_files", []) or []:
            if not isinstance(source, dict):
                problems.append("source_files entries must be objects")
                continue
            source_path = resolve_path(source.get("path"), ledger_dir)
            if not source_path or not os.path.isfile(source_path):
                sources_missing.append(source.get("path"))
            elif source.get("sha256") and sha256_file(source_path) != source["sha256"]:
                sources_changed.append(source.get("path"))
    stale = is_stale(ledger.get("generated_at"), max_age_hours, utc_now(now))
    if stale:
        problems.append("ledger generated_at is missing or stale")
    return {
        "ok": not problems and not sources_missing and not sources_changed,
        "problems": problems,
        "records": len(ledger.get("records", [])),
        "source_files": len(ledger.get("source_files", []) or []),
        "sources_missing": sources_missing,
        "sources_changed_since_build": sources_changed,
        "stale": stale,
    }


def upsert(path: str, record: dict[str, Any]) -> dict[str, Any]:
    ledger, err = load_ledger(path)
    if err:
        raise SystemExit(err)
    assert ledger is not None
    if not _valid_status(record.get("status")):
        raise SystemExit("status is not in the allowed enum")
    records = ledger["records"]
    record_id = record.get("record_id")
    action = "append"
    if record_id:
        for index, existing in enumerate(records):
            if existing.get("record_id") == record_id:
                records[index] = {**existing, **record}
                action = "update"
                break
    if action == "append":
        if not record_id:
            record["record_id"] = f"R{len(records) + 1:04d}"
        # Apply the boolean default before generic field defaults so an omitted
        # conflict_flag is stored as False rather than None.
        if "conflict_flag" not in record or record.get("conflict_flag") is None:
            record["conflict_flag"] = False
        for key in REQUIRED_FIELDS:
            record.setdefault(key, [] if key == "alt_emails" else None)
        record.setdefault("alt_emails", [])
        records.append(record)
    ledger.setdefault("history", []).append({
        "at": utc_now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "action": action,
        "record_id": record.get("record_id"),
    })
    tmp_path = path + ".tmp"
    with open(tmp_path, "w", encoding="utf-8") as handle:
        json.dump(ledger, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    os.replace(tmp_path, path)
    return {"action": action, "record_id": record.get("record_id"), "records": len(records)}


def record_emails(record: dict[str, Any]) -> set[str]:
    emails = set()
    primary = normalize_email(record.get("recipient_email"))
    if primary:
        emails.add(primary)
    for alt in record.get("alt_emails") or []:
        normalized = normalize_email(alt)
        if normalized:
            emails.add(normalized)
    return emails


def match_records(
    records: list[dict[str, Any]],
    email: str | None = None,
    account: str | None = None,
    thread: str | None = None,
    free_domains: frozenset[str] | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    free = free_domains if free_domains is not None else DEFAULT_FREE_DOMAINS
    email = normalize_email(email)
    emails = {email} if email else set()
    changed = True
    while changed:
        changed = False
        for record in records:
            group = record_emails(record)
            if group & emails and not group <= emails:
                emails |= group
                changed = True
    domains = {domain_of(item) for item in emails if domain_of(item) and domain_of(item) not in free}
    threads = {thread} if thread else set()
    for record in records:
        if record.get("thread_id") and record_emails(record) & emails:
            threads.add(record["thread_id"])
    matched: list[dict[str, Any]] = []
    for record in records:
        group = record_emails(record)
        hit = bool(group & emails)
        if not hit and record.get("thread_id") and record["thread_id"] in threads:
            hit = True
        if not hit and domains and any(domain_of(item) in domains for item in group):
            hit = True
        if (
            not hit
            and account
            and not group
            and record.get("account_name")
            and account.lower() in str(record["account_name"]).lower()
        ):
            hit = True
        if hit:
            matched.append(record)
    return matched, sorted(emails)


def _mailbox_map(payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {}
    mailboxes = payload.get("mailboxes", payload)
    return mailboxes if isinstance(mailboxes, dict) else {}


def _sent_result_fingerprint(info: dict[str, Any]) -> tuple[Any, ...]:
    same_round = info.get("same_round_sent")
    if not isinstance(same_round, bool):
        same_round = ("invalid", same_round)
    return (info.get("available") is True, info.get("checked") is True, same_round)


def load_sent_sources(
    paths: list[str],
    required_mailboxes: list[str],
    query_email: str | None,
    max_age_hours: float | None,
    now: dt.datetime,
) -> tuple[dict[str, dict[str, Any]], list[str], list[str]]:
    reasons: list[str] = []
    codes: list[str] = []
    merged: dict[str, dict[str, Any]] = {}
    fingerprints: dict[str, tuple[Any, ...]] = {}
    conflicted: set[str] = set()
    if not paths:
        reasons.append("required sent-check source was not provided")
        codes.append("missing_sent_source")
        return merged, reasons, codes
    for path in paths:
        payload, err = load_json(path, "sent-check source")
        if err:
            reasons.append(err)
            codes.append("missing_sent_source")
            continue
        if not isinstance(payload, dict):
            reasons.append(f"sent-check source is not an object: {path}")
            codes.append("missing_sent_source")
            continue
        if is_stale(payload.get("checked_at"), max_age_hours, now):
            reasons.append(f"sent-check source is missing checked_at or is stale: {path}")
            codes.append("stale_source")
        query = normalize_email(payload.get("query_email"))
        if query and query_email and query != query_email:
            reasons.append(
                f"sent-check source query_email {query} does not match this check {query_email}"
            )
            codes.append("query_mismatch")
        for mailbox, info in _mailbox_map(payload).items():
            if not isinstance(info, dict):
                continue
            key = str(mailbox).lower()
            fingerprint = _sent_result_fingerprint(info)
            previous = fingerprints.get(key)
            if previous is not None and previous != fingerprint:
                conflicted.add(key)
            fingerprints[key] = fingerprint
            merged[key] = info
    required_lower = {item.lower() for item in required_mailboxes}
    for mailbox in sorted(conflicted):
        if mailbox in required_lower:
            reasons.append(
                f"sent-check sources disagree for required mailbox {mailbox}"
            )
            codes.append("conflicting_status")
    for mailbox in required_mailboxes:
        info = merged.get(mailbox.lower())
        if not isinstance(info, dict) or info.get("available") is not True or info.get("checked") is not True:
            reasons.append(f"required mailbox {mailbox} sent-check is missing or unavailable")
            codes.append("missing_sent_source")
        elif not isinstance(info.get("same_round_sent"), bool):
            reasons.append(f"required mailbox {mailbox} sent-check result is unknown")
            codes.append("unknown_sent_status")
    return merged, reasons, codes


def _draft_record_problem(item: Any, index: int, path: str) -> str | None:
    if not isinstance(item, dict):
        return f"draft-record source {path} records[{index}] is not an object"
    status = item.get("status")
    if not _valid_status(status):
        return (
            f"draft-record source {path} records[{index}] "
            f"status is missing or not in enum: {status!r}"
        )
    if "conflict_flag" in item and not isinstance(item.get("conflict_flag"), bool):
        return f"draft-record source {path} records[{index}] conflict_flag is not a boolean"
    return None


def load_draft_records(paths: list[str], required: bool) -> tuple[list[dict[str, Any]], list[str], list[str]]:
    reasons: list[str] = []
    codes: list[str] = []
    records: list[dict[str, Any]] = []
    if required and not paths:
        reasons.append("required draft-record source was not provided")
        codes.append("missing_draft_source")
        return records, reasons, codes
    for path in paths:
        payload, err = load_json(path, "draft-record source")
        if err:
            reasons.append(err)
            codes.append("missing_draft_source")
            continue
        if isinstance(payload, list):
            items = payload
        elif isinstance(payload, dict) and isinstance(payload.get("records"), list):
            items = payload["records"]
        else:
            reasons.append(f"draft-record source has no records array: {path}")
            codes.append("missing_draft_source")
            continue
        source_ok = True
        accepted: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            problem = _draft_record_problem(item, index, path)
            if problem:
                reasons.append(problem)
                codes.append("invalid_draft_source")
                source_ok = False
                continue
            accepted.append(item)
        if source_ok:
            records.extend(accepted)
    return records, reasons, codes


def _record_label(record: dict[str, Any]) -> str:
    source = record.get("source_file") or ""
    return f"{record.get('record_id')}({os.path.basename(str(source))})"


def _known_round(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _sent_record_blocks_round(record: dict[str, Any], requested_round: str | None) -> bool:
    requested = _known_round(requested_round)
    recorded = _known_round(record.get("round_or_purpose"))
    if requested is None or recorded is None:
        return True
    return requested.casefold() in recorded.casefold()


def check(
    ledger_path: str | None,
    sent_check_paths: list[str] | None = None,
    draft_record_paths: list[str] | None = None,
    required_mailboxes: list[str] | None = None,
    email: str | None = None,
    account: str | None = None,
    thread: str | None = None,
    round_or_purpose: str | None = None,
    max_age_hours: float | None = None,
    now: dt.datetime | None = None,
    free_domains: list[str] | None = None,
    require_draft_records: bool = False,
) -> dict[str, Any]:
    reasons: list[str] = []
    codes: list[str] = []
    block = False
    review = False
    now_utc = utc_now(now)
    email = normalize_email(email)
    mailboxes = [item.strip() for item in (required_mailboxes or []) if item and item.strip()]
    sent_paths = list(sent_check_paths or [])
    draft_paths = list(draft_record_paths or [])
    free = frozenset(item.lower() for item in (free_domains or DEFAULT_FREE_DOMAINS))

    if not email and not account and not thread:
        reasons.append("no account, email, or thread was provided, so duplicates cannot be checked")
        codes.append("missing_query")
        block = True

    if not mailboxes:
        reasons.append("no required mailboxes were configured")
        codes.append("missing_sent_source")
        block = True

    ledger, ledger_err = load_ledger(ledger_path)
    ledger_valid = False
    if ledger_err:
        reasons.append(ledger_err)
        codes.append("missing_ledger")
        block = True
    else:
        report = validate(ledger_path, max_age_hours=max_age_hours, now=now_utc)
        if not report["ok"]:
            detail = "; ".join(
                report["problems"][:5]
                + [f"missing source {item}" for item in report["sources_missing"][:5]]
                + [f"changed source {item}" for item in report["sources_changed_since_build"][:5]]
            )
            reasons.append(f"ledger validation failed: {detail}")
            if report["sources_missing"]:
                codes.append("source_missing")
            if report["sources_changed_since_build"]:
                codes.append("source_changed")
            if report.get("stale"):
                codes.append("stale_source")
            codes.append("invalid_ledger")
            block = True
        else:
            ledger_valid = True

    sent_state, sent_reasons, sent_codes = load_sent_sources(
        sent_paths, mailboxes, email, max_age_hours, now_utc
    )
    if sent_reasons:
        reasons.extend(sent_reasons)
        codes.extend(sent_codes)
        block = True

    draft_records, draft_reasons, draft_codes = load_draft_records(draft_paths, require_draft_records)
    if draft_reasons:
        reasons.extend(draft_reasons)
        codes.extend(draft_codes)
        block = True

    matched: list[dict[str, Any]] = []
    if ledger is not None and ledger_valid:
        combined = list(ledger.get("records", [])) + draft_records
        matched, _emails = match_records(combined, email, account, thread, free)
        pending = [item for item in matched if item.get("status") in PENDING_STATUSES]
        review_records = [
            item for item in matched
            if item.get("status") == "needs_review" or item.get("conflict_flag") is True
        ]
        sent_records = [item for item in matched if item.get("status") == "sent"]
        drafts = [item for item in matched if item.get("status") == "draft_unsent"]
        same_round = [
            item for item in sent_records
            if _sent_record_blocks_round(item, round_or_purpose)
        ]

        if review_records:
            labels = ", ".join(_record_label(item) for item in review_records[:8])
            reasons.append(
                f"matched {len(review_records)} needs_review or conflict record(s): {labels}"
            )
            codes.append("conflicting_status")
            block = True
        if pending:
            labels = ", ".join(_record_label(item) for item in pending[:8])
            reasons.append(
                f"matched {len(pending)} unverified pending draft record(s): {labels}"
            )
            codes.append("pending_draft")
            review = True
        if same_round:
            labels = ", ".join(_record_label(item) for item in same_round[:8])
            reasons.append(
                f"matched {len(same_round)} duplicate sent record(s): {labels}"
            )
            codes.append("duplicate_contact")
            block = True
        sent_hits = [
            mailbox for mailbox, info in sent_state.items()
            if mailbox in {item.lower() for item in mailboxes} and info.get("same_round_sent") is True
        ]
        if sent_hits:
            reasons.append("mailbox sent-check reports a same-round send: " + ", ".join(sent_hits))
            codes.append("duplicate_contact")
            block = True
        if sent_hits and (pending or drafts) and not sent_records:
            reasons.append("ledger/draft status is pending or unsent, but sent-check reports a send")
            codes.append("conflicting_status")
            block = True
        required_lower = {item.lower() for item in mailboxes}
        present = {key: value for key, value in sent_state.items() if key in required_lower}
        not_sent_all = (
            bool(present)
            and all(info.get("same_round_sent") is False for info in present.values())
            and len(present) == len(required_lower)
        )
        if same_round and not_sent_all:
            reasons.append(
                "ledger records sent evidence, but every required mailbox sent-check reports no same-round send"
            )
            codes.append("conflicting_status")
            block = True
        if ledger.get("coverage_complete") is not True:
            reasons.append(
                "ledger coverage_complete is not true; unmatched records do not prove there is no duplicate"
            )
            codes.append("coverage_incomplete")
            block = True

    if block:
        decision = "BLOCK"
    elif review:
        decision = "NEEDS_REVIEW"
    else:
        decision = "ALLOW"

    if decision == "ALLOW":
        reasons = [
            "all required sources are present and current; no duplicate send, conflict, or unverified pending draft matched"
        ]
        next_step = (
            "ALLOW only means the pre-send check found no blocking evidence. "
            "A human still decides whether to send. This tool never creates cards or sends mail."
        )
    elif decision == "NEEDS_REVIEW":
        next_step = (
            "Stop and have a human inspect the pending draft before any outbound send. "
            "Do not recreate or send the old draft automatically."
        )
    else:
        next_step = (
            "Stop the outbound send. Repair missing or stale sources, or resolve the conflict, "
            "then run the check again."
        )

    return {
        "decision": decision,
        "query": {
            "account": account,
            "email": email,
            "thread": thread,
            "round": round_or_purpose,
        },
        "reason_codes": sorted(set(codes)),
        "reasons": reasons,
        "matched_record_ids": [item.get("record_id") for item in matched],
        "required_mailboxes": mailboxes,
        "next_step": next_step,
        "creates_card": False,
        "sends_email": False,
        "exit_code": VERDICT_EXIT[decision],
    }
