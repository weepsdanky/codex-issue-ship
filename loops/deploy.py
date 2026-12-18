"""Publish each first-parent revision once, after offline tests and optional promotion."""

import json
import subprocess as sp
import tempfile
from pathlib import Path

import ship

from . import runtime as d


def pending(history):
    if not history:
        return [d.BOOT]
    last = history[-1]["sha"]
    commits = d.git("rev-list", "--first-parent", "--reverse", last + ".." + d.REF).splitlines()
    # A second-parent ancestor alone is not a valid deployment baseline.
    parent = d.git("rev-parse", commits[0] + "^1" if commits else d.REF)
    ship.require(parent == last, "Rewritten first-parent history")
    return commits


def verify_merge(db, sha):
    for row in db.execute("SELECT data FROM jobs WHERE phase IN ('pr','merged')"):
        job = json.loads(row[0])
        merged = job.get("merged")
        if not merged:
            pr = ship.api(d.TARGET, "/pulls/" + str(job["pr"]))
            if pr["merged"]:
                merged = pr["merge_commit_sha"]
        if merged == sha:
            if d.git("show", "-s", "--format=%T %P", sha) != job["tree"] + " " + job["base"]:
                (d.STATE / "hold").write_text("Unexpected merge " + sha)
                raise ship.Stop("Unexpected merge tree or parent")


def publish(tag, sha):
    ref = "refs/tags/" + tag
    url = "https://github.com/" + d.TARGET + ".git"
    if not d.git("ls-remote", "--tags", url, ref):
        d.writable()
        d.git("push", url, ref + ":" + ref)
    ship.require(
        ship.api(d.TARGET, "/git/ref/tags/" + tag)["object"]["sha"] == sha,
        "Tag collision",
    )
    args = ["gh", "release", "view", tag, "-R", d.TARGET, "--json", "isDraft"]
    res = sp.run(args, capture_output=True, timeout=60)
    if res.returncode:
        d.writable()
        ship.run(
            "gh",
            "release",
            "create",
            tag,
            "--verify-tag",
            "-R",
            d.TARGET,
            "--title",
            tag,
            "--notes",
            "Verified revision " + sha,
        )
    ship.require(not json.loads(ship.run(*args))["isDraft"], "Unpublished release")


def promote(sha, history):
    version = d.CFG["prefix"] + str(len(history) + 1)
    tag = "refs/tags/" + version
    if d.git("tag", "--list", version):
        ship.require(d.git("rev-parse", tag) == sha, "Version collision")
    ship.verify(d.SRC, sha, d.CFG)
    hook = d.CFG.get("deploy")
    if hook:
        # Trusted executable outside the project. Must be idempotent and check readiness.
        with tempfile.TemporaryDirectory(dir=d.HOME) as folder:
            d.export(sha, Path(folder))
            d.writable()
            ship.run(hook, sha, version, folder, cwd=d.HOME, timeout=5400)
    d.writable()
    if not d.git("tag", "--list", version):
        d.git("tag", version, sha)
    if history and d.CFG["release"] == "github":
        publish(version, sha)
    history.append(
        dict(
            sha=sha,
            version=version,
            at=d.now(),
            title=d.git("show", "-s", "--format=%s", sha)[:200],
        )
    )
    d.save("history.json", history)


def main(db):
    if d.CFG["mode"] != "auto" or any((d.STATE / x).exists() for x in ("pause", "hold")):
        return
    history = d.read("history.json", [])
    try:
        d.git("fetch", "-q", "--no-tags", "origin", "refs/heads/" + d.BRANCH + ":" + d.REF)
        for sha in pending(history):
            d.save("deploy.json", dict(phase="testing", sha=sha, at=d.now()))
            verify_merge(db, sha)
            promote(sha, history)
        d.save("deploy.json", dict(phase="ready", sha=history[-1]["sha"], at=d.now()))
    except Exception as exc:
        d.save("deploy.json", dict(phase="error", at=d.now(), error=type(exc).__name__))
        raise
