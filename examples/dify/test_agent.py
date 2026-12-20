import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import author
import community
import daily
import deploy as d
import feeds
import review
import upstream as u

sys.path.append(str(Path(__file__).resolve().parents[1] / "codex-issue-ship"))
import loop


class AgentTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        folder = Path(self.tmp.name)
        for mod, attr, x in [(d, "STATE", folder), (u, "DB", folder / "db")]:
            p = patch.object(mod, attr, x)
            p.start()
            self.addCleanup(p.stop)
        self.db = u.connect()
        self.addCleanup(self.db.close)
        loop.setup(self.db)
        self.r = dict(
            number=123,
            title="sync",
            body="env sync",
            state="OPEN",
            createdAt="2026-12-01",
            updatedAt="2026-12-02",
        )
        u.write_page(self.db, "issues", [self.r])

    def test_snapshots(self):
        r = self.db.execute("select * from items").fetchone()
        self.db.execute(
            "insert into reviews values(?,?,?,?)",
            (123, review.rev(r), "t", json.dumps(dict(risk="low", value="fix"))),
        )
        self.assertFalse(review.select(self.db, "issues"))
        u.write_page(self.db, "issues", [dict(self.r, updatedAt="2026-12-03")])
        self.assertEqual(len(review.select(self.db, "issues")), 1)
        u.write_page(self.db, "issues", [dict(self.r, updatedAt="2026-12-04", state="CLOSED")])
        u.write_page(self.db, "issues", [self.r])
        self.assertFalse(review.select(self.db, "issues"))

    def test_blocked(self):
        for p in [
            "api/libs/key_providers/example.py",
            "web/utils/../../runner.ts",
            "api/libs/login.py",
            ".github/workflows/ci.yml",
            "docker/.env",
            "api/configs/secret.py",
        ]:
            self.assertFalse(author.allowed(p), p)
        self.assertTrue(author.allowed("docker/dify-env-sync.py"))
        with patch.object(loop, "TARGET", "langgenius/dify"), self.assertRaises(loop.ship.Stop):
            loop.api("/pulls", "POST")
        (d.STATE / "hold").touch()
        with self.assertRaises(loop.ship.Stop):
            loop.api("/pulls", "POST")

    def test_risk(self):
        self.db.execute(
            "insert into reviews values(?,?,?,?)",
            (123, "2026-12-02|", "t", json.dumps(dict(risk="high", value="fix"))),
        )
        self.assertIsNone(loop.choose(self.db))

    def test_no_daily_limit(self):
        today = d.now()[:10]
        for k in range(12):
            self.db.execute(
                "insert into jobs values(?,?,?,?,?)", (k, "a", today + "T01:05:00+08:00", "live", "{}")
            )
        d.save("history.json", [{"sha": str(k), "at": today + "T01:05:00+08:00"} for k in range(12)])
        self.db.executemany(
            "insert into attempts values(?,?,?)",
            [(today + f"T00:{k:02d}:00+08:00", "[]", "done") for k in range(56)],
        )
        result = dict(num=123, risk="low", value="fix")
        with patch.object(review, "model", return_value={"rows": [result]}):
            review.main(self.db)
        with patch.object(d, "git", return_value="main"):
            job = loop.choose(self.db)
            self.assertEqual(job["num"], 123)
            loop.save(self.db, job, "testing")
            self.assertIsNone(loop.choose(self.db))
        self.assertEqual(self.db.execute("select phase from job_events").fetchone()[0], "testing")

    def test_reconsider_only_fresh_review_without_existing_pr(self):
        self.db.execute(
            "insert into reviews values(?,?,?,?)",
            (123, "2026-12-02|", "t", json.dumps(dict(risk="low", value="fix"))),
        )
        with patch.object(d, "git", return_value="main"):
            for rev, extra, allowed in [
                ("2026-12-02|", {}, False),
                ("2026-12-01|", {"pr": 11}, False),
                ("2026-12-01|", {"head": "x"}, False),
                ("2026-12-01|", {"reason": "Independent review declined"}, False),
                ("2026-12-01|", {}, True),
            ]:
                j = dict(num=123, rev=rev, reason="No bounded fix and test")
                j.update(extra)
                loop.save(self.db, j, "held")
                self.assertEqual(bool(loop.choose(self.db)), allowed)

    def test_refresh_rechecks_unchanged_files_and_rejects_overlap(self):
        base, new = "a" * 40, "b" * 40
        j = dict(num=123, rev="old", base=base, head="e" * 40, pr=17, phase="pr", analysis={})
        d.save("proposal-123.json", dict(base=base, changes={"web/utils/tester.ts": "text"}))
        d.save("deploy.json", dict(phase="ready"))
        d.save("history.json", [dict(sha=new)])
        with (
            patch.object(d, "HOME", d.STATE),
            patch.object(loop, "origin_ok"),
            patch.object(loop.v, "verify", return_value="reviewed") as verify,
            patch.object(loop.ship, "git", return_value="c" * 40),
            patch.object(d, "git", side_effect=[new, "", "web/utils/tester.ts", new, "", ""]),
        ):
            with self.assertRaises(loop.ship.Stop):
                loop.refresh_base(self.db, j, new)
            verify.assert_not_called()
            self.assertTrue(loop.refresh_base(self.db, j, new))
            self.assertEqual(verify.call_args.args[1]["base"], new)
            self.assertEqual(j["tree"], "c" * 40)
            self.assertEqual(j["original_base"], base)
            self.assertEqual(j["base"], new)

    def test_preview_must_match_reviewed_tree(self):
        import prci

        j = dict(pr=11, base="a" * 40, head="b" * 40, tree="c" * 40)
        with patch.object(prci, "git", return_value=j["tree"]):
            self.assertTrue(loop.verified_preview(j, dict(j, merge="d" * 40)))
            self.assertFalse(loop.verified_preview(j, dict(j, merge="local-tree:" + "d" * 40)))
            with self.assertRaises(loop.ship.Stop):
                loop.verified_preview(j, dict(j, merge="d" * 40, base="f" * 40))
        with patch.object(prci, "git", return_value="f" * 40), self.assertRaises(loop.ship.Stop):
            loop.verified_preview(j, dict(j, merge="d" * 40))

    def test_pending_web_does_not_block_next_candidate(self):
        j = dict(num=121, rev="old", base="a" * 40, head="e" * 40, pr=11, defer_web=True)
        loop.save(self.db, j, "pr")
        d.save("history.json", [dict(sha=j["base"])])
        d.save("deploy.json", dict(phase="ready"))
        d.save("health.json", dict(live=True))
        d.save("ci.json", dict(phase="passed"))
        with (
            patch.object(loop, "choose", return_value=None) as choose,
            patch.object(loop, "advance") as advance,
        ):
            loop.main(self.db)
            choose.assert_called_once()
            advance.assert_not_called()
            d.save(f"pr-11-{j['head']}-{j['base']}.json", dict(phase="success", posted=True))
            loop.main(self.db)
            advance.assert_called_once()

    def test_only_new_published_ci_success_can_resume_ci_hold(self):
        j = dict(num=123, rev="v", base="a" * 40, head="b" * 40, pr=12, proof="reviewed", tree="c" * 40)
        d.save("history.json", [dict(sha=j["base"])])
        d.save("deploy.json", dict(phase="ready"))
        d.save("health.json", dict(live=True))
        d.save("ci.json", dict(phase="passed"))
        loop.save(self.db, j, "pr")
        with patch.object(loop, "advance", side_effect=loop.ship.Stop("Local incremental CI failed")):
            loop.main(self.db)
        held = d.read("loop.json")
        self.assertEqual(held["phase"], "held")
        record = dict(j, at="2099-01-01", merge="d" * 40, phase="success", posted=True)
        name = f"pr-12-{j['head']}-{j['base']}.json"
        for bad in [
            dict(at=held["at"]),
            dict(phase="failure"),
            dict(posted=False),
            dict(pr=11),
            dict(head="e" * 40),
            dict(base="f" * 40),
            dict(merge="local-tree:" + j["tree"]),
        ]:
            d.save(name, dict(record, **bad))
            self.assertIsNone(loop.recovered_pr(self.db))
        d.save(name, record)
        loop.save(self.db, j, "held", reason="Changes requested")
        self.assertIsNone(loop.recovered_pr(self.db))
        loop.save(self.db, j, "held", reason="Local incremental CI failed")
        with patch.object(loop, "advance") as advance, patch.object(loop, "prep") as prep:
            loop.main(self.db)
            advance.assert_called_once()
            self.assertEqual(advance.call_args.args[1]["phase"], "pr")
            prep.assert_not_called()

    def test_branch_refresh_must_preserve_parent_order_and_reviewed_tree(self):
        head, base, tree, new = (letter * 40 for letter in "abcd")
        j = dict(
            num=123,
            rev="v",
            pr=13,
            head=head,
            base=base,
            original_base="e" * 40,
            tree=tree,
            branch="codex/loop-123-eeeeeeee",
            proof="ok",
        )
        repo = dict(full_name=loop.TARGET)
        pr = dict(
            user=dict(login="weepsdanky"),
            head=dict(sha=head, ref=j["branch"], repo=repo),
            base=dict(ref="main", repo=repo),
            state="open",
            draft=False,
            mergeable=True,
            merge_commit_sha="ref",
        )
        with (
            patch.object(loop, "origin_ok"),
            patch.object(loop.ship, "ref", return_value=base),
            patch.object(loop, "api") as api,
        ):
            api.return_value = dict(parents=[dict(sha="e" * 40), dict(sha=head)])
            with self.assertRaises(loop.ship.Stop):
                loop.update_owned_branch(self.db, j, dict(pr, user=dict(login="contributor")))
            api.assert_not_called()
            self.assertTrue(loop.update_owned_branch(self.db, j, pr))
            api.assert_called_with("/pulls/13/update-branch", "PUT", expected_head_sha=head)
            pr["head"]["sha"] = new
            for parents, actual in [([base, head], tree), ([head, base], "e" * 40), ([head, base], tree)]:
                api.side_effect = [pr, dict(parents=[dict(sha=x) for x in parents], tree=dict(sha=actual))]
                if parents != [head, base] or actual != tree:
                    with self.assertRaises(loop.ship.Stop):
                        loop.accept_branch_update(self.db, j)
                    self.assertEqual(j["head"], head)
                else:
                    loop.accept_branch_update(self.db, j)
                    self.assertEqual((j["head"], j["phase"]), (new, "pushed"))

    def test_daily_boundaries(self):
        start, end = daily.window(daily.parse("2026-12-18T09:35:00+08:00"), True)
        self.assertEqual(start.isoformat(), "2026-12-17T09:30:00+08:00")
        self.assertEqual(end.isoformat(), "2026-12-18T09:30:00+08:00")
        a, b = start.isoformat(), end.isoformat()
        for i in range(2):
            self.db.execute(
                "insert into reviews values(?,?,?,?)",
                (123, str(i), a, json.dumps({"value": "fix", "risk": "low"})),
            )

        def pr(n, at, base="main"):
            return dict(number=n, title="change", base=dict(ref=base), merged_at=at, merge_commit_sha="abc")

        history = [
            dict(sha=d.BOOT, version="mini-v0.1.1", at=a),
            dict(sha="abc", version="mini-v0.1.2", at=a, title="change"),
            dict(sha="later", at=b),
        ]
        with patch.object(daily, "page", return_value=[pr(1, a), pr(2, b), pr(3, None), pr(4, a, "feature")]):
            result = daily.report(self.db, start, end, history)
        self.assertIn("Issue **1 个**", result)
        self.assertIn("合并 PR **1 个**", result)
        self.assertIn("成功发布 **1 个更新版本**", result)
        self.assertIn("/pull/1)", result)
        self.assertNotIn("/pull/2)", result)
        with patch.object(daily, "page", side_effect=OSError):
            self.assertIn("待核实", daily.report(self.db, start, end, history))

    def test_activity_across_midnight(self):
        start, end = daily.window(daily.parse("2026-12-18T09:30:00+08:00"), True)
        self.db.execute(
            "insert into job_events(num,at,phase,pr) values(?,?,?,?)", (123, start.isoformat(), "pr", 6)
        )
        self.db.execute("insert into jobs values(?,?,?,?,?)", (123, "a", end.isoformat(), "live", "{}"))
        report = daily.activity(self.db, start, end)
        self.assertEqual(report[123]["status"], "PR 待合并")
        self.assertEqual(report[123]["pr"], 6)

    def test_feed_scope(self):
        with self.assertRaises(ValueError):
            community.discord_info(self.db, lambda *a: {"guild": {"id": "1234"}})
        with self.assertRaises(ValueError):
            community.channels({"discord_bot": "dummy", "channels": ["bad"]}, lambda *a: [])
        with patch.object(review, "model", return_value={"ids": []}):
            self.assertEqual(feeds.intake(self.db, "x", [{"id": "10", "text": "advertisement"}]), 0)
        self.assertEqual(feeds.intake(self.db, "discord", [{"id": "9", "content": "bug"}]), 1)
        self.assertEqual(feeds.intake(self.db, "discord", [{"id": "9", "content": "bug"}]), 0)

    def test_layer(self):
        image = "langgenius/dify-api:" + "a" * 40
        with patch.object(d, "git", return_value="100644 blob abc"):
            self.assertFalse(d.python_layer(["api/libs/data.py", "api/uv.lock"], "head", image))
            self.assertEqual(d.python_layer(["api/libs/data.py"], "head", image), ["api/libs/data.py"])
