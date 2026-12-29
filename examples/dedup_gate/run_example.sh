#!/usr/bin/env bash
# One-minute synthetic demo. Run from the repository root.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$ROOT"

echo "== validate =="
python3 -m guards.dedup_gate validate --ledger examples/dedup_gate/ledger.json

echo
echo "== check clean prospect (ALLOW) =="
python3 -m guards.dedup_gate check \
  --config examples/dedup_gate/config.json \
  --email new-prospect@buyer-example.com \
  --round intro
