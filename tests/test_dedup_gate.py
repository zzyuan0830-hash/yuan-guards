"""Synthetic tests for the fail-closed deduplication gate.

All fixtures are generated in a temporary directory. No live mailbox is read.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from guards.dedup_gate.gate import check, sha256_file, upsert, validate  # noqa: E402

MAILBOX_A = "sales@example.com"
MAILBOX_B = "ops@example.com"
REQUIRED = [MAILBOX_A, MAILBOX_B]
NOW = "2026-01-15T12:00:00Z"


def write_json(path: Path, payload) -> Path:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return path


def record(**overrides):
    base = {
        "record_id": "R0001",
        "account_name": "Northwind Buyer",
        "recipient_email": "prospect@buyer-example.com",
        "alt_emails": [],
        "thread_id": "thread-1",
        "round_or_purpose": "intro",
        "mailbox_scope": MAILBOX_A,
        "source_file": "sources/sent_export.json",
        "recorded_time": NOW,
        "raw_status": "synthetic",
        "status": "void",
        "conflict_flag": False,
        "notes": "synthetic fixture",
    }
    base.update(overrides)
    return base


def ledger_doc(records=None, source_files=None, coverage_complete=True, generated_at=NOW):
    return {
        "schema_version": "1.0",
        "generated_at": generated_at,
        "coverage_complete": coverage_complete,
        "coverage_gaps": [] if coverage_complete else ["mailbox archive incomplete"],
        "source_files": source_files or [],
        "records": records if records is not None else [record()],
    }


def sent_doc(
    email="clean-candidate@buyer-example.com",
    mailbox_a=True,
    mailbox_b=True,
    sent_a=False,
    sent_b=False,
    drop=None,
    checked_at=NOW,
    unknown=None,
):
    mailboxes = {}
    if drop != MAILBOX_A:
        info = {"available": mailbox_a, "checked": mailbox_a, "same_round_sent": sent_a}
        if unknown == MAILBOX_A:
            info["same_round_sent"] = None
        mailboxes[MAILBOX_A] = info
    if drop != MAILBOX_B:
        info = {"available": mailbox_b, "checked": mailbox_b, "same_round_sent": sent_b}
        if unknown == MAILBOX_B:
            info["same_round_sent"] = None
        mailboxes[MAILBOX_B] = info
    return {
        "query_email": email,
        "checked_at": checked_at,
        "mailboxes": mailboxes,
    }


class DedupGateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="dedup_gate_"))
        self.source = self.tmp / "sent_export.json"
        write_json(self.source, {"messages": []})
        self.source_hash = sha256_file(str(self.source))
        self.ledger_path = self.tmp / "ledger.json"
        write_json(
            self.ledger_path,
            ledger_doc(source_files=[{"path": str(self.source), "sha256": self.source_hash}]),
        )
        self.ledger_hash = sha256_file(str(self.ledger_path))
        self.source_before = self.source_hash

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def sent_path(self, name="sent.json", **kwargs) -> str:
        return str(write_json(self.tmp / name, sent_doc(**kwargs)))

    def run_cli(self, *args):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        proc = subprocess.run(
            [sys.executable, "-m", "guards.dedup_gate", *args],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            env=env,
        )
        try:
            payload = json.loads(proc.stdout)
        except json.JSONDecodeError:
            payload = {"stdout": proc.stdout, "stderr": proc.stderr}
        return proc.returncode, payload

    def run_check(self, email="clean-candidate@buyer-example.com", ledger=None, sent=None, **kwargs):
        return check(
            ledger_path=str(ledger or self.ledger_path),
            sent_check_paths=[sent] if sent is not None else [self.sent_path(email=email)],
            required_mailboxes=REQUIRED,
            email=email,
            now=None,
            **kwargs,
        )

    def test_01_validate_synthetic_ledger_integrity(self):
        report = validate(str(self.ledger_path))
        self.assertTrue(report["ok"], report)
        self.assertEqual(report["records"], 1)
        self.assertEqual(report["sources_missing"], [])
        self.assertEqual(report["sources_changed_since_build"], [])
        code, payload = self.run_cli("validate", "--ledger", str(self.ledger_path))
        self.assertEqual(code, 0)
        self.assertTrue(payload["ok"])

    def test_02_upsert_on_temp_copy_does_not_touch_original(self):
        copy = self.tmp / "ledger_copy.json"
        shutil.copy2(self.ledger_path, copy)
        new = record(
            record_id="TEST-0001",
            account_name="TEST ONLY",
            recipient_email="test-only@example.invalid",
            status="needs_review",
        )
        appended = upsert(str(copy), dict(new))
        updated = upsert(str(copy), dict(new, status="draft_unsent", notes="updated"))
        stored = json.loads(copy.read_text(encoding="utf-8"))
        got = [item for item in stored["records"] if item["record_id"] == "TEST-0001"]
        self.assertEqual(appended["action"], "append")
        self.assertEqual(updated["action"], "update")
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["status"], "draft_unsent")
        self.assertEqual(sha256_file(str(self.ledger_path)), self.ledger_hash)

        code, payload = self.run_cli(
            "upsert", "--ledger", str(copy), "--record", json.dumps(new)
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["action"], "update")

    def test_03_missing_one_required_mailbox_blocks(self):
        sent = self.sent_path("missing_b.json", drop=MAILBOX_B)
        result = self.run_check(sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("missing_sent_source", result["reason_codes"])

    def test_03b_unavailable_mailbox_blocks(self):
        sent = self.sent_path("unavailable_a.json", mailbox_a=False)
        result = self.run_check(sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("missing_sent_source", result["reason_codes"])

    def test_03c_missing_sent_checks_file_blocks(self):
        result = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[],
            required_mailboxes=REQUIRED,
            email="clean-candidate@buyer-example.com",
        )
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("missing_sent_source", result["reason_codes"])
        code, payload = self.run_cli(
            "check",
            "--ledger", str(self.ledger_path),
            "--mailbox", MAILBOX_A,
            "--mailbox", MAILBOX_B,
            "--email", "clean-candidate@buyer-example.com",
        )
        self.assertEqual(code, 3)
        self.assertEqual(payload["decision"], "BLOCK")

    def test_04_missing_or_corrupt_ledger_blocks(self):
        sent = self.sent_path()
        missing = check(
            ledger_path=str(self.tmp / "no_such_ledger.json"),
            sent_check_paths=[sent],
            required_mailboxes=REQUIRED,
            email="clean-candidate@buyer-example.com",
        )
        corrupt_path = self.tmp / "corrupt.json"
        corrupt_path.write_text("{not json", encoding="utf-8")
        corrupt = check(
            ledger_path=str(corrupt_path),
            sent_check_paths=[sent],
            required_mailboxes=REQUIRED,
            email="clean-candidate@buyer-example.com",
        )
        self.assertEqual(missing["decision"], "BLOCK")
        self.assertIn("missing_ledger", missing["reason_codes"])
        self.assertEqual(corrupt["decision"], "BLOCK")
        self.assertIn("missing_ledger", corrupt["reason_codes"])

    def test_05_conflict_or_needs_review_blocks(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(status="needs_review", conflict_flag=True)],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        result = self.run_check(email="prospect@buyer-example.com")
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("conflicting_status", result["reason_codes"])

    def test_06_pending_unconfirmed_draft_needs_review(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(status="pending_unconfirmed")],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        result = self.run_check(email="prospect@buyer-example.com")
        self.assertEqual(result["decision"], "NEEDS_REVIEW")
        self.assertIn("pending_draft", result["reason_codes"])
        self.assertFalse(result["creates_card"])
        code, payload = self.run_cli(
            "check",
            "--ledger", str(self.ledger_path),
            "--sent-checks", self.sent_path(email="prospect@buyer-example.com"),
            "--mailbox", MAILBOX_A,
            "--mailbox", MAILBOX_B,
            "--email", "prospect@buyer-example.com",
        )
        self.assertEqual(code, 2)
        self.assertEqual(payload["decision"], "NEEDS_REVIEW")

    def test_07_ledger_draft_vs_sent_check_conflict_blocks(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    record_id="ISO-PEND",
                    recipient_email="iso-conflict@buyer-example.com",
                    status="draft_unsent",
                    thread_id=None,
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("iso_conflict.json", email="iso-conflict@buyer-example.com", sent_a=True)
        result = self.run_check(email="iso-conflict@buyer-example.com", sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("conflicting_status", result["reason_codes"])
        self.assertIn("duplicate_contact", result["reason_codes"])

    def test_07b_ledger_sent_vs_mailbox_not_sent_blocks(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    recipient_email="already-sent@buyer-example.com",
                    status="sent",
                    thread_id=None,
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("not_sent.json", email="already-sent@buyer-example.com")
        result = self.run_check(email="already-sent@buyer-example.com", sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("duplicate_contact", result["reason_codes"])
        self.assertIn("conflicting_status", result["reason_codes"])

    def test_08_clean_isolated_data_allows(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    record_id="ISO-CLEAN",
                    recipient_email="iso-clean@buyer-example.com",
                    status="void",
                    thread_id=None,
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("clean.json", email="iso-clean@buyer-example.com")
        result = self.run_check(email="iso-clean@buyer-example.com", sent=sent)
        self.assertEqual(result["decision"], "ALLOW")
        self.assertFalse(result["creates_card"])
        self.assertFalse(result["sends_email"])
        code, payload = self.run_cli(
            "check",
            "--ledger", str(self.ledger_path),
            "--sent-checks", sent,
            "--mailbox", MAILBOX_A,
            "--mailbox", MAILBOX_B,
            "--email", "iso-clean@buyer-example.com",
        )
        self.assertEqual(code, 0)
        self.assertEqual(payload["decision"], "ALLOW")

    def test_08b_incomplete_coverage_blocks_unknown_email(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[],
                coverage_complete=False,
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        result = self.run_check(email="never-recorded@buyer-example.com")
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("coverage_incomplete", result["reason_codes"])

    def test_09_sources_unchanged_and_missing_source_blocks(self):
        self.assertEqual(sha256_file(str(self.source)), self.source_before)
        self.assertEqual(sha256_file(str(self.ledger_path)), self.ledger_hash)
        os.remove(self.source)
        report = validate(str(self.ledger_path))
        self.assertFalse(report["ok"])
        self.assertTrue(report["sources_missing"])
        result = self.run_check()
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("source_missing", result["reason_codes"])

    def test_10_stale_sent_check_blocks(self):
        sent = self.sent_path("stale.json", checked_at="2026-01-01T00:00:00Z")
        result = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[sent],
            required_mailboxes=REQUIRED,
            email="clean-candidate@buyer-example.com",
            max_age_hours=24,
            now=dt.datetime.fromisoformat("2026-01-15T12:00:00+00:00"),
        )
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("stale_source", result["reason_codes"])

    def test_11_query_email_mismatch_blocks(self):
        sent = self.sent_path("mismatch.json", email="other@buyer-example.com")
        result = self.run_check(email="clean-candidate@buyer-example.com", sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("query_mismatch", result["reason_codes"])

    def test_12_alt_email_expansion_matches_duplicate(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    recipient_email="prospect@buyer-example.com",
                    alt_emails=["buyer@buyer-example.com"],
                    status="sent",
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("alt.json", email="buyer@buyer-example.com")
        result = self.run_check(email="buyer@buyer-example.com", sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("duplicate_contact", result["reason_codes"])
        self.assertIn("R0001", result["matched_record_ids"])

    def test_13_corporate_domain_match_blocks_sibling_address(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    recipient_email="prospect@buyer-example.com",
                    status="sent",
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("domain.json", email="other@buyer-example.com")
        result = self.run_check(email="other@buyer-example.com", sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("duplicate_contact", result["reason_codes"])

    def test_14_config_file_cli_allow(self):
        config = {
            "ledger": str(self.ledger_path),
            "sent_checks": self.sent_path("cfg_sent.json", email="iso-clean@buyer-example.com"),
            "required_mailboxes": REQUIRED,
        }
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(recipient_email="iso-clean@buyer-example.com", status="void")],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        config_path = write_json(self.tmp / "config.json", config)
        code, payload = self.run_cli(
            "check",
            "--config", str(config_path),
            "--email", "iso-clean@buyer-example.com",
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["decision"], "ALLOW")

    def test_15_unknown_same_round_sent_blocks(self):
        sent = self.sent_path("unknown.json", unknown=MAILBOX_A)
        result = self.run_check(sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("unknown_sent_status", result["reason_codes"])

    def test_16_changed_source_hash_blocks(self):
        write_json(self.source, {"messages": [{"id": "changed"}]})
        report = validate(str(self.ledger_path))
        self.assertFalse(report["ok"])
        self.assertTrue(report["sources_changed_since_build"])
        result = self.run_check()
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("source_changed", result["reason_codes"])

    def test_17_missing_query_blocks(self):
        result = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[self.sent_path()],
            required_mailboxes=REQUIRED,
        )
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("missing_query", result["reason_codes"])

    def test_18_required_draft_source_missing_blocks(self):
        result = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[self.sent_path()],
            draft_record_paths=[str(self.tmp / "missing_drafts.json")],
            required_mailboxes=REQUIRED,
            email="clean-candidate@buyer-example.com",
            require_draft_records=True,
        )
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("missing_draft_source", result["reason_codes"])

    def test_19_void_record_does_not_block(self):
        result = self.run_check(email="prospect@buyer-example.com")
        self.assertEqual(result["decision"], "ALLOW")
        self.assertIn("R0001", result["matched_record_ids"])

    def test_20_free_mail_domain_does_not_match_unrelated_address(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    recipient_email="alice@example.com",
                    status="sent",
                    thread_id=None,
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("free.json", email="bob@example.com")
        result = self.run_check(email="bob@example.com", sent=sent)
        self.assertEqual(result["decision"], "ALLOW")
        self.assertEqual(result["matched_record_ids"], [])

    def test_21_draft_records_pending_needs_review(self):
        drafts = write_json(
            self.tmp / "drafts.json",
            {"records": [record(
                record_id="D0001",
                recipient_email="draft-target@buyer-example.com",
                status="draft_unsent",
                thread_id=None,
            )]},
        )
        sent = self.sent_path("draft_sent.json", email="draft-target@buyer-example.com")
        result = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[sent],
            draft_record_paths=[str(drafts)],
            required_mailboxes=REQUIRED,
            email="draft-target@buyer-example.com",
        )
        self.assertEqual(result["decision"], "NEEDS_REVIEW")
        self.assertIn("pending_draft", result["reason_codes"])
        self.assertIn("D0001", result["matched_record_ids"])

    def test_22_bundled_example_allows_clean_prospect(self):
        code, payload = self.run_cli(
            "check",
            "--config", "examples/dedup_gate/config.json",
            "--email", "new-prospect@buyer-example.com",
            "--round", "intro",
        )
        self.assertEqual(code, 0, payload)
        self.assertEqual(payload["decision"], "ALLOW")
        self.assertFalse(payload["sends_email"])

    def test_23_conflicting_sent_check_sources_block_regardless_of_order(self):
        email = "clean-candidate@buyer-example.com"
        sent_true = self.sent_path("sent_true.json", email=email, sent_a=True)
        sent_false = self.sent_path("sent_false.json", email=email, sent_a=False)
        first = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[sent_true, sent_false],
            required_mailboxes=REQUIRED,
            email=email,
        )
        second = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[sent_false, sent_true],
            required_mailboxes=REQUIRED,
            email=email,
        )
        self.assertEqual(first["decision"], "BLOCK")
        self.assertEqual(second["decision"], "BLOCK")
        self.assertIn("conflicting_status", first["reason_codes"])
        self.assertIn("conflicting_status", second["reason_codes"])
        self.assertTrue(any("disagree" in reason for reason in first["reasons"]))
        self.assertTrue(any("disagree" in reason for reason in second["reasons"]))

    def test_24_malformed_draft_records_block(self):
        email = "clean-candidate@buyer-example.com"
        sent = self.sent_path("draft_validate.json", email=email)
        unknown = write_json(
            self.tmp / "drafts_unknown.json",
            {"records": [{"recipient_email": email, "status": "mystery"}]},
        )
        missing_status = write_json(
            self.tmp / "drafts_missing_status.json",
            {"records": [{"recipient_email": email}]},
        )
        non_object = write_json(
            self.tmp / "drafts_non_object.json",
            {"records": [None, {"recipient_email": email, "status": "void"}]},
        )
        for drafts in (unknown, missing_status, non_object):
            result = check(
                ledger_path=str(self.ledger_path),
                sent_check_paths=[sent],
                draft_record_paths=[str(drafts)],
                required_mailboxes=REQUIRED,
                email=email,
                require_draft_records=True,
            )
            self.assertEqual(result["decision"], "BLOCK", result)
            self.assertIn("invalid_draft_source", result["reason_codes"])

    def test_25_prior_round_send_does_not_conflict_with_later_round(self):
        write_json(
            self.ledger_path,
            ledger_doc(
                records=[record(
                    recipient_email="already-sent@buyer-example.com",
                    status="sent",
                    round_or_purpose="intro",
                    thread_id=None,
                )],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("later_round.json", email="already-sent@buyer-example.com")
        later = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[sent],
            required_mailboxes=REQUIRED,
            email="already-sent@buyer-example.com",
            round_or_purpose="follow-up",
        )
        same = check(
            ledger_path=str(self.ledger_path),
            sent_check_paths=[sent],
            required_mailboxes=REQUIRED,
            email="already-sent@buyer-example.com",
            round_or_purpose="intro",
        )
        self.assertEqual(later["decision"], "ALLOW", later)
        self.assertNotIn("conflicting_status", later["reason_codes"])
        self.assertEqual(same["decision"], "BLOCK")
        self.assertIn("duplicate_contact", same["reason_codes"])
        self.assertIn("conflicting_status", same["reason_codes"])

    def test_26_upsert_defaults_omitted_conflict_flag_to_false(self):
        copy = self.tmp / "ledger_copy.json"
        shutil.copy2(self.ledger_path, copy)
        new = record(
            record_id="TEST-0002",
            account_name="TEST ONLY",
            recipient_email="test-only@example.invalid",
            status="void",
        )
        new.pop("conflict_flag")
        appended = upsert(str(copy), dict(new))
        stored = json.loads(copy.read_text(encoding="utf-8"))
        got = [item for item in stored["records"] if item["record_id"] == "TEST-0002"]
        self.assertEqual(appended["action"], "append")
        self.assertEqual(len(got), 1)
        self.assertIs(got[0]["conflict_flag"], False)
        report = validate(str(copy))
        self.assertTrue(report["ok"], report)

    def test_27_non_boolean_same_round_sent_blocks(self):
        email = "clean-candidate@buyer-example.com"
        payload = sent_doc(email=email)
        payload["mailboxes"][MAILBOX_A]["same_round_sent"] = 1
        sent = str(write_json(self.tmp / "numeric_sent.json", payload))
        result = self.run_check(email=email, sent=sent)
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("unknown_sent_status", result["reason_codes"])
        self.assertNotEqual(result["decision"], "ALLOW")

    def test_28_invalid_ledger_returns_json_block_without_matching(self):
        bad = self.tmp / "invalid_records.json"
        write_json(
            bad,
            ledger_doc(
                records=[None],
                source_files=[{"path": str(self.source), "sha256": self.source_hash}],
            ),
        )
        sent = self.sent_path("invalid_ledger_sent.json")
        result = check(
            ledger_path=str(bad),
            sent_check_paths=[sent],
            required_mailboxes=REQUIRED,
            email="clean-candidate@buyer-example.com",
        )
        self.assertEqual(result["decision"], "BLOCK")
        self.assertIn("invalid_ledger", result["reason_codes"])
        self.assertEqual(result["exit_code"], 3)
        code, payload = self.run_cli(
            "check",
            "--ledger", str(bad),
            "--sent-checks", sent,
            "--mailbox", MAILBOX_A,
            "--mailbox", MAILBOX_B,
            "--email", "clean-candidate@buyer-example.com",
        )
        self.assertEqual(code, 3, payload)
        self.assertEqual(payload["decision"], "BLOCK")
        self.assertIn("invalid_ledger", payload["reason_codes"])

    def test_29_unhashable_draft_status_blocks_without_crash(self):
        email = "clean-candidate@buyer-example.com"
        sent = self.sent_path("unhashable_draft_sent.json", email=email)
        for label, status in (("list", []), ("dict", {})):
            drafts = write_json(
                self.tmp / f"drafts_status_{label}.json",
                {"records": [{"recipient_email": email, "status": status}]},
            )
            result = check(
                ledger_path=str(self.ledger_path),
                sent_check_paths=[sent],
                draft_record_paths=[str(drafts)],
                required_mailboxes=REQUIRED,
                email=email,
                require_draft_records=True,
            )
            self.assertEqual(result["decision"], "BLOCK", result)
            self.assertIn("invalid_draft_source", result["reason_codes"])
            self.assertEqual(result["exit_code"], 3)
            code, payload = self.run_cli(
                "check",
                "--ledger", str(self.ledger_path),
                "--sent-checks", sent,
                "--draft-records", str(drafts),
                "--require-draft-records",
                "--mailbox", MAILBOX_A,
                "--mailbox", MAILBOX_B,
                "--email", email,
            )
            self.assertEqual(code, 3, payload)
            self.assertEqual(payload["decision"], "BLOCK")
            self.assertIn("invalid_draft_source", payload["reason_codes"])

    def test_30_unknown_round_sent_record_still_blocks(self):
        email = "already-sent@buyer-example.com"
        sent = self.sent_path("unknown_round.json", email=email)
        for label, recorded_round in (("null", None), ("empty", ""), ("whitespace", "   ")):
            write_json(
                self.ledger_path,
                ledger_doc(
                    records=[record(
                        recipient_email=email,
                        status="sent",
                        round_or_purpose=recorded_round,
                        thread_id=None,
                    )],
                    source_files=[{"path": str(self.source), "sha256": self.source_hash}],
                ),
            )
            result = check(
                ledger_path=str(self.ledger_path),
                sent_check_paths=[sent],
                required_mailboxes=REQUIRED,
                email=email,
                round_or_purpose="intro",
            )
            self.assertEqual(result["decision"], "BLOCK", (label, result))
            self.assertIn("duplicate_contact", result["reason_codes"])
            code, payload = self.run_cli(
                "check",
                "--ledger", str(self.ledger_path),
                "--sent-checks", sent,
                "--mailbox", MAILBOX_A,
                "--mailbox", MAILBOX_B,
                "--email", email,
                "--round", "intro",
            )
            self.assertEqual(code, 3, payload)
            self.assertEqual(payload["decision"], "BLOCK")

    def test_31_non_string_ledger_status_uses_json_error_paths(self):
        email = "clean-candidate@buyer-example.com"
        sent = self.sent_path(email=email)
        for status in ([], {}):
            with self.subTest(source="ledger", status=status):
                bad = write_json(
                    self.tmp / "invalid_status.json",
                    ledger_doc(records=[record(recipient_email=email, status=status)]),
                )
                code, result = self.run_cli(
                    "check", "--ledger", str(bad), "--sent-checks", sent,
                    "--mailbox", MAILBOX_A, "--mailbox", MAILBOX_B, "--email", email,
                )
                self.assertEqual(code, 3, result)
                self.assertEqual(result["decision"], "BLOCK")
                self.assertIn("invalid_ledger", result["reason_codes"])

            with self.subTest(source="upsert", status=status):
                code, result = self.run_cli(
                    "upsert", "--ledger", str(self.ledger_path),
                    "--record", json.dumps(record(status=status)),
                )
                self.assertEqual(code, 1, result)
                self.assertFalse(result["ok"])
                self.assertEqual(sha256_file(str(self.ledger_path)), self.ledger_hash)

    def test_32_round_filter_cannot_hide_sends_with_spaces_or_case(self):
        email = "clean-candidate@buyer-example.com"
        write_json(self.ledger_path, ledger_doc(records=[record(
            recipient_email=email, status="sent", round_or_purpose="Intro",
        )]))
        for requested in (" intro ", "Intro ", "intro", "   "):
            with self.subTest(requested=requested):
                result = self.run_check(email=email, round_or_purpose=requested)
                self.assertEqual(result["decision"], "BLOCK", result)
                self.assertIn("duplicate_contact", result["reason_codes"])
                self.assertIn("conflicting_status", result["reason_codes"])
        later = self.run_check(email=email, round_or_purpose="follow-up")
        self.assertEqual(later["decision"], "ALLOW", later)


if __name__ == "__main__":
    unittest.main()
