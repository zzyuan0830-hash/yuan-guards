#!/usr/bin/env python3
"""Claude Code PreToolUse hook: ask before MCP tools that send a message to someone outside.

AGENTS.md §6: sending messages needs the owner's explicit authorization for that action.
Reads the hook JSON from stdin. If the tool is an MCP tool whose name (the part after the
last `__`) is in SEND_TOOLS, prints an `ask` decision and exits 0. Otherwise stays silent,
so the normal permission flow applies (silence never grants permission).

Matching is on the tool-name suffix because the server segment of `mcp__<server>__<tool>`
differs between sessions: a bare name, a random id, or a `claude_ai_` prefix.

Registered in .claude/settings.json with `onFailure: "block"`. Tested 2026-11-19 (Claude Code
2.1.328, headless): a hook that crashed with exit 1 blocked the call with this flag and let it
through without it. Not tested separately: timeout. A missing script makes python3 exit 2,
which blocks regardless of the flag.
This script still never ends with an uncaught exception: defense in depth.

Stdlib only.
"""
from __future__ import annotations

import json
import sys

# Exact tool-name suffixes that send a message out. Single source of truth: add the suffix
# here (and a case in governance/tests/test_send_guard_hook.py) when a connector gains a
# sending tool. Only names seen in a real tool listing belong here; unverified ones do not.
SEND_TOOLS = frozenset({
    "send_message", "reply", "forward",                       # Gmail
    "apollo_emailer_messages_send_now",                       # Apollo.io
    "send_one_off_message", "immediate_outreach_create",      # MyChatBot
})


def ask(reason: str) -> int:
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": f"[send_guard / AGENTS.md §6] {reason}",
    }}))
    return 0


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        # The matcher already routed an MCP call here; input we cannot read means we cannot
        # tell whether it sends, so ask rather than guess.
        return ask("无法解析工具调用信息，无法判断是否会对外发送；请项目负责人确认后再执行。")
    name = payload.get("tool_name")
    if not isinstance(name, str) or not name.startswith("mcp__"):
        return 0
    tool = name.rsplit("__", 1)[-1]
    if tool not in SEND_TOOLS:
        return 0
    return ask(f"工具 {tool} 会向外部发送消息；发送前需项目负责人对这一次明确授权。")


if __name__ == "__main__":
    sys.exit(main())
