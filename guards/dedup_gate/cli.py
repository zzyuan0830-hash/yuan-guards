"""CLI for the fail-closed deduplication gate."""
from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from guards.dedup_gate.gate import (
    EXIT_BLOCK,
    EXIT_USAGE,
    EXIT_VALIDATE_FAILED,
    as_path_list,
    check,
    load_config,
    parse_time,
    upsert,
    validate,
)


class GateArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        self.print_usage(sys.stderr)
        print(f"{self.prog}: error: {message}", file=sys.stderr)
        raise SystemExit(EXIT_USAGE)


def _print(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, indent=2))


def _merge_paths(cli_values: list[str] | None, config_value: Any) -> list[str]:
    if cli_values:
        return list(cli_values)
    return as_path_list(config_value)


def build_parser() -> argparse.ArgumentParser:
    parser = GateArgumentParser(
        prog="dedup_gate",
        description=(
            "Fail-closed outreach/send deduplication gate. "
            "ALLOW is not permission to send."
        ),
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    validate_parser = sub.add_parser("validate", help="validate a JSON ledger")
    validate_parser.add_argument("--ledger", required=True)
    validate_parser.add_argument("--config")
    validate_parser.add_argument("--max-age-hours", type=float)
    validate_parser.add_argument("--now", help="ISO-8601 timestamp used for stale checks")

    upsert_parser = sub.add_parser("upsert", help="append or update a ledger record")
    upsert_parser.add_argument("--ledger", required=True)
    upsert_parser.add_argument("--record", required=True, help="JSON object")

    check_parser = sub.add_parser("check", help="run the pre-send deduplication check")
    check_parser.add_argument("--config", help="JSON config file")
    check_parser.add_argument("--ledger")
    check_parser.add_argument("--sent-checks", action="append", default=[], help="sent-check JSON path; repeatable")
    check_parser.add_argument("--draft-records", action="append", default=[], help="draft-record JSON path; repeatable")
    check_parser.add_argument("--mailbox", action="append", default=[], help="required mailbox; repeatable")
    check_parser.add_argument("--email")
    check_parser.add_argument("--account")
    check_parser.add_argument("--thread")
    check_parser.add_argument("--round")
    check_parser.add_argument("--max-age-hours", type=float)
    check_parser.add_argument("--now", help="ISO-8601 timestamp used for stale checks")
    check_parser.add_argument(
        "--require-draft-records",
        action="store_true",
        help="BLOCK if no draft-record source is provided",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.cmd == "validate":
        config, config_err = load_config(args.config)
        if config_err:
            _print({"ok": False, "problems": [config_err]})
            return EXIT_VALIDATE_FAILED
        ledger = args.ledger or config.get("ledger")
        max_age = args.max_age_hours if args.max_age_hours is not None else config.get("max_age_hours")
        now = parse_time(args.now) if args.now else None
        result = validate(ledger, max_age_hours=max_age, now=now)
        _print(result)
        return 0 if result.get("ok") else EXIT_VALIDATE_FAILED

    if args.cmd == "upsert":
        try:
            record = json.loads(args.record)
        except json.JSONDecodeError as exc:
            print(json.dumps({"ok": False, "error": f"record JSON is invalid: {exc}"}))
            return EXIT_USAGE
        if not isinstance(record, dict):
            print(json.dumps({"ok": False, "error": "record must be a JSON object"}))
            return EXIT_USAGE
        try:
            result = upsert(args.ledger, record)
        except SystemExit as exc:
            print(json.dumps({"ok": False, "error": str(exc)}))
            return EXIT_VALIDATE_FAILED
        _print(result)
        return 0

    if args.cmd == "check":
        config, config_err = load_config(args.config)
        if config_err:
            _print({
                "decision": "BLOCK",
                "reason_codes": ["missing_config"],
                "reasons": [config_err],
                "creates_card": False,
                "sends_email": False,
            })
            return EXIT_BLOCK
        ledger = args.ledger or config.get("ledger")
        sent_paths = _merge_paths(args.sent_checks, config.get("sent_checks"))
        draft_paths = _merge_paths(args.draft_records, config.get("draft_records"))
        mailboxes = args.mailbox or list(config.get("required_mailboxes") or [])
        max_age = args.max_age_hours if args.max_age_hours is not None else config.get("max_age_hours")
        now = parse_time(args.now) if args.now else None
        require_drafts = bool(args.require_draft_records or config.get("require_draft_records"))
        free_domains = config.get("free_email_domains")
        result = check(
            ledger_path=ledger,
            sent_check_paths=sent_paths,
            draft_record_paths=draft_paths,
            required_mailboxes=mailboxes,
            email=args.email,
            account=args.account,
            thread=args.thread,
            round_or_purpose=args.round,
            max_age_hours=max_age,
            now=now,
            free_domains=free_domains,
            require_draft_records=require_drafts,
        )
        _print(result)
        return int(result["exit_code"])

    parser.error("unknown command")
    return EXIT_USAGE


if __name__ == "__main__":
    raise SystemExit(main())
