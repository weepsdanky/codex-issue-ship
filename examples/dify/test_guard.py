import datetime as dt
import os
import subprocess as sp
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, call, patch

import ci_report
import deploy as d
import guest_guard as g
import nightly
import prci


class GuardTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        for obj, key in [(d, "HOME"), (d, "STATE"), (g, "HOME")]:
            mock = patch.object(obj, key, self.root)
            mock.start()
            self.addCleanup(mock.stop)
        (self.root / "ci.env").touch()

    def test_non_ci_host_refuses_even_pr_cleanup(self):
        with (
            patch.object(g.socket, "gethostname", return_value="mac-mini"),
            patch.object(g, "docker") as docker,
        ):
            with self.assertRaises(RuntimeError):
                g.main("pr")
            docker.assert_not_called()

    def test_cleanup_scopes(self):
        rows = [
            "db true||mysql|",
            "e2e |dify-ci-e2e|plugin|",
            "live |difyship|db|",
            "pr ||pr-ci-123|true",
            "unknown ||pr-ci-25|",
        ]
        with patch.object(g, "docker", return_value=rows) as docker:
            g.reclaim("container")
            docker.assert_called_with("container", "rm", "-fv", "db", "e2e")
            g.reclaim("container", pr=True)
            docker.assert_called_with("container", "rm", "-fv", "pr")

    def test_cleanup_preserves_dependencies_and_build_until_finish(self):
        work = self.root / "work"
        for name in (
            "web/.next",
            "node_modules",
            "packages/dify-ui/.vitest-browser/traces",
            "docker/volumes/sandbox/conf",
        ):
            (work / name).mkdir(parents=True)
        with (
            patch.object(g, "reclaim"),
            patch.object(g, "free", return_value=8 * g.GIB),
            patch.object(g.os, "sync", create=True),
            patch.object(g.sp, "run") as run,
        ):
            g.cleanup()
            self.assertTrue((work / "web/.next").is_dir())
            self.assertFalse((work / "packages/dify-ui/.vitest-browser/traces").exists())
            g.cleanup(final=True)
            self.assertFalse((work / "web/.next").exists())
            self.assertTrue((work / "node_modules").exists())
            self.assertNotIn(work / "docker/volumes", [c.args[0][-1] for c in run.call_args_list])
            self.assertIn(work / "docker/volumes/db/data", [c.args[0][-1] for c in run.call_args_list])
            (work / "web/escape").symlink_to(self.root)
            with self.assertRaises(ValueError):
                g.remove(work / "web/escape/ci.env")
            self.assertTrue((self.root / "ci.env").exists())

    def test_stop_before_full(self):
        with patch.object(g.sp, "Popen") as popen, patch.object(g, "free", return_value=g.GIB):
            child = popen.return_value.__enter__.return_value
            child.wait.side_effect = [sp.TimeoutExpired("ci", 2), -15]
            child.poll.return_value = None
            self.assertEqual(g.run("90", ["tools"]), g.PRESSURE)
            child.terminate.assert_called_once()

    def test_timeout_and_failure_cleanup(self):
        with (
            patch.object(g.socket, "gethostname", return_value="lima-dify-ci"),
            patch.dict(os.environ, DOCKER_HOST=""),
            patch.object(g, "docker", return_value=["default"]),
            patch.object(g, "free", return_value=8 * g.GIB),
            patch.object(g, "cleanup") as clean,
            patch.object(g, "run", side_effect=[124, 1, 0, OSError()]),
        ):
            for code in (124, 1, 0):
                self.assertEqual(g.main("run", "3", "tools"), code)
            with self.assertRaises(OSError):
                g.main("run", "3", "tools")
            self.assertEqual(clean.call_count, 4)

    def test_full_disk_fails_closed_before_job(self):
        with (
            patch.object(g.socket, "gethostname", return_value="lima-dify-ci"),
            patch.dict(os.environ, DOCKER_HOST=""),
            patch.object(g, "docker", return_value=["default"]),
            patch.object(g, "free", return_value=3 * g.GIB),
            patch.object(g, "cleanup") as clean,
            patch.object(g, "run") as run,
        ):
            self.assertEqual(g.main("run", "3", "tools"), g.PRESSURE)
            clean.assert_called_once()
            run.assert_not_called()

    def test_nightly_interrupted_not_code_failure(self):
        with (
            patch.object(nightly, "boot"),
            patch.object(nightly, "guard", side_effect=[8.2, 7.9]) as guard,
            patch.object(nightly, "prepare"),
            patch.object(nightly, "execute", side_effect=nightly.WorkerError("guest-disk")),
            patch.object(nightly.shutil, "disk_usage", return_value=MagicMock(free=20 * g.GIB)),
            patch.object(d, "git", return_value="a" * 40),
        ):
            with self.assertRaises(nightly.WorkerError):
                nightly.main(manual=True)
            self.assertEqual(guard.call_args_list, [call("start"), call("finish")])
            row = d.read("nightly.json")
            self.assertEqual(row["jobs"]["tools"]["status"], "interrupted")
            self.assertEqual(row["phase"], "error")
            start = dt.datetime.fromisoformat(row["started"])
            report = "\n".join(ci_report.lines(start, start + dt.timedelta(hours=1)))
            self.assertIn("guest-disk", report)
            self.assertIn("7.9 GiB", report)

    def test_pr_reclaims_after_failure_and_retries_infrastructure_error(self):
        with (
            patch.object(nightly, "boot"),
            patch.object(nightly, "guard") as guard,
            patch.object(nightly, "run_incremental", side_effect=RuntimeError()),
        ):
            with self.assertRaises(RuntimeError):
                nightly.incremental("web", self.root, [])
            self.assertEqual(guard.call_args_list, [call("pr"), call("pr-end")])
        with (
            patch.object(prci, "materialize", return_value=(["web/foo.ts"], "a" * 40)),
            patch.object(prci, "check", side_effect=nightly.WorkerError("guest-disk")),
            patch.object(prci, "post"),
        ):
            result = prci.ensure(10, "a" * 40, "b" * 40)
            self.assertEqual(result["phase"], "error")
            self.assertEqual(result["error"], "guest-disk")

    def test_release_checkout_removed_on_build_failure(self):
        import web_stage

        sha, tree = "d" * 40, "b" * 40
        (self.root / "logs").mkdir()
        with (
            patch.object(d, "git", return_value=tree),
            patch.object(nightly, "boot"),
            patch.object(
                nightly, "guard", side_effect=[None, nightly.WorkerError("web-build-failed"), None]
            ) as guard,
            patch.object(nightly, "upload"),
            patch.object(web_stage.sp, "Popen") as proc,
            patch.object(web_stage.sp, "run"),
            patch.object(web_stage.shutil, "disk_usage", return_value=MagicMock(free=19 * g.GIB)),
            patch.object(web_stage, "package") as package,
        ):
            proc.return_value.__enter__.return_value.wait.return_value = 0
            with self.assertRaises(nightly.WorkerError):
                web_stage.build_main(sha, tree)
            package.assert_not_called()
            self.assertEqual(
                [x.args[0] for x in guard.call_args_list], ["release-reset", "release", "release-reset"]
            )
