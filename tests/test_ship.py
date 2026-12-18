import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ship


class Gates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.cfg = {
            "repo": "test/target",
            "tracker": "test/queue",
            "base": "main",
            "mode": "draft",
            "notify": False,
            "prefix": "test-",
            "checks": [],
            "post_checks": [],
        }
        self.issue = {
            "title": "request",
            "body": "body",
            "url": "https://github.com/test/queue/issues/1",
        }
        self.state = {
            "pr": 3,
            "base": "a",
            "head": "b",
            "tree": "t",
            "files": ["src/lib.py"],
            "url": "local",
        }
        self.pr = {
            "head": {"sha": "b", "repo": {"full_name": "test/target"}},
            "base": {"ref": "main"},
            "merged": False,
            "state": "open",
            "draft": False,
        }

    def test_protected(self):
        for name in [
            "src/.env",
            ".github/workflows/x.yml",
            "src/AGENTS.md",
            "src/../x",
            "src/.codex/config.toml",
            "src/weird\nname",
            "other/x",
            "src2/x",
        ]:
            with self.subTest(name=name), self.assertRaises(ship.Stop):
                ship.validate_paths([name], ["src/", ".github/"])
        ship.validate_paths(["src/lib.py", "test.py"], ["src/", "test.py"])

    def test_git_tree(self):
        def git(*args):
            return ship.git(self.root, *args)

        git("init")
        (self.root / "a").write_text("start\n")
        git("add", "-A")
        old = git("write-tree")
        (self.root / "b").write_text("more\n")
        git("add", "-A")
        self.assertEqual(ship.inspect_diff(self.root, old, git("write-tree"), ["b"]), ["b"])
        (self.root / "b").unlink()
        (self.root / "b").symlink_to("/etc/hosts")
        git("add", "-A")
        with self.assertRaises(ship.Stop):
            ship.inspect_diff(self.root, old, git("write-tree"), ["b"])

    def test_label_must_be_trusted_and_recent(self):
        event = {"createdAt": "2026-01-01", "label": {"name": ship.LABEL}, "actor": {"login": "bob"}}
        issue = dict(
            **self.issue,
            state="OPEN",
            lastEditedAt=None,
            labels={"nodes": [event["label"]]},
            timelineItems={"nodes": [event]},
        )

        def read(*args):
            return json.dumps({"data": {"repository": {"issue": issue}}})

        with patch("ship.run", read), patch("ship.api") as api:
            api.return_value = {"permission": "read"}
            with self.assertRaises(ship.Stop):
                ship.issue_data(self.cfg, 1)
            api.return_value = {"permission": "write"}
            self.assertEqual(ship.issue_data(self.cfg, 1), self.issue)
            issue["lastEditedAt"] = "2026-01-02"
            with self.assertRaises(ship.Stop):
                ship.issue_data(self.cfg, 1)

    def test_checks_fail_closed(self):
        for result in [[], ["cancelled"], ["skipped"], ["failure"], [None], ["success", "success"]]:
            checks = [{"name": "unit", "conclusion": c} for c in result]
            with patch("ship.api", return_value={"total_count": len(checks), "check_runs": checks}):
                with self.assertRaises(ship.Stop):
                    ship.check_remote("a/b", "sha", ["unit"])

    def advance(self):
        ship.advance(self.cfg, 1, self.issue, self.state, self.root / "state.json")

    def test_new_head_stops_merge(self):
        self.pr["head"]["sha"] = "changed"
        with patch("ship.api", return_value=self.pr) as api, self.assertRaises(ship.Stop):
            self.advance()
        self.assertEqual(api.call_count, 1)

    def test_moved_base_stops_merge(self):
        with (
            patch("ship.api", return_value=self.pr) as api,
            patch("ship.ref", return_value="new"),
            patch("ship.issue_data", return_value=self.issue),
            self.assertRaises(ship.Stop),
        ):
            self.advance()
        self.assertEqual(api.call_count, 1)

    def test_unexpected_merge_tree_stops_release(self):
        self.pr.update(merged=True, merge_commit_sha="c")
        result = {"tree": {"sha": "different"}, "parents": [{"sha": "a"}]}
        with patch("ship.api", side_effect=[self.pr, result]), patch("ship.publish") as publish:
            with self.assertRaises(ship.Stop):
                self.advance()
            publish.assert_not_called()

    def test_merge_bound_to_sha_and_resumable(self):
        result = {"tree": {"sha": "t"}, "parents": [{"sha": "a"}]}
        with (
            patch("ship.issue_data", return_value=self.issue),
            patch("ship.ref", side_effect=["a", "c"]),
            patch("ship.api", side_effect=[self.pr, {"merged": True, "sha": "c"}, result]) as api,
            patch("ship.publish", return_value="draft"),
        ):
            self.advance()
            self.assertEqual(api.call_args_list[1].kwargs["sha"], "b")
            self.assertTrue(self.state["done"])
            self.assertEqual(self.state["release"], "draft")

    def test_stable_release_pinned(self):
        self.cfg["mode"] = "stable"
        self.state["merge"] = "abc"
        rel = {"target_commitish": "abc", "draft": False, "prerelease": False, "html_url": "release"}
        with patch("ship.api", side_effect=[[], [], rel, {"object": {"sha": "abc"}}]) as api:
            self.assertEqual(ship.publish(self.cfg, self.state, 1), "release")
            self.assertEqual(api.call_args_list[2].kwargs["target_commitish"], "abc")
            self.assertFalse(api.call_args_list[2].kwargs["draft"])

    def test_tag_collision(self):
        self.state["merge"] = "abc"
        with patch("ship.api", side_effect=[[], [{"ref": "existing"}]]), self.assertRaises(ship.Stop):
            ship.publish(self.cfg, self.state, 1)

    def test_watch_ignores_pr_and_does_not_repeatedly_generate(self):
        page = [[{"number": 1, "updated_at": "t"}, {"number": 2, "updated_at": "t", "pull_request": {}}]]
        with patch("ship.run", return_value=json.dumps(page)), patch("ship.process") as process:
            ship.watch_once(self.cfg, self.root)
            ship.watch_once(self.cfg, self.root)
            process.assert_called_once_with(self.cfg, 1, self.root)

    def test_title_does_not_close_issues_or_ping(self):
        title = ship.pr_title({"title": "feat: fix #42\n@team"}, 3)
        self.assertEqual(title, "feat: fix 42 team (issue 3)")

    def test_completed_issue_is_a_noop(self):
        ship.save(self.root / "1.json", {"done": True, "url": "old"})
        with patch("ship.issue_data") as lookup:
            ship.process(self.cfg, 1, self.root)
            lookup.assert_not_called()
