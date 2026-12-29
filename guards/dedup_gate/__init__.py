"""Fail-closed outreach and send deduplication gate."""

from guards.dedup_gate.gate import check, load_config, upsert, validate

__all__ = ["check", "load_config", "upsert", "validate"]
