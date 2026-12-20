"""Streamed on stdin so a full worker disk cannot prevent recovery. Linux guest only."""

import fcntl
import os
import re
import shutil
import signal
import socket
import subprocess as sp
import sys
from pathlib import Path

HOME = Path.home()
GIB = 1024**3
PROJECTS = {"difyci", "dify-ci-knowledge", "dify-pytest-middleware", "dify-pytest-vdb", "dify-ci-e2e"}
PRESSURE = 75
CLEANUP_ERROR = 76


def docker(*args):
    return sp.check_output(["docker", *args], timeout=45, text=True).splitlines()


def reclaim(kind, pr=False):
    # Only remove objects owned by the selected lane. Never prune all guest images or volumes.
    key = "Name" if kind == "volume" else "ID"
    fmt = "{{." + key + '}} {{.Label "org.testcontainers"}}|{{.Label "com.docker.compose.project"}}'
    if kind == "container":
        fmt += '|{{.Names}}|{{.Label "local.difyship.pr"}}'
    flags = ["-a"] if kind == "container" else []
    ids = []
    for row in docker(kind, "ls", *flags, "--format", fmt):
        ident, labels = row.split(" ", 1)
        tc, project, *extra = labels.split("|")
        if pr:
            owned = extra[1] == "true" and re.fullmatch(r"pr-ci-\d+", extra[0])
        else:
            owned = tc == "true" or project in PROJECTS
            if extra and re.fullmatch(r"sandbox-rt-\d+(-noiso)?", extra[0]):
                owned = True
        if owned:
            ids.append(ident)
    if ids:
        docker(kind, "rm", *(["-fv"] if kind == "container" else []), *ids)


def remove(*paths):
    for path in paths:
        # No traversal through symlinked parents, even in the disposable checkout.
        if path.parent.resolve() != path.parent:
            raise ValueError("unexpected symlink in CI path")
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.exists():
            shutil.rmtree(path)


def cleanup(final=False):
    work = HOME / "work"
    remove(
        work / "packages/dify-ui/.vitest-browser/traces",
        work / "web/.vitest-browser/traces",
        work / "e2e/test-results",
        work / "e2e/playwright-report",
        work / "e2e/seed-report",
    )
    if final:
        remove(
            HOME / "stage",
            work / "web/.next",
            work / "packages/dify-ui-docs/dist",
            work / "test-results",
            work / ".hypothesis",
            HOME / ".cache/pnpm/v12/metadata-full",
            HOME / ".cache/pnpm/v12/metadata-full-filtered",
        )
    for kind in ("container", "network", "volume"):
        reclaim(kind)
    # Some disposable middleware files are root-owned. Do not traverse a checkout symlink.
    volumes = work / "docker/volumes"
    disposable = [
        volumes / suffix for suffix in ("db/data", "mysql/data", "redis/data", "plugin_daemon", "weaviate")
    ]
    for path in (HOME / "tmp-ci", Path("/tmp").resolve() / "dify-storage", *disposable):
        if path.parent.resolve() != path.parent:
            raise ValueError("unexpected symlink in CI path")
        sp.run(["sudo", "-n", "rm", "-rf", "--one-file-system", "--", path], check=True, timeout=30)
    if final:
        if free() < 5 * GIB:
            remove(HOME / ".cache/go-build", HOME / ".cache/uv")
            docker("builder", "prune", "-f", "--keep-storage", "512MB")
        os.sync()
        sp.run(["sudo", "-n", "fstrim", "/"], timeout=45, check=True)


def free():
    return shutil.disk_usage("/").free


def run(seconds, args):
    # timeout forwards TERM to the whole process group and enforces the wall-clock limit.
    with sp.Popen(
        ["timeout", "-k", "20s", seconds, "bash", HOME / "guest_ci.sh", *args],
        stdin=sp.DEVNULL,
        start_new_session=True,
    ) as proc:
        try:
            while True:
                try:
                    return proc.wait(timeout=2)
                except sp.TimeoutExpired:
                    if free() < 2 * GIB:
                        print("guest-disk: stopping job below 2 GiB", flush=True)
                        return PRESSURE
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=10)
                except sp.TimeoutExpired:
                    os.killpg(proc.pid, signal.SIGKILL)
                    proc.wait()


def main(action, *args):
    if (
        socket.gethostname().split(".")[0] != "lima-dify-ci"
        or os.path.ismount("/Users")
        or not (HOME / "ci.env").is_file()
        or os.getenv("DOCKER_HOST")
        or docker("context", "show") != ["default"]
    ):
        raise RuntimeError("not the isolated CI guest")
    if action == "release-reset":
        # Dedicated checkout, serialized with browser and incremental tasks on the host.
        remove(HOME / "release-web")
        os.sync()
        sp.run(["sudo", "-n", "fstrim", "/"], timeout=45, check=True)
        return 0
    if action == "release":
        if free() < 5 * GIB:
            return PRESSURE
        return run("1800", ["release-web"])
    if action in ("pr", "pr-end"):
        reclaim("container", pr=True)
        return PRESSURE if action == "pr" and free() < 3 * GIB else 0
    # Also protect against an orphaned remote task if the host loses its SSH session.
    fd = os.open(HOME, os.O_RDONLY)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    try:
        if action in ("start", "finish", "resume"):
            cleanup(final=action != "resume")
            print(free(), flush=True)
            return PRESSURE if action != "finish" and free() < 5 * GIB else 0
        if action != "run" or len(args) < 2:
            raise ValueError("invalid CI operation")
        if free() < 4 * GIB:
            cleanup()
            if free() < 4 * GIB:
                return PRESSURE
        transient = args[1] in ("knowledge-vectors", "vdb", "sandbox-integration")
        if transient:
            before = set(docker("image", "ls", "-q", "--no-trunc"))
        try:
            return run(args[0], args[1:])
        finally:
            cleanup()
            if transient:
                for image in set(docker("image", "ls", "-q", "--no-trunc")) - before:
                    docker("image", "rm", image)
            if args[1] == "sandbox-integration":
                docker("builder", "prune", "-f", "--keep-storage", "512MB")
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        sys.exit(main(*sys.argv[1:]))
    except Exception as exc:
        print("guest guard:", type(exc).__name__, str(exc)[:300], file=sys.stderr)
        sys.exit(CLEANUP_ERROR)
