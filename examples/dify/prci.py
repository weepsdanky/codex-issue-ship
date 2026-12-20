"""Incremental checks for the fork only. Never run a PR workflow on the host."""

import fcntl
import sys
import os
import re
import subprocess as sp
from urllib.parse import quote
import tempfile
import time
from pathlib import Path

import checks
import deploy as d
import nightly
import upstream as u

TARGET = "weepsdanky/dify"
CONTEXT = "dify-mini/incremental"
CACHE = d.HOME / "ci-tools/pr-cache"
SHA = re.compile("[0-9a-f]{40}")


def git(*args, env=None):
    return (
        sp.run(
            [
                "git",
                "-c",
                "core.hooksPath=/dev/null",
                "-c",
                "http.lowSpeedLimit=512",
                "-c",
                "http.lowSpeedTime=35",
                *args,
            ],
            cwd=CACHE,
            check=True,
            capture_output=True,
            timeout=160,
            env=env,
        )
        .stdout.decode()
        .rstrip("\n")
    )


def local_tree(num, head, base, previous, env):
    """A stale GitHub preview can lag main. Only handle a single commit on a proven ancestor."""
    if len(previous) != 2 or previous[1] != head or not SHA.fullmatch(previous[0]):
        raise RuntimeError("merge-ref-moved")
    branch = f"refs/ci/head-{int(num)}"
    git(
        "fetch",
        "-q",
        "--no-tags",
        "--depth=2",
        "https://github.com/" + TARGET + ".git",
        f"+refs/pull/{int(num)}/head:{branch}",
    )
    # Depth-one fetches for other PR previews can mark a main commit shallow in the
    # cache. Use the trusted source's graph boundary for this read-only ancestry check.
    if env is not None and (d.SRC / ".git/shallow").is_file():
        env = dict(env, GIT_SHALLOW_FILE=str(d.SRC / ".git/shallow"))
    if git("rev-parse", branch, env=env) != head:
        raise RuntimeError("merge-ref-moved")
    parents = [
        line[7:]
        for line in git("cat-file", "-p", head, env=env).split("\n\n")[0].splitlines()
        if line.startswith("parent ")
    ]
    if len(parents) != 1 or git("merge-base", "--all", head, base, env=env) != parents[0]:
        raise RuntimeError("merge-ref-moved")
    git("merge-base", "--is-ancestor", previous[0], base, env=env)
    # merge-tree exits nonzero on any conflict. Never run a merge driver from PR configuration.
    tree = git("merge-tree", "--write-tree", base, head, env=env)
    if not SHA.fullmatch(tree):
        raise RuntimeError("merge-ref-moved")
    return tree


def materialize(num, head, base, root):
    CACHE.mkdir(parents=True, exist_ok=True)
    if not (CACHE / ".git").exists():
        git("init", "-q")
    ref = f"refs/ci/merge-{int(num)}"

    def parents():
        try:
            return [
                s[7:]
                for s in git("cat-file", "-p", ref).split("\n\n")[0].splitlines()
                if s.startswith("parent ")
            ]
        except sp.CalledProcessError:
            return []

    if parents() != [base, head]:
        git(
            "fetch",
            "-q",
            "--depth=1",
            "--no-tags",
            "https://github.com/" + TARGET + ".git",
            f"+refs/pull/{num}/merge:{ref}",
        )
    preview = parents()
    env = dict(
        os.environ,
        GIT_ALTERNATE_OBJECT_DIRECTORIES=str(d.SRC / ".git/objects"),
        GIT_INDEX_FILE=str(root.parent / "index"),
    )
    try:
        git("cat-file", "-e", base + "^{tree}", env=env)
    except sp.CalledProcessError:
        git("fetch", "-q", "--depth=1", "--no-tags", "https://github.com/" + TARGET + ".git", base)
    local = preview != [base, head]
    if local:
        ref = local_tree(num, head, base, preview, env)
    files = git("diff", "--no-renames", "--name-only", "-z", base, ref, env=env).rstrip("\0").split("\0")
    git("read-tree", ref, env=env)
    git("checkout-index", "-a", "--prefix=" + str(root) + "/", env=env)
    return files, ("local-tree:" + ref if local else git("rev-parse", ref))


def plan(files):
    groups = {"syntax"}
    for path in files:
        if path.startswith("api/"):
            groups.add("api")
        if path.startswith("dify-agent/"):
            groups.add("agent")
        if path.startswith(("web/", "packages/", "cli/", "e2e/", "sdks/")) or path in (
            "package.json",
            "pnpm-lock.yaml",
            "pnpm-workspace.yaml",
        ):
            groups.add("web")
        if path.startswith(("dify-agent-runtime/", "skills/difyctl/")):
            groups.add("go")
        if path.startswith("docker/dify-env-sync."):
            groups.add("env")
        if path.startswith("scripts/test_") and path.endswith(".py"):
            groups.add("regression")
        if path.startswith(("api/migrations/", "api/tests/mysql_integration_tests/", "api/models/")):
            groups.add("migration")
    return sorted(groups)


def sandbox(root, image, work, command, extra=()):
    name = "dify-pr-" + os.urandom(6).hex()
    try:
        r = sp.run(
            [
                "docker",
                "run",
                "--name",
                name,
                "--rm",
                "--network=none",
                "--read-only",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--user=65534:65534",
                "--memory=1800m",
                "--pids-limit=160",
                "--cpus=2",
                "--tmpfs=/tmp:rw,nosuid,size=512m",
                "--mount",
                f"type=bind,src={root},dst=/src,readonly",
                "-w",
                work,
                "-e",
                "HOME=/tmp",
                "-e",
                "PYTHONDONTWRITEBYTECODE=1",
                *extra,
                "--entrypoint",
                command[0],
                image,
                *command[1:],
            ],
            capture_output=True,
            timeout=650,
        )
        if r.returncode:
            raise RuntimeError("exit-" + str(r.returncode))
        return r.stdout
    finally:
        sp.run(["docker", "rm", "-f", name], capture_output=True, timeout=20)


def check(group, root, files):
    if group == "syntax":
        names = [x for x in files if x.endswith((".py", ".ts", ".js", ".tsx", ".jsx", ".json"))]
        for offset in range(0, len(names), 80):
            sandbox(root, "difyship-check:1", "/src", ["python3", "-c", SYNTAX, *names[offset : offset + 80]])
    if group == "api":
        paths = [p for p in files if p.startswith("api/") and p.endswith(".py") and "/tests/" not in p]
        tests = [
            p
            for p in files
            if p.startswith("api/tests/unit_tests/") and p.endswith(".py") and (root / p).is_file()
        ]
        if paths and not checks.existing_tests(root, paths):
            raise RuntimeError("api-tests-missing-or-failed")
        if tests:
            script = (
                "import pytest,sys;sys.exit(pytest.main("
                + repr(
                    [
                        "--noconftest",
                        "-p",
                        "no:cacheprovider",
                        "-o",
                        "addopts=-p no:opik -p no:langsmith_plugin -p no:deepeval --import-mode=importlib",
                        *tests,
                    ]
                )
                + "))"
            )
            if checks.check(root, script, True).returncode:
                raise RuntimeError("api-unit")
    if group == "env":
        if checks.check(root, checks.ENV_TEST).returncode:
            raise RuntimeError("env")
    if group == "agent":
        tests = [
            p[len("dify-agent/") :]
            for p in files
            if p.startswith("dify-agent/tests/") and p.endswith(".py") and (root / p).is_file()
        ]
        sandbox(
            root,
            "dify-ci-agent:1",
            "/src/dify-agent",
            ["python", "-m", "pytest", "-p", "no:cacheprovider", "-q", *(tests or ["tests"])],
            ["-e", "PYTHONPATH=/src/dify-agent/src"],
        )
    if group == "regression":
        for p in files:
            if p.startswith("scripts/test_") and p.endswith(".py"):
                path = root / p
                if path.resolve() != path or not path.is_file():
                    raise RuntimeError("removed-test")
                text = path.read_text()
                if checks.check(root, text, text.startswith("# dify-test-runtime: api")).returncode:
                    raise RuntimeError("regression")
    if group == "migration":
        image = sp.check_output(
            ["docker", "inspect", "difyship-api-1", "--format", "{{.Image}}"], text=True, timeout=15
        ).strip()
        for direction, span in [("upgrade", "base:head"), ("downgrade", "head:base")]:
            sandbox(
                root,
                image,
                "/src/api",
                ["python", "-m", "flask", "db", direction, span, "--sql"],
                ["-e", "PYTHONPATH=/src/api:/app/api", "-e", "OPENDAL_FS_ROOT=/tmp/ci"],
            )
    if group in ("web", "go"):
        nightly.incremental(group, root, files)


SYNTAX = """
import ast,json,pathlib,subprocess,sys
for name in sys.argv[1:]:
 p=pathlib.Path(name)
 if not p.is_file(): continue
 if p.suffix=='.py': ast.parse(p.read_text(),filename=name)
 elif p.suffix=='.json' and not p.name.startswith(('tsconfig','jsconfig')) and '.vscode' not in p.parts: json.loads(p.read_text())
 elif p.suffix!='.json':
  subprocess.run(['node','-e','''const ts=require("typescript"),fs=require("fs"),p=process.argv[1];if(ts.createSourceFile(p,fs.readFileSync(p,"utf8"),ts.ScriptTarget.Latest).parseDiagnostics.length)process.exit(1)''', '--',name],check=True)
"""


def post(head, state, description):
    u.gh(
        "repos/" + TARGET + "/statuses/" + head,
        "-X",
        "POST",
        "-f",
        "state=" + state,
        "-f",
        "context=" + CONTEXT,
        "-f",
        "description=" + description[:138],
    )


def ensure(num, head, base, force=False):
    if not all(SHA.fullmatch(x) for x in (head, base)) or int(num) < 1:
        raise ValueError("bad identity")
    name = f"pr-{int(num)}-{head}-{base}.json"
    # A long browser suite must not starve independent API checks.
    with (d.STATE / f"prci-{int(num)}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        prior = d.read(name, {})
        if not force and prior.get("phase") in ("success", "failure") and prior.get("posted"):
            if not prior.get("merge", "").startswith("local-tree:"):
                return prior
            # A local preview is diagnostic only. Recheck once GitHub has caught up.
            if time.time() - prior.get("stamp", 0) < 600:
                return prior
            remote = git("ls-remote", "https://github.com/" + TARGET + ".git", f"refs/pull/{int(num)}/merge")
            if not remote or remote.split()[0] == git("rev-parse", f"refs/ci/merge-{int(num)}"):
                return prior
        if not force and prior.get("phase") == "error" and time.time() - prior.get("stamp", 0) < 600:
            return prior
        row = dict(pr=num, head=head, base=base, at=d.now(), stamp=time.time(), phase="pending", checks={})
        d.save(name, row)
        try:
            post(head, "pending", "Checking the proposed merge in offline local containers")
            with tempfile.TemporaryDirectory(dir=d.HOME) as tmp:
                root = Path(tmp).resolve() / "tree"
                old = os.umask(0o022)
                try:
                    root.mkdir(mode=0o755)
                    with (d.STATE / "pr-cache.lock").open("a") as cache:
                        fcntl.flock(cache, fcntl.LOCK_EX)
                        files, row["merge"] = materialize(num, head, base, root)
                finally:
                    os.umask(old)
                row["changed"] = len(files)
                for group in plan(files):
                    try:
                        check(group, root, files)
                        row["checks"][group] = "pass"
                    except nightly.WorkerError:
                        raise
                    except Exception as exc:
                        row["checks"][group] = (
                            str(exc)[:75] if isinstance(exc, RuntimeError) else type(exc).__name__
                        )
                    d.save(name, row)
                row["phase"] = "success" if all(v == "pass" for v in row["checks"].values()) else "failure"
        except Exception as exc:
            row.update(
                phase="error",
                error=str(exc)
                if str(exc) == "merge-ref-moved" or isinstance(exc, nightly.WorkerError)
                else type(exc).__name__,
            )
        row.update(at=d.now(), seconds=int(time.time() - row["stamp"]))
        d.save(name, row)
        post(
            head,
            row["phase"],
            "PR #"
            + str(num)
            + (" local merge on " if row.get("merge", "").startswith("local-tree:") else " on ")
            + base[:9]
            + " "
            + ", ".join(k + "=" + v for k, v in row["checks"].items()),
        )
        row["posted"] = True
        d.save(name, row)
        print(num, head[:10], row["phase"], row["checks"], flush=True)
        return row


def main(force=False):
    with (d.STATE / "pr-poll.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        page = 1
        results = {}
        bases = {}
        refreshed = {}
        while True:
            rows = u.gh("repos/" + TARGET + f"/pulls?state=open&per_page=100&page={page}")
            for pr in sorted(rows, key=lambda r: r["number"]):
                try:
                    # GitHub may retain the base SHA from when the PR was created.
                    ref = pr["base"]["ref"]
                    if ref not in bases or time.time() - refreshed[ref] > 60:
                        bases[ref] = u.gh("repos/" + TARGET + "/git/ref/heads/" + quote(ref, safe="/"))[
                            "object"
                        ]["sha"]
                        refreshed[ref] = time.time()
                    d.save(
                        "prci.json", dict(at=d.now(), results=results, phase="running", current=pr["number"])
                    )
                    results[str(pr["number"])] = ensure(
                        pr["number"], pr["head"]["sha"], bases[ref], force=force
                    )["phase"]
                except Exception as exc:
                    results[str(pr["number"])] = type(exc).__name__
            if len(rows) < 100:
                break
            page += 1
        d.save(
            "prci.json",
            dict(
                at=d.now(),
                results=results,
                phase="ready" if all(x == "success" for x in results.values()) else "attention",
            ),
        )


if __name__ == "__main__":
    marker = d.STATE / "prci.force"
    force = marker.exists()
    if force:
        marker.unlink()
    main(force or "--force" in sys.argv)
