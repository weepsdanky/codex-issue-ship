import json
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import ship
from loops import author, daily, deploy, feeds, loop, review, validate
from loops import runtime as d
from loops import upstream as u
from loops.__main__ import validate as options


class Loops(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.remote = root / "remote"
        self.remote.mkdir()
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        (self.remote / "arithmetic.py").write_text("def twice(n): return n\n")
        (self.remote / "tests").mkdir()
        (self.remote / "tests/test_base.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_something(self): self.assertTrue(True)\n"
        )
        self.git("add", ".")
        self.base = self.commit("boot")
        ship.git(None, "clone", "-q", "--depth=1", self.remote.as_uri(), str(root / "source"))
        self.cfg = dict(
            mode="auto",
            login="tester",
            prefix="ship-v0.1.",
            release="local",
            allow=["arithmetic.py"],
            tests="tests/",
            image=os.getenv("SHIP_TEST_IMAGE", "python:3.12-slim"),
            test="python3 -B -m unittest discover -s tests",
        )
        stack.enter_context(
            patch.multiple(
                d,
                HOME=root,
                STATE=root,
                SRC=root / "source",
                BOOT=self.base,
                CFG=self.cfg,
                SOURCE="a/project",
                TARGET="b/project",
            )
        )
        stack.enter_context(patch.object(loop, "TARGET", d.TARGET))
        stack.enter_context(patch.object(u, "DB", root / "db"))
        stack.enter_context(patch.object(ship, "api_user", return_value={"login": "tester"}))
        self.db = u.connect()
        self.addCleanup(self.db.close)
        loop.setup(self.db)
        self.row = dict(
            number=42,
            title="arithmetic.py should double",
            body="twice",
            state="OPEN",
            createdAt="t",
            updatedAt="v1",
        )
        u.write_page(self.db, "issues", [self.row])
        self.db.commit()

    def git(self, *args):
        return ship.git(self.remote, *args)

    def commit(self, title):
        self.git("commit", "-q", "--allow-empty", "-m", title)
        return self.git("rev-parse", "HEAD")

    def test_validate(self):
        for source, target, path in [
            ("a/p", "a/p", "src/"),
            ("a/p", "b/p", "../"),
            ("a/p", "b/p", ".github/"),
        ]:
            with self.assertRaises(ship.Stop):
                options(
                    SimpleNamespace(
                        source=source, target=target, allow=[path], mode="auto", tests="tests/", test="true"
                    )
                )

    def test_revisions_and_low_risk(self):
        result = dict(num=42, risk="high", value="fix")
        with patch.object(review, "model", return_value={"rows": [result]}):
            review.main(self.db)
            self.assertIsNone(loop.choose(self.db))
            self.assertFalse(review.select(self.db, "issues"))
            u.write_page(self.db, "issues", [dict(self.row, updatedAt="v2")])
            result["risk"] = "low"
            review.main(self.db)
            job = loop.choose(self.db)
            self.assertEqual(job["rev"], "v2|")
            loop.save(self.db, job, "held")
            self.assertIsNone(loop.choose(self.db))
            u.write_page(self.db, "issues", [dict(self.row, updatedAt="v3")])
            review.main(self.db)
            self.assertEqual(loop.choose(self.db)["rev"], "v3|")
        self.assertFalse(author.allowed("arithmetic.py/../secret.py"))

    def test_feedback(self):
        with patch.object(review, "model", return_value={"ids": []}) as model:
            self.assertEqual(feeds.intake(self.db, "x", [dict(id=1, text="ad")]), 0)
            self.assertTrue(model.call_args.kwargs["cheap"])
        for count in [1, 0]:
            self.assertEqual(feeds.intake(self.db, "discord", [dict(id=33, content="bug")]), count)

    @patch.object(ship, "verify")
    def test_release_order_retry_and_no_cap(self, verify):
        deploy.main(self.db)
        self.git("switch", "-qc", "codex/change")
        self.commit("part one")
        self.commit("part two")
        self.git("switch", "-q", "main")
        self.git("merge", "--no-ff", "-qm", "one PR", "codex/change")
        commits = [self.git("rev-parse", "HEAD")] + [self.commit(str(i)) for i in range(5)]
        verify.side_effect = ship.Stop("failed test")
        with self.assertRaises(ship.Stop):
            deploy.main(self.db)
        self.assertEqual(len(d.read("history.json")), 1)
        verify.side_effect = None
        deploy.main(self.db)
        deploy.main(self.db)
        self.assertEqual([x["sha"] for x in d.read("history.json")], [self.base] + commits)
        self.assertEqual(d.git("rev-parse", "ship-v0.1.7"), commits[-1])
        (d.STATE / "pause").touch()
        self.commit("paused")
        deploy.main(self.db)
        self.assertEqual(len(d.read("history.json")), 7)

    @patch.object(ship, "verify")
    def test_merge_tree_hold(self, verify):
        deploy.main(self.db)
        sha = self.commit("unexpected")
        loop.save(self.db, dict(num=42, rev="v1", merged=sha, tree="wrong", base=self.base), "merged")
        with self.assertRaises(ship.Stop):
            deploy.main(self.db)
        self.assertTrue((d.STATE / "hold").exists())
        with self.assertRaises(ship.Stop):
            loop.api("/pulls", "POST")

    def test_merge_checks(self):
        job = dict(
            num=42, rev="v1|", phase="pr", pr=5, head="new", branch="codex/x", base=self.base, tree="tree"
        )
        d.save("deploy.json", dict(phase="ready"))
        repo = dict(full_name=d.TARGET)
        responses = {
            "/pulls/5": dict(
                head=dict(repo=repo, sha="new", ref=job["branch"]),
                base=dict(repo=repo, ref="main"),
                draft=False,
                merged=False,
                state="open",
            ),
            "/pulls/5/reviews?per_page=100": [],
            "/commits/new/status?per_page=100": dict(
                total_count=1, statuses=[dict(context="issue-ship/regression", state="success")]
            ),
            "/commits/new/check-runs?per_page=100": dict(total_count=0, check_runs=[]),
            "/pulls/5/merge": dict(merged=True, sha="merged"),
            "/git/commits/merged": dict(tree=dict(sha="tree"), parents=[dict(sha=self.base)]),
            "/issues/5/comments?per_page=100": [],
            "/issues/5/comments": {},
        }
        with (
            patch.object(loop, "api", side_effect=lambda path, *a, **kw: responses[path]) as api,
            patch.object(loop, "origin_ok"),
            patch.object(ship, "ref", return_value=self.base),
        ):
            checks = responses["/commits/new/check-runs?per_page=100"]
            checks.update(total_count=1, check_runs=[dict(status="queued")])
            loop.advance(self.db, job)
            self.assertEqual(job["phase"], "pr")
            checks.update(total_count=0, check_runs=[])
            d.save("history.json", [dict(sha="merged", version="v1")])
            loop.advance(self.db, job)
            api.assert_any_call("/pulls/5/merge", "PUT", merge_method="squash", sha="new")
            self.assertEqual(job["phase"], "live")

    def test_report_window(self):
        a, b = daily.window(daily.parse("2026-12-18T09:35:00+08:00"), True)
        self.assertEqual(a.hour, 9)
        self.assertEqual(a.minute, 30)
        start = a.isoformat()
        for rev in ["a", "b"]:
            self.db.execute(
                "insert into reviews values(?,?,?,?)",
                (42, rev, start, json.dumps(dict(value="fix", risk="low"))),
            )
        rows = [
            dict(number=n, base=dict(ref="main"), title="test", merged_at=t, merge_commit_sha="new")
            for n, t in [(5, start), (6, b.isoformat())]
        ]
        with patch.object(daily, "page", return_value=rows):
            text = daily.report(
                self.db,
                a,
                b,
                [
                    dict(sha=self.base, version="v0", at=start),
                    dict(sha="new", version="v1", title="ok", at=start),
                ],
            )
        for label in ["Issue **1 个**", "合并 PR **1 个**", "成功发布 **1 个更新版本**", "/pull/5)"]:
            self.assertIn(label, text)
        self.assertNotIn("/pull/6)", text)

    @unittest.skipUnless(os.getenv("SHIP_TEST_IMAGE"), "Set SHIP_TEST_IMAGE to a local Python Docker image")
    def test_real_container_patch(self):
        p = dict(
            changes={"arithmetic.py": "def twice(n): return n*2\n"},
            base=self.base,
            test="from arithmetic import twice\nassert twice(10)==20\n",
        )
        with patch.object(review, "model", return_value={"ok": True, "reason": "passed"}):
            self.assertEqual(validate.verify(self.root / "clone", p, 42, []), "passed")
        self.assertIn(
            "tests/test_regression_42.py", ship.git(self.root / "clone", "diff", "--cached", "--name-only")
        )
