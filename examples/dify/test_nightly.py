import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ci_report
import deploy as d
import nightly
import prci


class LocalCITest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name in ["HOME", "STATE"]:
            mock = patch.object(d, name, Path(tmp.name))
            mock.start()
            self.addCleanup(mock.stop)

    def test_paths(self):
        self.assertEqual(
            prci.plan(
                [
                    "api/models/account.py",
                    "dify-agent/tests/test_x.py",
                    "docker/dify-env-sync.py",
                    "e2e/a.ts",
                    "dify-agent-runtime/x.go",
                    "scripts/test_regression.py",
                ]
            ),
            ["agent", "api", "env", "go", "migration", "regression", "syntax", "web"],
        )
        self.assertEqual(prci.plan(["README.md"]), ["syntax"])

    def test_incremental_recheck_base_and_force(self):
        head = "c" * 40
        a, b = "a" * 40, "b" * 40
        with (
            patch.object(prci, "materialize", return_value=(["api/models/test.py"], head)) as archive,
            patch.object(prci, "check") as check,
            patch.object(prci, "post") as post,
        ):
            for base in [a, a, b]:
                self.assertEqual(prci.ensure(1, head, base)["phase"], "success")
            self.assertEqual(archive.call_count, 2)
            check.side_effect = RuntimeError("failure")
            self.assertEqual(prci.ensure(1, head, b, True)["phase"], "failure")
            self.assertEqual(archive.call_count, 3)
            self.assertEqual(post.call_args.args[1], "failure")

    def test_pr_all_base_branches_and_pages(self):
        pr = {"head": {"sha": "a" * 40}, "base": {"ref": "develop", "sha": "c" * 40}}
        with (
            patch.object(
                prci.u,
                "gh",
                side_effect=[
                    [dict(number=n, **pr) for n in range(1, 101)],
                    {"object": {"sha": "b" * 40}},
                    [dict(number=101, **pr)],
                ],
            ) as get,
            patch.object(prci, "ensure", return_value={"phase": "success"}) as check,
        ):
            prci.main()
            self.assertEqual(check.call_count, 101)
            self.assertNotIn("base=main", get.call_args.args[0])
            self.assertEqual(check.call_args.args, (101, "a" * 40, "b" * 40))

    def test_large_guest_jobs_share_the_pr_and_release_lock(self):
        with patch.object(nightly.fcntl, "flock") as lock, patch.object(nightly, "run_task") as run:
            for task in ("pg-containers 15", "mysql-containers 8.4", "web-unit 1", "api-unit 1", "vdb qdrant"):
                lock.reset_mock()
                nightly.execute(task, 600, d.HOME / "out")
                lock.assert_called_once()
                self.assertEqual(lock.call_args.args[0].name, str(d.STATE / "web-ci.lock"))
                run.assert_called_with(task, 600, d.HOME / "out")

    def test_matrix_and_dependencies(self):
        jobs = dict(nightly.JOBS)
        self.assertEqual(len(jobs), len(nightly.JOBS))
        for name in ("pg 15", "pg 16", "pg 17", "pg 18", "mysql 8.0", "mysql 8.4"):
            for job in [name, name.replace(" ", "-containers ")]:
                self.assertIn(job, jobs)
                self.assertIn("api-deps", nightly.dependencies(job))
        for name in ["chromium 1", "chromium 2", "chromium 3", "webkit", "accessibility"]:
            self.assertIn(name, jobs)
            self.assertIn("e2e-build", nightly.dependencies(name))
        done = set()
        for job in jobs:
            self.assertTrue(set(nightly.dependencies(job)) <= done)
            done.add(job)

    def test_failed_build_blocks_browsers_only(self):
        jobs = [(k, 10) for k in ("api-deps", "web-deps", "e2e-build", "browsers", "webkit", "pg 16")]

        def execute(name, seconds, log):
            log.write_text("======= 581 passed, 6 skipped, 113 warnings in 84.70s (0:01:24) =======\n")
            return ("failed", 1) if name == "e2e-build" else ("passed", 0)

        with (
            patch.object(nightly, "worker"),
            patch.object(nightly, "prepare"),
            patch.object(nightly, "JOBS", jobs),
            patch.object(nightly, "execute", side_effect=execute),
            patch.object(d, "git", return_value="b" * 40),
            patch.object(nightly.shutil, "disk_usage") as usage,
        ):
            usage.return_value.free = 50 * 1024**3
            nightly.main(manual=True)
        row = d.read("nightly.json")
        self.assertEqual(row["phase"], "attention")
        self.assertEqual(row["jobs"]["webkit"]["status"], "blocked")
        self.assertEqual(row["jobs"]["pg 16"]["status"], "passed")
        start = dt.datetime.fromisoformat(row["started"])
        report = "\n".join(ci_report.lines(start, start + dt.timedelta(hours=1)))
        self.assertIn("| webkit | 前置未通过", report)
        self.assertIn("| pg 16 | 通过", report)
        self.assertIn("581 passed, 6 skipped", report)
        self.assertIn("本期暂无全量记录", "\n".join(ci_report.lines(start - dt.timedelta(days=1), start)))

    def test_cucumber_dry_run_separate_from_unit_tests(self):
        log = d.STATE / "e2e-support.log"
        log.write_text(
            "160 scenarios (160 skipped)\n1234 steps (1234 skipped)\n\033[2m     Tests \033[22m82 passed (82)\n"
        )
        self.assertEqual(nightly.results(log), "160 dry-run, 82 passed")

    def test_no_false_green(self):
        for status in ("timeout", "failed", "blocked", "running", "unconfigured", "waiting"):
            self.assertEqual(nightly.complete({"jobs": {"x": {"status": status}}}), "attention")
        with self.assertRaises(ValueError):
            prci.ensure(1, "x", "a" * 40)

    def test_local_tree_requires_same_head_and_ancestor_and_clean_merge(self):
        import subprocess as sp

        cache = d.HOME / "cache"
        cache.mkdir()
        with patch.object(prci, "CACHE", cache):
            git = prci.git
            git("init", "-q", "-b", "main")
            git("config", "user.name", "CI")
            git("config", "user.email", "ci@example.invalid")
            git("config", "core.hooksPath", "/dev/null")

            def commit(file, content):
                (cache / file).write_text(content)
                git("add", file)
                git("commit", "-qm", "test")
                return git("rev-parse", "HEAD")

            old = commit("x", "base")
            git("checkout", "-qb", "patch")
            head = commit("x", "patch")
            git("update-ref", "refs/ci/head-1", head)
            git("checkout", "-q", "main")
            base = commit("other", "new")

            def cached(*args, **kw):
                if args[0] != "fetch":
                    return git(*args, **kw)

            with patch.object(prci, "git", side_effect=cached):
                tree = prci.local_tree(1, head, base, [old, head], None)
                self.assertEqual(git("show", tree + ":x"), "patch")
                # Another shallow fetch can hide the current main commit's parent.
                source = d.HOME / "trusted"
                (source / ".git").mkdir(parents=True)
                (source / ".git/shallow").write_text(old + "\n")
                boundary = cache / ".git/shallow"
                boundary.write_text(base + "\n")
                import os

                with patch.object(d, "SRC", source):
                    self.assertEqual(prci.local_tree(1, head, base, [old, head], dict(os.environ)), tree)
                boundary.unlink()
                self.assertEqual(git("show", tree + ":other"), "new")
                with self.assertRaises(RuntimeError):
                    prci.local_tree(1, head, base, [old, old], None)
                conflict = commit("x", "different")
                with self.assertRaises(sp.CalledProcessError):
                    prci.local_tree(1, head, conflict, [old, head], None)
