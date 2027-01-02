# yuan-guards · Agent Guards

Small, dependency-free safety tools for agent workflows:

- Claude Code hooks that stop pushes to protected branches, force-pushes, remote branch deletion, GitHub-connector writes to protected branches, and pull-request merges, and that ask before recognized MCP messaging tools send a message.
- A fail-closed outreach/send **dedup gate** that blocks an outbound send when a required ledger, mailbox, or draft source is missing, stale, or in conflict.

**中文：** 一组不依赖第三方库的守卫：Claude Code hook 负责分支与发送前询问；`dedup_gate` 在台账、邮箱或草稿来源缺失、过期或冲突时拒绝猜测并拦截发出。

## Try branch protection in one minute · 一分钟试用

From the repository root on macOS or Linux, use Git 2.28+ and Python 3.12 (also tested with 3.9).
The demo needs no Claude account, plugin installation or Git remote.
It passes **simulated** pushes to the hook in temporary repositories.

```bash
python3 -m unittest discover -s tests -p test_guards.py -k test_push_ -v
```

| Simulated destination | Expected result | Meaning |
|---|---|---|
| `origin main` | `test_push_to_main_is_denied ... ok` | Exit 2 blocks the push. |
| `origin feature` | `test_push_feature_branch_is_silent ... ok` | Silent exit 0 leaves the decision to the host. |

在项目根目录运行上面一行，看到两项 `ok` 即通过。测试只在临时目录模拟推送，不创建提交、不联网。主分支会被拦截，功能分支仍按原审批流程处理。试用无需安装，关闭终端即可。接入时只选下方一种方式。仅凭自测通过，还不能确认 Claude Code 已加载规则。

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

All scripts use only the Python standard library and need `python3`. The Bash hook exits with code 2 for malformed JSON, a missing tool name, a missing or invalid command, or an invalid `cwd` field. A silent hook leaves the decision to the normal permission flow.

## Install as a plugin

Add this marketplace and install the plugin. Use one method only, so the hooks are not registered twice.

```bash
claude plugin marketplace add zzyuan0830-hash/yuan-guards
claude plugin install agent-guards@agent-guards
claude plugin list
```

The repository name is `yuan-guards`. The marketplace and plugin names are `agent-guards`. Open a new Claude Code session and check `/hooks` for four PreToolUse rules matching the table above. If they are missing, pause before using the guards.

To undo this user-scope install, uninstall the plugin first. Run the second line only if you added the marketplace for this trial. Open a new session and check `/hooks` again.

```bash
claude plugin uninstall agent-guards@agent-guards --scope user --keep-data
claude plugin marketplace remove agent-guards --scope user
```

插件方式安装后，在新会话用 `/hooks` 核对四条规则。卸载时先移除插件并保留数据。仅当插件市场是为本次试用新增的，才运行第二行。

## Install as project hooks

1. Back up the project's Claude settings. Copy the three Python scripts in `scripts/` to the target project's `.claude/hooks/` without overwriting existing files.
2. Merge the four `hooks.PreToolUse` rules from the [example config](examples/settings.local-hooks.json) into the target project's `.claude/settings.json`, keeping any existing rules. For a machine-local install, `.claude/settings.local.json` is also fine.
3. Open a new Claude Code session and confirm all four rules loaded. Older copies of the example omitted the merge and auto-merge blockers; add the last rule if you installed from that copy.

To undo a project install, remove only the four rules you added and the scripts you copied. Keep other hooks and settings. Verify the result in a new session.

项目方式请先备份配置。撤销时只删除本次新增的四条规则和脚本，保留其他配置。Orca 中的 Codex、Antigravity 和 Grok 不会自动继承 Claude Code 的规则。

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
