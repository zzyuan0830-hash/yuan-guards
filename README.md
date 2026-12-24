# Agent Guards · Claude Code 守卫插件

**English:** Small, dependency-free Claude Code hooks that stop an AI agent from pushing to protected branches, force-pushing, deleting remote branches, writing to protected branches through the GitHub connector, or merging pull requests, and that ask the owner before any MCP tool sends a message.

**中文：** 一组不依赖第三方库的 Claude Code hook：阻止 AI 推送到受保护分支、强制推送、删除远端分支、通过 GitHub 连接器直接写受保护分支、合并 PR；任何会对外发送消息的 MCP 工具，执行前都先询问项目负责人。

## 守卫

| 守卫 | 触发 | 作用 |
|---|---|---|
| `scripts/git_guard.py` | Bash | 拒绝推送到 `master` / `main`（可用 `GUARDS_PROTECTED_BRANCHES` 追加）、强推、`--all` / `--mirror`、删除远端分支；删除本地分支、`reset --hard`、`clean`、改写历史等操作改为询问 |
| `scripts/github_branch_guard.py` | GitHub 连接器 `push_files` / `create_or_update_file` / `delete_file` | 目标分支受保护或无法判断时拒绝（失败即拦截） |
| `scripts/send_guard.py` | 所有 MCP 工具 | 工具名属于发送类（如 `send_message`、`reply`、`forward`）时返回 `ask`；无法解析输入时也询问 |
| `hooks/hooks.json` 中的合并拦截 | `merge_pull_request` / `enable_pr_auto_merge` | 直接拒绝，合并由人来做 |

所有脚本只用 Python 标准库，需要 `python3`。hook 保持沉默只表示交给正常权限流程，不表示授权。

## 安装（作为插件）

把本仓库作为一个 Claude Code 插件市场添加（将 `<owner>` 换成实际仓库所有者）：

```bash
claude plugin marketplace add <owner>/<repo-name>
claude plugin install agent-guards@agent-guards
claude plugin list
```

如果仓库名与插件市场名不同，以 `.claude-plugin/marketplace.json` 中的 `name` 为准。

## 安装（作为项目 hook）

不使用插件时，把 `scripts/` 下三个脚本复制到项目的 `.claude/hooks/`，并参考 [examples/settings.local-hooks.json](examples/settings.local-hooks.json) 写入 `.claude/settings.json`。

## 配置

- `GUARDS_PROTECTED_BRANCHES`：逗号分隔的额外受保护分支，例如 `release,production`。`master` 和 `main` 始终受保护。
- 发送类工具列表在 `scripts/send_guard.py` 的 `SEND_TOOLS` 中。只加入你在真实工具列表里见过的名称。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

## 不覆盖的部分

- 命令行里的 `gh pr merge` 不在插件拦截范围内，需要在各项目 `settings.json` 中用 deny 规则处理。
- 守卫是机械检查，不替代代码审查，也不能识别所有绕过写法。
- 云端或其他运行环境是否加载插件 hook，需要分别验证。

## License

MIT，见 [LICENSE](LICENSE)。
