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
            return dict(
                number=n, title="change", base=dict(ref=base), merged_at=at, merge_commit_sha="abc"
            )

        history = [
            dict(sha=d.BOOT, version="mini-v0.1.1", at=a),
            dict(sha="abc", version="mini-v0.1.2", at=a, title="change"),
            dict(sha="later", at=b),
        ]
        with patch.object(
            daily, "page", return_value=[pr(1, a), pr(2, b), pr(3, None), pr(4, a, "feature")]
        ):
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
