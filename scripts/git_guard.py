#!/usr/bin/env python3
"""Claude Code PreToolUse hook: mechanically enforce AGENTS.md §7 (Git).

Reads the hook JSON from stdin. For Bash calls it inspects every git command
in the command line and:

- DENY (exit 2): unreadable Bash input, push to a protected default branch, force push, push --all /
  --mirror, deleting a remote branch. AGENTS.md §7 forbids these outright.
- ASK (JSON permissionDecision): local destructive operations that §7 allows
  only with explicit authorization — branch deletion, reset --hard, clean -f,
  filter-branch / filter-repo.
- Otherwise: stay silent, so the normal permission flow applies.

Stdlib only. Approving nothing: silence never grants permission.
"""
from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass, field
import os
import re
import shlex
import subprocess
import sys


def _protected_branches() -> set[str]:
    """Protected branches: master and main, plus any comma-separated names in
    the GUARDS_PROTECTED_BRANCHES environment variable (e.g. "release,production")."""
    extra = os.environ.get("GUARDS_PROTECTED_BRANCHES", "")
    names = {b.strip() for b in extra.split(",") if b.strip()}
    return {"master", "main"} | names


PROTECTED_BRANCHES = _protected_branches()
SEPARATORS = {";", "&&", "||", "|", "&", "(", ")"}
# git global options that take a separate value argument
GIT_OPTS_WITH_VALUE = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
WRAPPERS = {"sudo", "command", "env", "nohup", "time", "exec", "xargs", "nice", "timeout",
            # shell keywords that may precede a simple command on the same line
            "if", "then", "else", "elif", "do", "while", "until", "!", "{", "}"}
# environment variables that change which repo/config git uses
GIT_ENV = re.compile(r"^GIT_(CONFIG|DIR|WORK_TREE|NAMESPACE)[A-Z0-9_]*=")
ENV_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

DENY = "deny"
ASK = "ask"


def _lex(text: str) -> list[str]:
    lexer = shlex.shlex(text, posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    return list(lexer)


def tokenize(command: str) -> list[str]:
    """Tokenize line by line so a `#` comment ends at its newline, as in a shell.

    A line whose quotes span later lines is joined with them until it parses;
    if it never parses, fall back to a crude whitespace split of that chunk.
    """
    lines = command.replace("\\\n", " ").split("\n")
    tokens: list[str] = []
    i = 0
    while i < len(lines):
        chunk, j = lines[i], i
        while True:
            try:
                tokens.extend(_lex(chunk))
                break
            except ValueError:
                if j + 1 >= len(lines):
                    tokens.extend(chunk.split())
                    break
                j += 1
                chunk += "\n" + lines[j]
        tokens.append(";")
        i = j + 1
    return tokens


REDIRECT = re.compile(r"^(\d*)(>>?|<<?<?|>&|<&|&>>?|>\|)$")


def strip_redirections(tokens: list[str]) -> list[str]:
    """Drop shell redirections (`2>&1`, `>log`, `< in`) so they are not read as git arguments."""
    out: list[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if REDIRECT.match(token):
            if out and out[-1].isdigit():
                out.pop()          # file descriptor written as a separate token: `2 >&`
            skip_next = True       # the redirection target
            continue
        out.append(token)
    return out


def split_segments(command: str) -> list[list[str]]:
    """Split a shell command line into simple-command token lists."""
    segments: list[list[str]] = [[]]
    for token in tokenize(command):
        if token in SEPARATORS or set(token) <= set(";&|()"):
            segments.append([])
        else:
            segments[-1].append(token)
    return [strip_redirections(s) for s in segments if s]


@dataclass
class GitCtx:
    """Where and how the inspected git command would run."""
    cwd: str | None = None
    work_dir: str | None = None
    overrides: list[str] = field(default_factory=list)   # `-c key=value` from the command
    opaque_config: bool = False   # --config-env / GIT_* env we cannot replay faithfully


def locate_git(tokens: list[str], cwd: str | None) -> tuple[list[str], GitCtx] | None:
    """Return (args after `git` + global options, context) or None if not git."""
    ctx = GitCtx(cwd=cwd)
    i = 0
    while i < len(tokens) and (ENV_ASSIGN.match(tokens[i]) or tokens[i] in WRAPPERS
                               or tokens[i].startswith("-") and i > 0 and tokens[i - 1] in WRAPPERS):
        if GIT_ENV.match(tokens[i]):
            ctx.opaque_config = True
        i += 1
    if i >= len(tokens) or os.path.basename(tokens[i]) != "git":
        return None
    i += 1
    while i < len(tokens) and tokens[i].startswith("-"):
        opt, _, inline = tokens[i].partition("=")
        if opt in GIT_OPTS_WITH_VALUE and not inline and i + 1 < len(tokens):
            value = tokens[i + 1]
            i += 2
        else:
            value = inline
            i += 1
        if opt == "-C":
            ctx.work_dir = os.path.join(ctx.work_dir, value) if ctx.work_dir else value
        elif opt == "-c":
            ctx.overrides.append(value)
        elif opt in {"--config-env", "--git-dir", "--work-tree", "--namespace"}:
            ctx.opaque_config = True
    return tokens[i:], ctx


def _git(ctx: GitCtx, *args: str) -> list[str] | None:
    """Run a read-only git query with the command's own -c overrides applied."""
    base = ctx.cwd or os.getcwd()
    target = os.path.join(base, ctx.work_dir) if ctx.work_dir else base
    overrides = [arg for value in ctx.overrides for arg in ("-c", value)]
    try:
        out = subprocess.run(["git", "-C", target, *overrides, *args], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.split() if out.returncode == 0 else None


def current_branch(ctx: GitCtx) -> str | None:
    out = _git(ctx, "symbolic-ref", "--quiet", "--short", "HEAD")
    return out[0] if out else None


def config(ctx: GitCtx, key: str) -> list[str]:
    return _git(ctx, "config", "--get-all", key) or []


def branch_of(ref: str) -> str:
    ref = ref.lstrip("+")
    for prefix in ("refs/heads/", "heads/"):
        if ref.startswith(prefix):
            return ref[len(prefix):]
    return ref


def protected_hit(ref: str) -> str | None:
    """Return the protected branch a destination ref (or ref pattern) covers."""
    ref = ref.lstrip("+")
    full = ref if ref.startswith("refs/") else "refs/heads/" + branch_of(ref)
    for name in sorted(PROTECTED_BRANCHES):
        if fnmatch.fnmatchcase("refs/heads/" + name, full):
            return name
    return None


def check_refspecs(specs: list[str], ctx: GitCtx) -> tuple[str, str] | None:
    for spec in specs:
        if spec == ":":
            return DENY, "禁止 matching 推送（refspec :），会推送所有同名分支"
        if spec.startswith("+"):
            return DENY, f"禁止强制推送（refspec {spec}）"
        if spec.startswith(":"):
            return DENY, f"禁止删除远端分支（refspec {spec}）"
        src, _, dst = spec.partition(":")
        target = dst or src
        if branch_of(target) in {"HEAD", "@"}:
            branch = current_branch(ctx)
            if branch is None:
                return ASK, "无法确定 HEAD 对应的分支，无法确认不会推到默认分支"
            target = branch
        hit = protected_hit(target)
        if hit:
            return DENY, f"禁止推送到默认分支 {hit}（refspec {spec}）"
    return None


def resolve_push_remote(remote: str | None, ctx: GitCtx) -> str:
    """The remote `git push` would use when none is given (pushRemote > pushDefault > remote > origin)."""
    if remote:
        return remote
    branch = current_branch(ctx)
    keys = ([f"branch.{branch}.pushRemote"] if branch else []) + ["remote.pushDefault"] \
        + ([f"branch.{branch}.remote"] if branch else [])
    for key in keys:
        values = config(ctx, key)
        if values:
            return values[-1]
    return "origin"


def check_implicit_push(remote: str | None, ctx: GitCtx) -> tuple[str, str] | None:
    """`git push [remote]` with no refspec: resolve where Git would push.

    Order per git-push(1): remote.<name>.push, then push.default.
    """
    branch = current_branch(ctx)
    if branch is None:
        return ASK, "无法确定当前分支，无法确认这次 push 不会推到默认分支"
    remote = resolve_push_remote(remote, ctx)
    push_specs = config(ctx, f"remote.{remote}.push")
    if push_specs:
        return check_refspecs(push_specs, ctx)
    if branch in PROTECTED_BRANCHES:
        return DENY, f"当前在默认分支 {branch}，不带 refspec 的 push 会推到默认分支"
    mode = (config(ctx, "push.default") or ["simple"])[-1]
    if mode not in {"simple", "current", "upstream", "tracking", "matching", "nothing"}:
        return ASK, f"未知的 push.default={mode}，无法确认推送目标"
    if mode == "matching":
        return DENY, "push.default=matching 会推送所有同名分支（含默认分支）"
    if mode in {"upstream", "tracking"}:
        merge = config(ctx, f"branch.{branch}.merge")
        hit = protected_hit(merge[-1]) if merge else None
        if hit:
            return DENY, f"push.default={mode} 且 {branch} 的上游是 {hit}，会推到默认分支"
    return None


# Allowlist: only these push options pass silently; anything else (incl. abbreviations,
# options with values such as -o / --repo) asks. Dangerous long options are matched by
# prefix too, because Git accepts unambiguous abbreviations (`--mir` == `--mirror`).
SAFE_PUSH_LONG = {"--set-upstream", "--dry-run", "--verbose", "--quiet", "--progress", "--porcelain", "--no-progress"}
SAFE_PUSH_SHORT = set("unvq")
DANGEROUS_LONG = {
    "--force": "禁止强制推送", "--force-with-lease": "禁止强制推送", "--force-if-includes": "禁止强制推送",
    "--mirror": "禁止镜像推送全部引用", "--all": "禁止批量推送全部分支", "--branches": "禁止批量推送全部分支",
    "--delete": "禁止删除远端分支", "--prune": "禁止删除远端分支",
}
# config keys that change where a push goes; overriding them inline makes the target unverifiable
ROUTING_KEY_PREFIXES = ("remote.", "push.", "branch.", "url.", "alias.")


def check_push(args: list[str], ctx: GitCtx) -> tuple[str, str] | None:
    positional: list[str] = []
    unknown: list[str] = []
    after_dashdash = False
    for arg in args:
        if after_dashdash or not arg.startswith("-") or arg == "-":
            positional.append(arg)
            continue
        if arg == "--":
            after_dashdash = True
            continue
        if arg.startswith("--"):
            name = arg.split("=", 1)[0]
            if name in SAFE_PUSH_LONG:
                continue
            if len(name) > 4 and "--no-verify".startswith(name):
                return DENY, f"禁止跳过 pre-push 检查（{arg}）"
            hits = [opt for opt in DANGEROUS_LONG if len(name) > 3 and opt.startswith(name)]
            if hits:
                return DENY, f"{DANGEROUS_LONG[hits[0]]}（{arg}）"
            unknown.append(arg)
            continue
        flags = arg[1:]
        if "f" in flags:
            return DENY, f"禁止强制推送（{arg}）"
        if "d" in flags:
            return DENY, f"禁止删除远端分支（{arg}）"
        if not set(flags) <= SAFE_PUSH_SHORT:
            unknown.append(arg)
    remote = positional[0] if positional else None
    refspecs = positional[1:]

    verdict = check_implicit_push(remote, ctx) if not refspecs else check_refspecs(refspecs, ctx)
    if verdict and verdict[0] == DENY:
        return verdict
    mirror_remote = resolve_push_remote(remote, ctx)
    if (config(ctx, f"remote.{mirror_remote}.mirror") or ["false"])[-1].lower() in {"true", "yes", "on", "1"}:
        return DENY, f"remote.{mirror_remote}.mirror 已开启，这次 push 会镜像全部引用（含默认分支）"
    if refspecs and remote and any(":" not in spec for spec in refspecs):
        mapped = check_refspecs(config(ctx, f"remote.{remote}.push"), ctx)
        if mapped and mapped[0] == DENY:
            return ASK, f"remote.{remote}.push 可能把这次推送映射到默认分支：{mapped[1]}"
    if verdict:
        return verdict
    if unknown:
        return ASK, f"推送参数含无法确认含义的选项（{' '.join(unknown)}），无法确认推送目标"
    if any(o.split("=", 1)[0].startswith(ROUTING_KEY_PREFIXES) for o in ctx.overrides):
        return ASK, "命令用 -c 临时改了推送相关配置，无法确认推送目标"
    return None


# Builtins cannot be shadowed by aliases, so only other names need an alias lookup.
BUILTINS = {"add", "am", "apply", "bisect", "blame", "branch", "checkout", "cherry-pick", "clean", "clone",
            "commit", "config", "describe", "diff", "fetch", "filter-branch", "grep", "init", "log", "ls-files",
            "ls-remote", "merge", "mv", "pull", "push", "rebase", "remote", "reset", "restore", "rev-list",
            "rev-parse", "revert", "rm", "show", "stash", "status", "switch", "symbolic-ref", "tag", "worktree"}


def clean_is_dry_run(args: list[str]) -> bool:
    """Effective dry-run state of `git clean`: the last -n / --dry-run / --no-dry-run wins."""
    dry = False
    for arg in args:
        if arg == "--":
            break
        if arg == "--dry-run":
            dry = True
        elif arg == "--no-dry-run":
            dry = False
        elif arg.startswith("-") and not arg.startswith("--") and "n" in arg[1:]:
            dry = True
    return dry


def check_git(args: list[str], ctx: GitCtx, depth: int = 0) -> tuple[str, str] | None:
    if any(o.split("=", 1)[0].lower() == "core.hookspath" for o in ctx.overrides):
        return DENY, "禁止用 -c core.hooksPath 绕过 pre-push 检查"
    if not args:
        return None
    sub, rest = args[0], args[1:]
    if sub == "config" and any(a.lower() == "core.hookspath" for a in rest):
        if rest[-2:] != ["core.hooksPath", ".githooks"] and not any(a in {"--get", "--get-all", "--list", "-l"} for a in rest):
            return ASK, "修改 core.hooksPath 会关闭 pre-push 检查，需要项目负责人明确授权"
    if sub not in BUILTINS and not sub.startswith("-"):
        alias = _git(ctx, "config", "--get", f"alias.{sub}")
        if alias:
            value = " ".join(alias)
            if value.startswith("!"):
                if depth >= 5:
                    return UNPARSED
                return evaluate(" ".join([value[1:], *map(shlex.quote, rest)]), ctx.cwd, depth + 1)
            if depth >= 5:
                return UNPARSED
            expanded = locate_git(["git", *shlex.split(value), *rest], ctx.cwd)
            if expanded is None:
                return UNPARSED
            inner_args, inner_ctx = expanded
            inner_ctx.work_dir = ctx.work_dir
            inner_ctx.overrides = ctx.overrides + inner_ctx.overrides
            inner_ctx.opaque_config = ctx.opaque_config or inner_ctx.opaque_config
            return check_git(inner_args, inner_ctx, depth + 1)
    if sub == "push":
        verdict = check_push(rest, ctx)
        if verdict is None and ctx.opaque_config:
            return ASK, "命令通过 --config-env / --git-dir / GIT_* 环境变量改变了 Git 配置，无法确认推送目标"
        return verdict
    if sub == "branch" and any(a in {"-D", "-d", "--delete"} or (a.startswith("-") and not a.startswith("--") and ("d" in a[1:] or "D" in a[1:])) for a in rest):
        return ASK, "删除分支需要项目负责人明确授权"
    if sub == "reset" and "--hard" in rest:
        return ASK, "git reset --hard 会丢弃未提交改动，需要项目负责人明确授权"
    if sub == "clean" and not clean_is_dry_run(rest):
        return ASK, "git clean 会删除未跟踪文件（clean.requireForce=false 时不需要 -f），需要项目负责人明确授权"
    if sub in {"filter-branch", "filter-repo"}:
        return ASK, f"git {sub} 会改写历史，需要项目负责人明确授权"
    if sub == "add" and bulk_add(rest):
        return ASK, "批量暂存可能带入不属于本任务的文件；按 AGENTS.md §7 逐个列出任务文件再 git add"
    if sub == "commit" and commit_all(rest):
        return ASK, "git commit -a 会提交所有已跟踪改动；按 AGENTS.md §7 先精确暂存任务文件再提交"
    return None


BULK_PATHSPECS = {".", "./", ":/", ":(top)", "*"}


def bulk_add(args: list[str]) -> bool:
    """True for `git add` forms that stage beyond named task files."""
    options_done = False
    for arg in args:
        if not options_done and arg == "--":
            options_done = True
            continue
        if not options_done and arg.startswith("--"):
            if arg.split("=", 1)[0] in {"--all", "--no-ignore-removal", "--update"}:
                return True
            continue
        if not options_done and arg.startswith("-") and len(arg) > 1:
            if "A" in arg[1:] or "u" in arg[1:]:
                return True
            continue
        if arg in BULK_PATHSPECS:
            return True
    return False


def commit_all(args: list[str]) -> bool:
    """True for `git commit -a/--all`, including combined short flags such as -am."""
    for arg in args:
        if arg == "--":
            return False
        if arg.startswith("--"):
            if arg == "--all":
                return True
            continue
        if arg.startswith("-") and len(arg) > 1:
            for ch in arg[1:]:
                if ch == "a":
                    return True
                if ch in "mFcCt":   # these take a value; the rest of the token is that value
                    break
    return False


SHELLS = {"bash", "sh", "zsh", "dash", "ksh", "su"}
INERT = {"echo", "printf", "grep", "rg", "ag"}
PUSH_TEXT = re.compile(r"\bgit\b[^;&|]*\bpush\b")
def substitutions(text: str) -> list[str]:
    """Bodies of $(...) and `...` that the shell would execute: skip single quotes, escapes, comments."""
    found: list[str] = []
    i, n, double = 0, len(text), False
    while i < n:
        c = text[i]
        if c == "\\":
            i += 2
            continue
        if c == "'" and not double:
            end = text.find("'", i + 1)
            i = n if end < 0 else end + 1
            continue
        if c == '"':
            double = not double
        elif c == "#" and not double and (i == 0 or text[i - 1] in " \t\n;&|("):
            end = text.find("\n", i)
            i = n if end < 0 else end
            continue
        elif text.startswith("$(", i):
            depth, j = 1, i + 2
            while j < n and depth:
                depth += {"(": 1, ")": -1}.get(text[j], 0)
                j += 1
            found.append(text[i + 2:j - 1] if depth == 0 else text[i + 2:])
            i = j
            continue
        elif c == "`":
            end = text.find("`", i + 1)
            found.append(text[i + 1:] if end < 0 else text[i + 1:end])
            i = n if end < 0 else end + 1
            continue
        i += 1
    return found
UNPARSED = (ASK, "命令里有 git push，但写法无法可靠解析（嵌套 shell、函数、别名等），无法确认不会推到默认分支")


def nested_commands(tokens: list[str]) -> list[str]:
    """Command strings a shell would evaluate: `bash -c '...'`, `bash -lc '...'`, `eval ...`."""
    nested = []
    for i, token in enumerate(tokens):
        name = os.path.basename(token)
        if name in SHELLS:
            for j in range(i + 1, len(tokens)):
                flag = tokens[j]
                if flag.startswith("-") and not flag.startswith("--") and "c" in flag[1:]:
                    if j + 1 < len(tokens):
                        nested.append(tokens[j + 1])
                    break
                if not flag.startswith("-"):
                    break
        elif name == "eval":
            nested.append(" ".join(tokens[i + 1:]))
    return nested


def mentions_push(tokens: list[str]) -> bool:
    """A `git ... push` appears either as separate tokens or inside a quoted payload."""
    for i, token in enumerate(tokens):
        if os.path.basename(token) == "git" and "push" in tokens[i + 1:]:
            return True
    return any(PUSH_TEXT.search(token) for token in tokens[1:])


def evaluate(command: str, cwd: str | None = None, depth: int = 0) -> tuple[str, str] | None:
    """Return the strictest (decision, reason) across all git commands, or None.

    Fail closed: a `git ... push` that the parser cannot positively verify asks.
    """
    verdict = None
    if depth < 3:   # substitutions run first, however the outer text tokenizes
        for body in substitutions(command):
            inner = evaluate(body, cwd, depth + 1)
            if inner and inner[0] == DENY:
                return inner
            verdict = verdict or inner
    for tokens in split_segments(command):
        results = []
        located = locate_git(tokens, cwd)
        if located is not None:
            results.append(check_git(located[0], located[1]))
        nested = nested_commands(tokens)
        for inner in nested:
            results.append(evaluate(inner, cwd, depth + 1) if depth < 3 else UNPARSED)
        if located is None and not nested and mentions_push(tokens) and tokens[0] not in INERT:
            results.append(UNPARSED)
        for result in results:
            if result and result[0] == DENY:
                return result
            verdict = verdict or result
    return verdict


def invalid_input() -> int:
    print("[git_guard] Cannot read Bash hook input. 无法核对命令，已拦截。", file=sys.stderr)
    return 2


def main() -> int:
    try:
        payload = json.load(sys.stdin)
    except ValueError:
        return invalid_input()
    name = payload.get("tool_name") if isinstance(payload, dict) else None
    if not isinstance(name, str) or not name or name != name.strip() or "\0" in name:
        return invalid_input()
    if name != "Bash":
        return 0
    tool_input = payload.get("tool_input")
    command = tool_input.get("command") if isinstance(tool_input, dict) else None
    if not isinstance(command, str) or not command.strip() or "\0" in command:
        return invalid_input()
    cwd = payload.get("cwd")
    if cwd is not None and (not isinstance(cwd, str) or not cwd.strip() or "\0" in cwd):
        return invalid_input()
    result = evaluate(command, cwd)
    if result is None:
        return 0
    decision, reason = result
    reason = f"[git_guard / AGENTS.md §7] {reason}"
    if decision == DENY:
        print(reason + "。如确有需要，由项目负责人本人操作。", file=sys.stderr)
        return 2
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": "ask",
        "permissionDecisionReason": reason,
    }}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
