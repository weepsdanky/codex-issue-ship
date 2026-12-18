"""Exercise real Git merges and version history with a disposable clone and simulated Docker."""

import subprocess
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import call, patch

import deploy as d


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.repo = self.root / "upstream"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test")
        self.base = self.commit("start")
        src = self.root / "source"
        self.git("clone", "--quiet", "--depth=1", self.repo.as_uri(), str(src))
        state = self.root / "state"
        state.mkdir()
        stack.enter_context(patch.multiple(d, HOME=self.root, SRC=src, STATE=state, BOOT=self.base))
        stack.enter_context(
            patch.object(d, "run", lambda *args: subprocess.check_output(args, cwd=self.root, text=True))
        )
        for key in ("ensure_engine", "healthy", "stage", "start", "cleanup", "backup"):
            setattr(self, key, stack.enter_context(patch.object(d, key)))
        self.gate = stack.enter_context(patch("local_ci.gate"))
        self.healthy.return_value = (True, "not_started")
        stack.enter_context(patch.object(d.shutil, "disk_usage")).return_value.free = 20 * 1024**3
        d.main()
        self.start.reset_mock()

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args],
            cwd=self.repo,
            text=True,
        ).strip()

    def commit(self, title):
        self.git("commit", "-q", "--allow-empty", "-m", title)
        return self.git("rev-parse", "HEAD")

    def test_merges_and_duplicate_polls(self):
        self.git("switch", "-qc", "codex/feature")
        self.commit("part 1")
        self.commit("part 2")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-q", "-m", "first PR", "codex/feature")
        first = self.git("rev-parse", "HEAD")
        second = self.commit("second PR (squashed)")
        d.main()
        d.main()
        self.assertEqual(self.start.call_args_list, [call(first), call(second)])
        self.assertEqual(
            [r["version"] for r in d.read("history.json")], ["mini-v0.1.1", "mini-v0.1.2", "mini-v0.1.3"]
        )
        self.assertEqual(d.git("rev-parse", "mini-v0.1.3"), second)

    def test_failure_then_retry(self):
        new = self.commit("updated")
        self.start.side_effect = [RuntimeError("health check failed"), None, None]
        with self.assertRaises(RuntimeError):
            d.main()
        self.assertEqual(d.read("deploy.json")["phase"], "error")
        self.assertEqual(self.start.call_args_list, [call(new), call(self.base)])
        self.assertEqual(len(d.read("history.json")), 1)
        d.main()
        self.assertEqual(d.read("history.json")[-1]["version"], "mini-v0.1.2")

    def test_ci_failure_blocks_promotion(self):
        self.commit("broken")
        self.gate.side_effect = RuntimeError("regression failed")
        with self.assertRaises(RuntimeError):
            d.main()
        self.start.assert_not_called()
        self.assertEqual(len(d.read("history.json")), 1)

    def test_component_selection(self):
        for path, want in [
            ("web/main.ts", {"web"}),
            ("dify-agent/src/test.py", {"api", "agent-backend"}),
            ("skills/difyctl/file", {"api", "agent-local-sandbox"}),
            ("scripts/check.py", set()),
        ]:
            self.assertEqual({k for k in d.BUILD if d.impacted(k, [path])}, want)
