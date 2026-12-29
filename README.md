# Agent Guards

Small, dependency-free safety tools for agent workflows:

- Claude Code hooks that stop pushes to protected branches, force-pushes, remote branch deletion, GitHub-connector writes to protected branches, and pull-request merges, and that ask before recognized MCP messaging tools send a message.
- A fail-closed outreach/send **dedup gate** that blocks an outbound send when a required ledger, mailbox, or draft source is missing, stale, or in conflict.

**中文：** 一组不依赖第三方库的守卫：Claude Code hook 负责分支与发送前询问；`dedup_gate` 在台账、邮箱或草稿来源缺失、过期或冲突时拒绝猜测并拦截发出。

## Dedup gate

If any required source is missing, stale, or has conflicting status, the gate returns `BLOCK` or `NEEDS_REVIEW`. It never guesses that a contact is safe to mail.

```bash
python3 -m guards.dedup_gate check \
  --config examples/dedup_gate/config.json \
  --email new-prospect@buyer-example.com \
  --round intro
```

See [docs/dedup_gate.md](docs/dedup_gate.md) for the ledger format, verdicts, exit codes, and a 1-minute synthetic example.

## Claude Code guards

| Guard | Trigger | Effect |
|---|---|---|
| `scripts/git_guard.py` | Bash | Denies pushes to `master` / `main` (add more with `GUARDS_PROTECTED_BRANCHES`), force-pushes, `--all` / `--mirror`, and remote branch deletion. Local branch deletion, `reset --hard`, `clean`, and history rewrites ask first. |
| `scripts/github_branch_guard.py` | GitHub connector `push_files` / `create_or_update_file` / `delete_file` | Denies writes to a protected branch, and also denies when the target branch cannot be read (fail closed). |
| `scripts/send_guard.py` | All MCP tools | Returns `ask` when the tool name is a send action such as `send_message`, `reply`, or `forward`. Unreadable input also asks. |
| Merge blocker in `hooks/hooks.json` | `merge_pull_request` / `enable_pr_auto_merge` | Denies the call. A human merges. |

All scripts use only the Python standard library and need `python3`. A silent hook means “defer to the normal permission flow”, not “authorized”.

## Install as a plugin

Add this marketplace and install the plugin. Use one method only, so the hooks are not registered twice.

```bash
claude plugin marketplace add zzyuan0830-hash/yuan-guards
claude plugin install agent-guards@agent-guards
claude plugin list
```

The repository name is `yuan-guards`. The marketplace and plugin names are `agent-guards`. After install, open a new Claude Code session and check the PreToolUse list with `/hooks`.

## Install as project hooks

1. Copy the three Python scripts in `scripts/` to the target project's `.claude/hooks/`.
2. Merge the four `hooks.PreToolUse` rules from the [example config](examples/settings.local-hooks.json) into the target project's `.claude/settings.json`, keeping any existing rules. For a machine-local install, `.claude/settings.local.json` is also fine.
3. Open a new Claude Code session and confirm all four rules loaded. Older copies of the example omitted the merge and auto-merge blockers; add the last rule if you installed from that copy.

Project and plugin configs both depend on Claude Code loading the hooks. In Orca, Codex, Antigravity, and Grok do not inherit these Claude Code hooks automatically.

## Configuration

- `GUARDS_PROTECTED_BRANCHES`: comma-separated extra protected branches, for example `release,production`. `master` and `main` are always protected.
- Send-tool names live in `SEND_TOOLS` in `scripts/send_guard.py`. Add only names you have seen in a real tool listing.
- Dedup gate paths and mailbox names come from CLI flags or a JSON config file. See [docs/dedup_gate.md](docs/dedup_gate.md).

## Tests

From the repository root:

```bash
python3 -m unittest discover -s tests -v
```

The suite uses simulated hook input, temporary Git repositories, and synthetic dedup fixtures. It does not push code, send messages, or read a live mailbox.

If the Claude Code CLI is available, `claude plugin validate .` checks the plugin manifest. After the manifest validates, still confirm in a real session that the hooks loaded.

## Out of scope

- `gh pr merge` on the command line is not intercepted by the plugin. Deny it in each project's `settings.json` if needed.
- The guards are mechanical checks. They do not replace code review and cannot recognize every bypass.
- Whether a cloud or other runtime loads plugin hooks must be verified separately.
- The dedup gate does not query a live mailbox. Callers must supply current sent-check and draft-record files.

## License

MIT. See [LICENSE](LICENSE).
