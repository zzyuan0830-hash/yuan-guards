#!/usr/bin/env python3
"""Claude Code PreToolUse hook: refuse GitHub-connector file writes that target a default branch.

AGENTS.md §7: do not push to the default branch; merging it is the owner's job. `git_guard.py`
covers `git push` in Bash. The GitHub connector's `push_files`, `create_or_update_file` and
`delete_file` write straight to a branch over the API, so they need the same check.
Permission rules cannot match tool parameters, which is why this is a hook.

Reads the hook JSON from stdin. Registered with a matcher for those three tool names. Exit 2
(DENY) when `tool_input.branch` is a protected branch, or cannot be read: this guard fails
closed. Silent exit 0 for other branches and for any other tool.

Registered in .claude/settings.json with `onFailure: "block"`. Tested 2026-11-19 (Claude Code
2.1.328, headless): a hook that crashed with exit 1 blocked the call with this flag and let it
through without it. Not tested separately: timeout. A missing script makes python3 exit 2,
which blocks regardless of the flag.
This script still never ends with an uncaught exception: defense in depth.

Stdlib only.
"""
from __future__ import annotations

import json
import os
import sys

# Keep equal to git_guard.PROTECTED_BRANCHES; a test enforces it.
def _protected_branches() -> set[str]:
    """Protected branches: master and main, plus any comma-separated names in
    the GUARDS_PROTECTED_BRANCHES environment variable (e.g. "release,production")."""
    extra = os.environ.get("GUARDS_PROTECTED_BRANCHES", "")
    names = {b.strip() for b in extra.split(",") if b.strip()}
    return {"master", "main"} | names


PROTECTED_BRANCHES = _protected_branches()
WRITE_TOOLS = frozenset({"push_files", "create_or_update_file", "delete_file"})
PREFIX = "refs/heads/"


def deny(reason: str) -> int:
    print(f"[github_branch_guard / AGENTS.md §7] {reason}。默认分支由项目负责人操作；"
          "请改写功能分支并开 PR。", file=sys.stderr)
    return 2


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except (json.JSONDecodeError, ValueError):
        payload = None
    if not isinstance(payload, dict):
        return deny("无法解析工具调用信息，无法判断目标分支")
    name = payload.get("tool_name")
    if not isinstance(name, str) or name.rsplit("__", 1)[-1] not in WRITE_TOOLS:
        return 0
    tool_input = payload.get("tool_input")
    branch = tool_input.get("branch") if isinstance(tool_input, dict) else None
    if not isinstance(branch, str) or not branch.strip():
        return deny(f"{name.rsplit('__', 1)[-1]} 没有可读的 branch 参数，无法判断目标分支")
    target = branch.strip()
    if target.startswith(PREFIX):
        target = target[len(PREFIX):]
    if target in PROTECTED_BRANCHES:
        return deny(f"{name.rsplit('__', 1)[-1]} 想直接写默认分支 {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
