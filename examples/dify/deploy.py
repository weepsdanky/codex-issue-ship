"""Local Dify release train. Only the fork's first-parent main, never upstream."""

import datetime
import fcntl
import gzip
import json
import os
import re
import shutil
import subprocess as sp
import tempfile
import time
import urllib.request
from pathlib import Path

HOME = Path.home() / "DifyShip"
SRC, STATE, REL = (HOME / n for n in ("source", "state", "releases"))
os.environ["COMPOSE_PROJECT_NAME"] = "difyship"
os.umask(0o077)
BOOT = "fa195a47817cec769033dc504f7459fe190b7edb"
URL = "http://127.0.0.1:8080"
BUILD = {
    "api": (
        "api/Dockerfile",
        ["api/", "skills/difyctl/", "dify-agent/"],
        ["api", "api_websocket", "worker", "worker_beat"],
    ),
    "web": (
        "web/Dockerfile",
        ["web/", "packages/", "e2e/package.json", "sdks/nodejs-client/package.json"],
        ["web"],
    ),
    "agent-backend": ("dify-agent/Dockerfile", ["dify-agent/"], ["agent_backend"]),
    "agent-local-sandbox": (
        "dify-agent-runtime/docker/Dockerfile",
        ["dify-agent-runtime/", "skills/difyctl/", "cli/"],
        ["local_sandbox"],
    ),
}
JS = ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml", "patches/"]


def now():
    return datetime.datetime.now().astimezone().isoformat(timespec="seconds")


def save(name, value):
    p = STATE / name
    tmp = p.with_suffix(".new")
    tmp.write_text(json.dumps(value, indent=2, ensure_ascii=False))
    tmp.replace(p)


def read(name, fallback=None):
    p = STATE / name
    return json.loads(p.read_text()) if p.exists() else fallback


def run(*args, timeout=120, capture=True, cwd=HOME):
    return sp.run(
        args, check=True, stdout=sp.PIPE if capture else None, text=True, timeout=timeout, cwd=cwd
    ).stdout


def git(*args):
    return run("git", "-C", SRC, *args).strip()


def compose_cmd(sha, *args):
    d = REL / sha
    return [
        "docker",
        "compose",
        "-p",
        "difyship",
        "-f",
        d / "docker/docker-compose.yaml",
        "-f",
        d / "override.json",
        *args,
    ]


def compose(sha, *args, **kwargs):
    return run(*compose_cmd(sha, *args), **kwargs)


def ensure_engine():
    try:
        run("docker", "info", "--format", "{{.ServerVersion}}", timeout=12)
        return
    except (sp.SubprocessError, OSError):
        run("open", "-gja", "Docker")
    for _ in range(36):
        time.sleep(5)
        try:
            run("docker", "info", "--format", "{{.ServerVersion}}", timeout=8)
            return
        except sp.SubprocessError:
            pass
    raise RuntimeError("Docker Desktop unavailable")


def healthy(sha):
    try:
        config = json.loads(compose(sha, "config", "--format", "json"))["services"]
        rows = [json.loads(s) for s in compose(sha, "ps", "--all", "--format", "json").splitlines() if s]
        good = {
            r["Service"]
            for r in rows
            if r["State"] == "running" and r.get("Health", "") in ("", "healthy", None)
        }
        for r in rows:
            service = r["Service"]
            expected = config.get(service, {}).get("labels", {}).get("local.difyship.revision")
            if expected and (
                expected != sha or "local.difyship.revision=" + sha not in r.get("Labels", "").split(",")
            ):
                good.discard(service)
        missing = set(config) - {"init_permissions"} - good
        if missing:
            return False, "waiting: " + ",".join(sorted(missing))
        with urllib.request.urlopen(URL + "/console/api/setup", timeout=8) as res:
            step = json.load(res)["step"]
        if step not in ("finished", "not_started"):
            return False, "unknown API response"
        with urllib.request.urlopen(
            URL + "/install" if step == "not_started" else URL + "/signin", timeout=10
        ) as res:
            if res.status != 200 or b"<html" not in res.read(16384).lower():
                return False, "Web unavailable"
        return True, step
    except Exception as e:
        return False, type(e).__name__ + ": " + str(e)[:160]


def export(sha, path, *parts):
    path.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryFile(dir=HOME) as f:
        sp.run(["git", "-C", SRC, "archive", sha, *parts], stdout=f, check=True)
        f.seek(0)
        sp.run(["tar", "-xf", "-", "-C", path], stdin=f, check=True)


def impacted(kind, changed):
    paths = BUILD[kind][1] + (JS if kind in ("web", "agent-local-sandbox") else []) + [".dockerignore"]
    return any(any(p.startswith(r) if r.endswith("/") else p == r for r in paths) for p in changed)


def python_layer(changed, sha, previous):
    # Existing, tracked Python modules only. Rebuild from source for dependencies or a changed layout.
    paths = [p for p in changed if impacted("api", [p])]
    if (
        not paths
        or len(paths) > 4
        or not re.fullmatch(r"(?:langgenius/dify-api|difyship-api):[a-f0-9]{40}", previous)
    ):
        return False
    for p in paths:
        if not re.fullmatch(r"api/(?:core/rag/splitter|services|utils|libs)/[a-zA-Z0-9_/]+[.]py", p):
            return False
        if not git("ls-tree", sha, p).startswith("100644 blob") or not git(
            "ls-tree", sha + "^", p
        ).startswith("100644 blob"):
            return False
    return paths


def web_candidate(tree):
    proof = read("web-proof-" + tree + ".json", {})
    if not proof:
        return None
    image = proof["image"]
    if proof["tree"] != tree or not re.fullmatch("sha256:[0-9a-f]{64}", image):
        raise RuntimeError("Invalid web image proof")
    if (
        run(
            "docker", "image", "inspect", "--format", '{{index .Config.Labels "local.difyship.tree"}}', image
        ).strip()
        != tree
    ):
        raise RuntimeError("Mismatched web image")
    return image


def stage(sha, last):
    folder = REL / sha
    if not (folder / "docker/docker-compose.yaml").exists():
        export(sha, folder, "docker")
    env = folder / "docker/.env"
    if not env.is_symlink():
        if env.exists():
            raise RuntimeError("Unexpected tracked .env")
        env.symlink_to(STATE / "live.env")
    services = {}
    if not last:
        if sha != BOOT:
            raise RuntimeError("Unexpected initial revision")
        services = read("initial.json")["services"]
    else:
        changed = git("diff", "--name-only", "--no-renames", last["sha"], sha).splitlines()
        old = json.loads((REL / last["sha"] / "override.json").read_text())["services"]
        with tempfile.TemporaryDirectory(dir=HOME) as temp:
            ctx = Path(temp)
            for kind, (dockerfile, _, names) in BUILD.items():
                image = old[names[0]]["image"]
                if impacted(kind, changed):
                    previous = image
                    image = f"difyship-{kind}:{sha}"
                    if kind == "web":
                        tree = git("rev-parse", sha + "^{tree}")
                        built = web_candidate(tree)
                        if not built and all(
                            re.fullmatch(
                                r"web/utils/[a-zA-Z0-9_/-]+[.]ts|scripts/test_regression_[0-9]+[.]py", path
                            )
                            for path in changed
                        ):
                            import web_stage

                            web_stage.build_main(sha, tree)
                            built = web_candidate(tree)
                            if not built:
                                raise RuntimeError("Missing smoke-tested web build")
                        if built:
                            run("docker", "tag", built, image)
                            services["web"] = {"image": image, "environment": {"COMMIT_SHA": sha}}
                            continue
                    files = python_layer(changed, sha, previous) if kind == "api" else None
                    if files:
                        with tempfile.TemporaryDirectory(dir=HOME) as isolated:
                            patch = Path(isolated)
                            export(sha, patch, *files)
                            for path in files:
                                (patch / path).chmod(0o644)
                            recipe = (
                                "FROM "
                                + previous
                                + "\n"
                                + "".join("COPY --chown=dify:dify " + p + " /app/" + p + "\n" for p in files)
                                + "ENV COMMIT_SHA="
                                + sha
                                + "\n"
                            )
                            (patch / "Dockerfile").write_text(recipe)
                            run(
                                "docker",
                                "build",
                                "--network=none",
                                "--label",
                                "local.difyship.managed=true",
                                "-t",
                                image,
                                ".",
                                cwd=patch,
                                timeout=600,
                                capture=False,
                            )
                        for name in names:
                            services[name] = {"image": image}
                        continue
                    if not (ctx / ".dockerignore").exists():
                        export(sha, ctx)
                    # Build only the archived commit. No credentials or persistent data enter this context.
                    run(
                        "docker",
                        "build",
                        "--progress=plain",
                        "--label",
                        "local.difyship.managed=true",
                        "--build-arg",
                        "COMMIT_SHA=" + sha,
                        "-f",
                        dockerfile,
                        "-t",
                        image,
                        ".",
                        cwd=ctx,
                        timeout=5400,
                        capture=False,
                    )
                for s in names:
                    services[s] = {"image": image}
    out = folder / "override.json"
    for s in services:
        services[s]["labels"] = {"local.difyship.revision": sha}
    for name in BUILD["api"][2]:
        services[name]["environment"] = {"PLUGIN_REMOTE_INSTALL_PORT": "15003"}
    out.write_text(json.dumps({"services": services}, indent=2))
    merged = json.loads(compose(sha, "config", "--format", "json"))["services"]
    for name, s in merged.items():
        if s.get("privileged") or s.get("network_mode") == "host" or s.get("devices") or s.get("cap_add"):
            raise RuntimeError("Review privileges for " + name)
        for port in s.get("ports", []):
            if port.get("host_ip") != "127.0.0.1":
                raise RuntimeError("Only loopback bindings allowed")
        for v in s.get("volumes", []):
            if v["type"] != "bind":
                continue
            src = Path(v["source"])
            if src.is_relative_to(folder / "docker/volumes"):
                src = HOME / "volumes" / src.relative_to(folder / "docker/volumes")
                services.setdefault(name, {}).setdefault("volumes", []).append(dict(v, source=str(src)))
            if not (
                src.resolve().is_relative_to(HOME / "volumes")
                or src.resolve().is_relative_to(folder / "docker")
            ):
                raise RuntimeError("Unexpected bind mount for " + name)
    out.write_text(json.dumps({"services": services}, indent=2))
    compose(sha, "config", "--quiet")


def backup(last):
    path = HOME / "backups" / (last["version"] + ".sql.gz")
    if path.exists():
        return
    cmd = compose_cmd(last["sha"], "exec", "-T", "db_postgres", "pg_dumpall", "-U", "postgres")
    tmp = path.with_suffix(".tmp")
    try:
        with tmp.open("wb") as output, sp.Popen(cmd, stdout=sp.PIPE, cwd=HOME) as proc:
            try:
                sp.run(["gzip", "-c"], stdin=proc.stdout, stdout=output, timeout=900, check=True)
                if proc.wait(timeout=15):
                    raise RuntimeError("pg_dumpall failed")
            finally:
                if proc.poll() is None:
                    proc.kill()
        with gzip.open(tmp, "rb") as data:
            tail = b""
            while chunk := data.read(1024**2):
                tail = (tail + chunk)[-4096:]
        if b"PostgreSQL database cluster dump complete" not in tail:
            raise RuntimeError("Incomplete pg_dumpall")
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    for f in sorted(path.parent.glob("mini-v*.sql.gz"), key=lambda p: p.stat().st_mtime)[:-7]:
        f.unlink()


def start(sha):
    compose(sha, "up", "-d", "--no-build", "--pull", "missing", capture=False, timeout=1200)
    for _ in range(75):
        ok, reason = healthy(sha)
        if ok:
            return
        print(now(), reason, flush=True)
        time.sleep(6)
    raise RuntimeError("Dify failed health check: " + reason)


def record(sha, history):
    ver = "mini-v0.1." + str(len(history) + 1)
    tag = git("tag", "--list", ver)
    if not tag:
        git("tag", ver, sha)
    if git("rev-parse", "refs/tags/" + ver) != sha:
        raise RuntimeError("Version collision")
    row = dict(version=ver, sha=sha, at=now(), title=git("show", "-s", "--format=%s", sha)[:200])
    history.append(row)
    save("history.json", history)
    print("Deployed", row, flush=True)
    return row


def deploy(sha, history):
    last = history[-1] if history else None
    if shutil.disk_usage(HOME).free < 10 * 1024**3:
        raise RuntimeError("Under 10 GiB free")
    if last:
        import local_ci, sys

        local_ci.gate(sys.modules[__name__], sha, last["sha"])
    stage(sha, last)
    if last:
        backup(last)
    try:
        start(sha)
    except Exception:
        if last:
            print("Restoring previous application images. Database is not downgraded.", flush=True)
            start(last["sha"])
        raise
    return record(sha, history)


def cleanup(history):
    keep = {row["sha"] for row in history[-3:]}
    for row in history[:-3]:
        if row["sha"] not in keep and (REL / row["sha"]).is_dir():
            shutil.rmtree(REL / row["sha"])
    images = set()
    for sha in keep:
        spec = json.loads((REL / sha / "override.json").read_text())
        images.update(s.get("image") for s in spec["services"].values())
    for im in run(
        "docker",
        "image",
        "ls",
        "--filter",
        "label=local.difyship.managed=true",
        "--format",
        "{{.Repository}}:{{.Tag}}",
    ).splitlines():
        if im.startswith("difyship-") and im not in images:
            sp.run(["docker", "image", "rm", im], timeout=90)


def main():
    with (STATE / "deploy.lock").open("a") as lock:
        run_locked(lock)


def run_locked(lock):
    fcntl.flock(lock, fcntl.LOCK_EX)
    history = read("history.json", [])

    def status(phase, **extra):
        save("deploy.json", dict(phase=phase, at=now(), **extra))

    try:
        ensure_engine()
        if not history:
            todo = [BOOT]
        else:
            last = history[-1]["sha"]
            if not healthy(last)[0]:
                status("recovering", sha=last)
                start(last)
            git("fetch", "--quiet", "--no-tags", "origin", "refs/heads/main:refs/remotes/origin/main")
            git("merge-base", "--is-ancestor", last, "origin/main")
            todo = git("rev-list", "--reverse", "--first-parent", last + "..origin/main").splitlines()
        for sha in todo:
            status("building", sha=sha)
            deploy(sha, history)
            cleanup(history)
        status("ready", sha=history[-1]["sha"])
    except Exception as e:
        status("error", error=str(e)[:320])
        raise


if __name__ == "__main__":
    main()
