"""Smoke tests for the guard hooks. Run: python3 -m unittest discover -s tests -v"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def run(script, payload, cwd=None, env=None):
    e = dict(os.environ)
    e.pop("GUARDS_PROTECTED_BRANCHES", None)
    if env:
        e.update(env)
    data = payload if isinstance(payload, str) else json.dumps(payload)
    return subprocess.run([sys.executable, str(SCRIPTS / script)], input=data, text=True,
                          capture_output=True, cwd=cwd, env=e)


def bash(cmd):
    return {"tool_name": "Bash", "tool_input": {"command": cmd}}


class GitRepo(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name) / "repo"
        self.repo.mkdir()
        g = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True)
        g("init", "-q", "-b", "main")
        g("-c", "user.email=test@example.com", "-c", "user.name=test", "commit", "-q", "--allow-empty", "-m", "init")

    def tearDown(self):
        self.tmp.cleanup()


class GitGuardTests(GitRepo):
    def test_push_to_main_is_denied(self):
        r = run("git_guard.py", bash("git push origin main"), cwd=self.repo)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_force_push_is_denied(self):
        r = run("git_guard.py", bash("git push --force origin feature"), cwd=self.repo)
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_push_feature_branch_is_silent(self):
        subprocess.run(["git", "-C", str(self.repo), "checkout", "-q", "-b", "feature"], check=True)
        r = run("git_guard.py", bash("git push origin feature"), cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "")

    def test_extra_protected_branch_from_env(self):
        r = run("git_guard.py", bash("git push origin release"), cwd=self.repo,
                env={"GUARDS_PROTECTED_BRANCHES": "release"})
        self.assertEqual(r.returncode, 2, r.stderr)

    def test_reset_hard_asks(self):
        r = run("git_guard.py", bash("git reset --hard"), cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"], "ask")

    def test_non_git_command_is_silent(self):
        r = run("git_guard.py", bash("ls -la"), cwd=self.repo)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


class GitHubBranchGuardTests(unittest.TestCase):
    def test_write_to_main_denied(self):
        r = run("github_branch_guard.py", {"tool_name": "mcp__github__push_files", "tool_input": {"branch": "main"}})
        self.assertEqual(r.returncode, 2)

    def test_write_to_feature_allowed(self):
        r = run("github_branch_guard.py", {"tool_name": "mcp__github__push_files", "tool_input": {"branch": "feature/x"}})
        self.assertEqual(r.returncode, 0)

    def test_unreadable_input_fails_closed(self):
        r = run("github_branch_guard.py", "not json")
        self.assertEqual(r.returncode, 2)

    def test_protected_lists_match(self):
        sys.path.insert(0, str(SCRIPTS))
        import importlib
        a = importlib.import_module("git_guard")
        b = importlib.import_module("github_branch_guard")
        self.assertEqual(a.PROTECTED_BRANCHES, b.PROTECTED_BRANCHES)


class SendGuardTests(unittest.TestCase):
    def decision(self, r):
        return json.loads(r.stdout)["hookSpecificOutput"]["permissionDecision"] if r.stdout.strip() else None

    def test_send_tool_asks(self):
        r = run("send_guard.py", {"tool_name": "mcp__gmail__send_message", "tool_input": {}})
        self.assertEqual(r.returncode, 0)
        self.assertEqual(self.decision(r), "ask")

    def test_read_tool_is_silent(self):
        r = run("send_guard.py", {"tool_name": "mcp__gmail__search_threads", "tool_input": {}})
        self.assertEqual(r.returncode, 0)
        self.assertIsNone(self.decision(r))

    def test_unreadable_input_asks(self):
        r = run("send_guard.py", "not json")
        self.assertEqual(self.decision(r), "ask")


if __name__ == "__main__":
    unittest.main()
