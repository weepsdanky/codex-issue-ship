import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import ci_report
import deploy as d
import repair as r


class RepairTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for key in ("HOME", "STATE"):
            obj = patch.object(d, key, Path(tmp.name).resolve())
            obj.start()
            self.addCleanup(obj.stop)
        self.base = "a" * 40
        self.head = "b" * 40
        self.row = dict(
            day="2026-12-18",
            sha=self.base,
            phase="attention",
            logs=str(d.HOME / "logs/nightly/test"),
            jobs={
                "accessibility": dict(status="failed", summary="12 passed, 9 failed"),
                "external": dict(status="unconfigured"),
                "api-deps": dict(status="passed"),
                "bad": dict(status="failed"),
                "webkit": dict(status="blocked"),
            },
        )
        r.discover(self.row)
        self.j = next(j for j in r.jobs() if j["task"] == "accessibility")

    def test_durable_queue_and_pause(self):
        r.discover(self.row)
        self.assertEqual(sorted(x["phase"] for x in r.jobs()), ["queued", "unconfigured"])
        (d.STATE / "pause").touch()
        with patch.object(r, "advance") as step:
            r.tick()
            step.assert_not_called()
        self.assertEqual(d.read("repair.json")["phase"], "paused")

    def test_no_bypass(self):
        for name in (
            "web/utils/../test.ts",
            "api/utils/test_db.py",
            "web/app/components/auth/login.tsx",
            "web/features/secret.ts",
            "e2e/axe.ts",
            ".github/workflows/test.yml",
            "web/utils/check.spec.ts",
        ):
            self.assertFalse(r.safe_path(name), name)
        src = d.HOME / "web/features/foo.ts"
        src.parent.mkdir(parents=True)
        src.write_text("const value = 1")
        with self.assertRaises(r.ship.Stop):
            r.edit(d.HOME, [dict(path="web/features/foo.ts", before="1", after="fetch('x')")])
        r.edit(d.HOME, [dict(path="web/features/foo.ts", before="1", after="2")])
        self.assertEqual(src.read_text(), "const value = 2")

    def test_no_empty_or_partial_green(self):
        for after in ("", "20 passed", "20 passed, 1 skipped", "21 passed, 1 failed", "21 passed, 1 error"):
            self.assertFalse(r.passed("accessibility", self.j["summary"], after))
        self.assertTrue(r.passed("accessibility", self.j["summary"], "21 passed"))

    def test_non_reproducible_never_opens_pr(self):
        with (
            patch.object(d, "git", return_value=self.base),
            patch.object(r, "ready"),
            patch.object(r.nightly, "worker"),
            patch.object(r.nightly, "prepare"),
            patch.object(r, "prerequisites"),
            patch.object(r, "replay", return_value=("passed", "21 passed")),
            patch.object(r, "publish") as send,
        ):
            r.advance(self.j)
            send.assert_not_called()
            self.assertEqual(self.j["phase"], "flaky")

    def test_stale_head_and_missing_status_block_merge(self):
        j = dict(
            self.j,
            pr=7,
            head=self.head,
            base=self.base,
            reviewed=self.head,
            verified=self.head,
            tree="c" * 40,
        )
        with (
            patch.object(r, "api") as api,
            patch.object(r.prci, "ensure", return_value={"phase": "success", "posted": True}),
        ):
            with self.assertRaises(r.ship.Stop):
                r.gate(dict(j, verified=self.base))
            api.assert_not_called()
            api.side_effect = [[], {"state": "success", "statuses": []}]
            with self.assertRaises(r.ship.Stop):
                r.gate(j)
            self.assertEqual(api.call_count, 2)

    def test_merged_tree_check_and_report(self):
        j = dict(
            self.j, head=self.head, base=self.base, merged="c" * 40, tree="d" * 40, pr=7, rerun="21 passed"
        )
        d.save("history.json", [{"sha": j["merged"], "version": "mini-v0.1.7"}])
        commit = {"parents": [{"sha": self.base}], "tree": {"sha": j["tree"]}}
        with patch.object(r, "api", return_value=commit):
            with self.assertRaises(r.ship.Stop):
                r.delivery(dict(j, tree=self.head))
            r.delivery(j)
        self.assertEqual(j["phase"], "live")
        date = dt.datetime.fromisoformat(j["at"])
        lines = "\n".join(ci_report.lines(date, date + dt.timedelta(seconds=1)))
        for word in ("12 passed, 9 failed", "21 passed", "#7", "mini-v0.1.7"):
            self.assertIn(word, lines)

    def test_mismatched_image(self):
        tree = "d" * 40
        d.save("web-proof-" + tree + ".json", dict(tree=tree, image="sha256:" + "f" * 64))
        with patch.object(d, "run", return_value="other"), self.assertRaises(RuntimeError):
            d.web_candidate(tree)

    def test_tested_job_merges_once_and_waits_for_deployment(self):
        tree = "c" * 40
        merged = "d" * 40
        j = dict(
            self.j,
            pr=7,
            head=self.head,
            base=self.base,
            branch="codex/nightly-x",
            tree=tree,
            verified=self.head,
            reviewed=self.head,
            rerun="21 passed",
        )
        r.save(j, "tested")
        repo = {"full_name": r.TARGET}
        pr = dict(
            head={"repo": repo, "sha": self.head, "ref": j["branch"]},
            base={"repo": repo, "ref": "main"},
            mergeable=True,
            merged=False,
            merge_commit_sha="preview",
            state="open",
            draft=False,
        )
        writes = []

        def fake_api(path, method="GET", **fields):
            if method != "GET":
                writes.append((method, path, fields))
                return {"merged": True, "sha": merged}
            return {
                "/pulls/7": pr,
                "/pulls/7/reviews?per_page=100": [],
                "/commits/" + self.head + "/status": dict(
                    state="success",
                    statuses=[dict(context=k, state="success") for k in (r.CONTEXT, r.prci.CONTEXT)],
                ),
                "/commits/" + self.head + "/check-runs?per_page=100": dict(total_count=0, check_runs=[]),
                "/git/commits/preview": dict(
                    parents=[dict(sha=self.base), dict(sha=self.head)], tree=dict(sha=tree)
                ),
                "/git/commits/" + merged: dict(parents=[dict(sha=self.base)], tree=dict(sha=tree)),
            }[path]

        with (
            patch.object(r.ship, "ref", return_value=self.base),
            patch.object(r, "api", side_effect=fake_api),
            patch.object(r, "ready"),
            patch.object(r.sp, "run"),
            patch.object(r.prci, "ensure", return_value=dict(phase="success", posted=True)),
        ):
            r.tick()
            d.save("history.json", [])
            r.tick()
            self.assertEqual(d.read("repair-" + j["id"] + ".json")["phase"], "merged")
            d.save("history.json", [dict(sha=merged, version="mini-v0.1.7")])
            r.tick()
            r.tick()
        self.assertEqual(d.read("repair-" + j["id"] + ".json")["phase"], "live")
        self.assertEqual(len(writes), 2)
        self.assertEqual(writes[-1], ("PUT", "/pulls/7/merge", dict(sha=self.head, merge_method="squash")))

    def test_redacted_logs_and_unique_patch(self):
        import subprocess

        root = d.HOME / "source"
        root.mkdir()
        subprocess.run(["git", "init", "-q", root], check=True)
        name = "web/features/toolbar.tsx"
        src = root / name
        src.parent.mkdir(parents=True)
        src.write_text('const color = "muted"\n')
        subprocess.run(["git", "-C", root, "add", name], check=True)
        folder = Path(self.j["logs"])
        folder.mkdir(parents=True)
        (folder / "accessibility.log").write_text(f"FAIL {name}:11\nError: Bearer PRIVATE\n")
        replies = [
            dict(kind="code", cause="insufficient contrast", files=[name]),
            dict(
                title="fix(web): increase contrast", edits=[dict(path=name, before='"muted"', after='"dark"')]
            ),
            dict(ok=True, reason="Scoped change"),
        ]
        with patch.object(r.review, "model", side_effect=replies) as model:
            self.assertEqual(r.suggest(self.j, root), "fix(web): increase contrast")
            self.j["head"] = self.head
            r.audit(self.j, src.read_text())
            self.assertNotIn("PRIVATE", str(model.call_args_list))
            self.assertEqual(self.j["reviewed"], self.head)
        self.assertIn("dark", src.read_text())

    def test_snapshot_preserves_content_and_ignores_developer_hooks(self):
        import os
        import subprocess

        stage = d.HOME / "stage"
        work = d.HOME / "work"
        stage.mkdir()
        env = dict(os.environ, HOME=str(d.HOME), GIT_CONFIG_NOSYSTEM="1")
        script = r.nightly.IMPORT_SNAPSHOT.replace("xargs -0 -r", "xargs -0")
        for sha in (self.base, self.head):
            (stage / "file.txt").write_text(sha)
            subprocess.run(["bash", "-ec", script, "sync", sha], env=env, cwd=d.HOME, check=True, timeout=60)
            self.assertEqual((work / "file.txt").read_text(), sha)
            hook = work / ".git/hooks/pre-commit"
            hook.write_text("#!/bin/sh\nexit 1\n")
            hook.chmod(0o755)
        self.assertEqual(r.ship.git(work, "log", "-2", "--format=%s").splitlines(), [self.head, self.base])

    def test_shared_ui_token_only(self):
        path = "packages/dify-ui/src/dialog/index.tsx"
        src = d.HOME / path
        src.parent.mkdir(parents=True)
        src.write_text("system-xs-regular text-text-tertiary")
        edit = dict(path=path, before="text-text-tertiary", after="hidden")
        with self.assertRaises(r.ship.Stop):
            r.edit(d.HOME, [edit])
        r.edit(d.HOME, [dict(edit, after="text-text-secondary")])
        self.assertEqual(src.read_text(), "system-xs-regular text-text-secondary")
