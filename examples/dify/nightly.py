"""Full trusted-main suite in a separate VM. No host Docker socket, credentials or home mounts."""

from contextlib import contextmanager
import datetime as dt
import fcntl
import os
import re
import tarfile
import tempfile
import io
import shutil
import subprocess as sp
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo
import deploy as d

VM = "dify-ci"
TOOLS = d.HOME / "ci-tools"
LIMA = TOOLS / "bin/limactl"
JOBS = [
    ("tools", 120),
    ("api-deps", 1500),
    *((f"pg {v}", 480) for v in ("15", "16", "17", "18")),
    *((f"mysql {v}", 700) for v in ("8.0", "8.4")),
    ("web-deps", 1200),
    ("e2e-support", 400),
    ("browsers", 1100),
    ("e2e-build", 1800),
    *((f"chromium {n}", 2600) for n in range(1, 4)),
    ("webkit", 2100),
    ("accessibility", 2000),
    ("external", 2400),
    *((f"pg-containers {v}", 1300) for v in ("15", "16", "17", "18")),
    *((f"mysql-containers {v}", 4500) for v in ("8.0", "8.4")),
    ("agent", 1200),
    ("api-plan", 180),
    ("api-unit 1", 2400),
    ("api-unit 2", 2400),
    ("controllers", 1400),
    ("api-integration", 1800),
    *((f"web-unit {i}", 1800) for i in range(1, 5)),
    ("web-browser 1", 1200),
    ("web-browser 2", 1200),
    ("ui", 1000),
    ("docs", 900),
    ("cli", 900),
    ("cli-e2e", 1000),
    ("sdk", 600),
    ("sandbox", 900),
    ("sandbox-integration", 1200),
    ("knowledge", 1200),
    ("api-style", 600),
    ("api-types", 900),
    ("api-guards", 700),
    ("type-coverage", 900),
    ("knowledge-vectors", 1000),
    ("agent-style", 500),
    ("web-style", 700),
    ("ts-style", 1200),
    ("web-knip", 1200),
    *(
        (f"vdb {v}", 900)
        for v in (
            "weaviate",
            "qdrant",
            "couchbase-server couchbase",
            "etcd,minio,milvus-standalone milvus",
            "pgvecto-rs",
            "pgvector",
            "chroma",
            "elasticsearch",
            "oceanbase",
        )
    ),
]


def dependencies(task):
    op = task.split()[0]
    if op in ("chromium", "webkit", "accessibility", "external"):
        return ["api-deps", "e2e-build", "browsers"]
    if op in (
        "e2e-build",
        "e2e-support",
        "browsers",
        "web-unit",
        "web-browser",
        "ui",
        "docs",
        "cli",
        "cli-e2e",
        "sdk",
        "web-style",
        "ts-style",
        "web-knip",
    ):
        return ["web-deps"]
    if op == "api-unit":
        return ["api-plan"]
    if op in (
        "pg",
        "mysql",
        "pg-containers",
        "mysql-containers",
        "api-plan",
        "controllers",
        "api-integration",
        "knowledge",
        "api-style",
        "api-types",
        "api-guards",
        "type-coverage",
        "knowledge-vectors",
        "vdb",
    ):
        return ["api-deps"]
    return []


def vm_args(*args):
    return [str(LIMA), "shell", "--workdir", "/tmp", VM, *args]


def boot():
    env = dict(os.environ, PATH=str(TOOLS / "bin") + ":" + os.environ["PATH"])
    state = sp.check_output(
        [LIMA, "list", VM, "--format", "{{.Status}}"], text=True, timeout=25, env=env
    ).strip()
    if state != "Running":
        sp.run([LIMA, "start", "-y", VM], timeout=300, check=True, env=env)
    sp.run(
        vm_args(
            "bash", "-c", 'test "$(hostname -s)" = lima-dify-ci && test -f ~/ci.env && ! mountpoint -q /Users'
        ),
        check=True,
        timeout=40,
    )


def upload(name):
    with Path(__file__).with_name(name).open("rb") as src:
        sp.run(
            vm_args("bash", "-c", f"cat > ~/{name}.new && mv ~/{name}.new ~/{name}"),
            stdin=src,
            timeout=60,
            check=True,
        )


IMPORT_SNAPSHOT = """
    mkdir -p ~/work; cd ~/work
    git init -q -b main
    git reset --quiet --hard HEAD 2>/dev/null || true
    rm -f api/.env docker/middleware.env
    # Use the old .gitignore while removing generated files. Preserve root-owned
    # middleware volumes until the guest's reset routine takes over.
    git clean -ffdq -e node_modules -e .venv -e docker/volumes/
    git ls-files -z | xargs -0 -r rm -f --
    cp -a ~/stage/. .
    (cd ~/stage && find . -mindepth 1 -delete)
    git add -A
    if [ "$(git log -1 --format=%s 2>/dev/null || true)" != "$1" ] || ! git diff --cached --quiet; then
        # Import an immutable snapshot without running developer hooks that rewrite it.
        # Style checks run separately and must never prevent the remaining suites.
        parent=()
        if git rev-parse --verify HEAD >/dev/null 2>&1; then parent=(-p HEAD); fi
        commit=$(git -c user.name=CI -c user.email=local@example.invalid commit-tree "$(git write-tree)" "${parent[@]}" -m "$1")
        git update-ref HEAD "$commit"
    fi
    """


class WorkerError(RuntimeError):
    """Infrastructure failure, never evidence for a code repair."""


def guard(action, *args, log=None, timeout=180):
    cmd = vm_args("bash", "-c", 'exec sudo -n -H -u "$USER" python3 - "$@"', "guard", action, *args)
    with Path(__file__).with_name("guest_guard.py").open("rb") as src:
        result = sp.run(cmd, stdin=src, stdout=log or sp.PIPE, stderr=sp.STDOUT, timeout=timeout)
    if result.returncode == 75:
        raise WorkerError("guest-disk")
    if action == "release" and result.returncode:
        raise WorkerError("web-build-failed")
    if result.returncode in (76, 255) or (action != "run" and result.returncode):
        if result.stdout:
            print(result.stdout[-500:].decode(errors="replace"), flush=True)
        raise WorkerError("guest-cleanup")
    if action == "run":
        return result.returncode
    if action in ("start", "finish", "resume"):
        return round(int(result.stdout.strip()) / 1024**3, 2)


@contextmanager
def worker(row=None, resume=False):
    boot()
    try:
        space = guard("resume" if resume else "start")
        if row is not None:
            row.setdefault("guest_start_GiB", space)
        if shutil.disk_usage(d.HOME).free < 14 * 1024**3:
            raise WorkerError("host-disk")
        yield
    finally:
        space = guard("finish")
        if row is not None:
            row["guest_end_GiB"] = space


def prepare(sha):
    for name in ["guest_step.py", "guest_ci.sh"]:
        upload(name)
    # The temporary staging directory and checkout exist only on the disposable guest disk.
    with sp.Popen(["git", "-C", d.SRC, "archive", sha], stdout=sp.PIPE) as p:
        sp.run(
            vm_args("bash", "-ec", "mkdir -p ~/stage; cd ~/stage; find . -mindepth 1 -delete; tar xf -"),
            stdin=p.stdout,
            check=True,
            timeout=260,
        )
        if p.wait(timeout=20):
            raise RuntimeError("archive failed")
    sp.run(
        vm_args(
            "bash",
            "-ec",
            IMPORT_SNAPSHOT,
            "sync",
            sha,
        ),
        check=True,
        timeout=240,
    )


def results(log):
    """Extract only aggregate counts. Never include raw tool output in reports."""
    from collections import Counter

    counts = Counter()
    with log.open(errors="replace") as src:
        for line in src:
            line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
            node = re.match(r"^ℹ (pass|fail|skipped) (\d+)$", line)
            if node and int(node[2]):
                counts[{"pass": "passed", "fail": "failed", "skipped": "skipped"}[node[1]]] += int(node[2])
            if log.name == "e2e-support.log" and re.match(r"^\d+ scenarios? ", line):
                counts["dry-run"] += int(line.split()[0])
                continue
            if (
                re.match(r"^=+ .* in [0-9.]+s", line)
                or re.match(r"^\d+ scenarios? \(", line)
                or re.match(r"^Tests\s+\d+", line)
            ):
                for n, label in re.findall(r"(\d+) (passed|failed|skipped|errors?|pending)\b", line):
                    counts[label] += int(n)
    return ", ".join(f"{n} {label}" for label, n in counts.items())


def execute(task, seconds, log):
    # Database fixtures and web builds can each consume most of the 6 GiB VM.
    if task.split()[0] in {
        "pg-containers",
        "mysql-containers",
        "api-unit",
        "api-integration",
        "knowledge-vectors",
        "vdb",
        "sandbox-integration",
        "e2e-build",
        "web-deps",
        "web-unit",
        "web-browser",
        "chromium",
        "webkit",
        "accessibility",
        "external",
        "ui",
        "docs",
        "ts-style",
        "web-style",
        "web-knip",
    }:
        with (d.STATE / "web-ci.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            return run_task(task, seconds, log)
    return run_task(task, seconds, log)


def run_task(task, seconds, log):
    with log.open("wb") as f:
        try:
            code = guard("run", str(seconds), *task.split(), log=f, timeout=seconds + 240)
        except sp.TimeoutExpired as exc:
            raise WorkerError("guest-unreachable") from exc
    return {0: "passed", 78: "unconfigured", 124: "timeout", 137: "failed"}.get(code, "failed"), code


def complete(row):
    return "passed" if all(j["status"] == "passed" for j in row["jobs"].values()) else "attention"


def incremental(group, root, files):
    with (d.STATE / "web-ci.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            boot()
            guard("pr")
        except sp.SubprocessError as exc:
            raise WorkerError("guest-unreachable") from exc
        try:
            return run_incremental(group, root, files)
        except sp.SubprocessError as exc:
            raise WorkerError("guest-unreachable") from exc
        finally:
            guard("pr-end")


def run_incremental(group, root, files):
    """Send only tracked files over stdin. No test code runs in the guest shell."""

    upload("pr_guest.sh")
    suites = set()
    if group == "web":
        for path in files:
            if path.startswith("web/"):
                suites.add("web")
            if path.startswith("sdks/"):
                suites.add("sdk")
            if path.startswith("cli/"):
                suites.add("cli")
            if path.startswith("packages/"):
                suites.update(["web", "ui"])
            if path.startswith("e2e/"):
                suites.add("e2e")
        if not suites:
            suites.update(["web", "sdk", "ui", "e2e", "cli"])
    with tempfile.TemporaryFile() as data:
        with tarfile.open(fileobj=data, mode="w") as tar:
            for path in root.rglob("*"):
                rel = path.relative_to(root)
                if (
                    group == "go"
                    and rel.parts[0] != "dify-agent-runtime"
                    and not str(rel).startswith("skills/difyctl/")
                ):
                    continue
                if "node_modules" in rel.parts or path.is_symlink() or not path.is_file():
                    continue
                if str(rel) in (".ci-input", ".ci-style"):
                    continue
                tar.add(path, arcname=str(rel), recursive=False)
            data_paths = "".join(
                x[4:] + "\0"
                for x in files
                if x.startswith("web/") and x.endswith((".ts", ".tsx", ".js", ".jsx"))
            ).encode()
            info = tarfile.TarInfo(".ci-input")
            info.size = len(data_paths)
            tar.addfile(info, io.BytesIO(data_paths))
            lint_paths = "".join(
                "./" + x + "\0"
                for x in files
                if x.startswith(("web/", "packages/", "e2e/", "cli/", "sdks/"))
                and x.endswith((".ts", ".tsx", ".js", ".jsx"))
                and (root / x).is_file()
            ).encode()
            info = tarfile.TarInfo(".ci-style")
            info.size = len(lint_paths)
            tar.addfile(info, io.BytesIO(lint_paths))
        data.seek(0)
        # Shared web utilities can have thousands of dependent spec files.
        limit = 5400 if "web" in suites else 1100
        result = sp.run(
            vm_args(
                "bash",
                "-c",
                'exec timeout -k 15s "$1" bash "$HOME/pr_guest.sh" "${@:2}"',
                "pr",
                str(limit),
                group,
                *sorted(suites),
            ),
            stdin=data,
            capture_output=True,
            timeout=limit + 50,
        )
        if not result.returncode:
            raw = re.sub(r"\x1b\[[0-9;]*m", "", result.stdout.decode(errors="replace"))
            counts = re.findall(r"(?m)^\s*Tests\s+(\d+) passed", raw)
            if counts:
                print("Incremental", group, "tests passed by command:", ",".join(counts), flush=True)
        if result.returncode:
            # Only keep bounded, non-executable diagnostics on the operator machine.
            tail = (result.stdout[-64000:] + result.stderr[-64000:]).decode(errors="replace")
            safe = re.sub(r"\x1b\[[0-9;]*m", "", tail)
            safe = "".join(c for c in safe if c.isprintable() or c in "\n\t")
            folder = d.HOME / "logs" / "incremental"
            folder.mkdir(exist_ok=True, parents=True)
            for old in sorted(folder.glob("failure-*.log"))[:-19]:
                old.unlink(missing_ok=True)
            (folder / f"failure-{time.time_ns()}.log").write_text(safe)
            raise RuntimeError("container-exit-" + str(result.returncode))


def main(manual=False):
    folder = d.HOME / "logs/nightly"
    folder.mkdir(exist_ok=True, parents=True)
    with (d.STATE / "nightly.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if manual:
                return
            # launchd delivers a calendar event only once. Wait for a repair using the VM.
            fcntl.flock(lock, fcntl.LOCK_EX)
        today = dt.datetime.now(ZoneInfo("Asia/Shanghai"))
        day = today.date().isoformat()
        key = "nightly-" + day + ".json"
        old = d.read(key, {})
        if not manual and (today.hour < 1 or (old.get("phase") in ("passed", "attention"))):
            return
        start = time.time()
        sha = d.git("rev-parse", "origin/main")
        if not re.fullmatch("[0-9a-f]{40}", sha):
            raise ValueError("invalid main")
        # A same-day continuation stays on its tested commit even after another PR ships.
        if not manual and old.get("phase") == "running" and old.get("day") == day:
            previous = old.get("sha", "")
            if re.fullmatch("[0-9a-f]{40}", previous) and previous != sha:
                d.git("merge-base", "--is-ancestor", previous, sha)
                sha = previous
        dest = folder / (day + "-" + today.strftime("%H%M%S"))
        dest.mkdir(exist_ok=True)
        row = dict(
            day=day,
            sha=sha,
            started=d.now(),
            phase="running",
            logs=str(dest),
            jobs={name: dict(status="waiting") for name, _ in JOBS},
        )

        restart = old.get("phase") == "error" and not any(
            item["status"] == "passed" for item in old.get("jobs", {}).values()
        )
        if old and (manual or restart or old.get("sha") != sha):
            if old.get("phase") == "running":
                old["phase"] = "interrupted"
                for stopped in old["jobs"].values():
                    if stopped["status"] == "running":
                        stopped["status"] = "interrupted"
            d.save(f"nightly-history-{day}-{int(time.time())}.json", old)
        resume = (
            not manual and not restart and old.get("sha") == sha and old.get("phase") in ("running", "error")
        )
        if resume:
            if "guest_start_GiB" in old:
                row["guest_start_GiB"] = old["guest_start_GiB"]
            row["started"] = old["started"]
            start = dt.datetime.fromisoformat(row["started"]).timestamp()
            dest = Path(old["logs"])
            row["logs"] = str(dest)
            for name, item in old["jobs"].items():
                if item["status"] == "passed" and name in row["jobs"]:
                    row["jobs"][name] = item

        def save():
            row.update(at=d.now(), seconds=int(time.time() - start))
            d.save(key, row)
            d.save("nightly.json", row)

        save()
        try:
            for path in folder.iterdir():
                if (
                    re.fullmatch(r"\d{4}-\d\d-\d\d-\d{6}", path.name)
                    and path.stat().st_mtime < start - 14 * 86400
                ):
                    shutil.rmtree(path)
            with worker(row, resume):
                if resume:
                    resume = (
                        sp.run(
                            vm_args(
                                "bash",
                                "-c",
                                'test "$(git -C ~/work log -1 --format=%s)" = "$1" && git -C ~/work diff --quiet HEAD',
                                "verify",
                                sha,
                            ),
                            timeout=30,
                        ).returncode
                        == 0
                    )
                    if not resume:
                        row["jobs"] = {name: dict(status="waiting") for name, _ in JOBS}
                    elif (
                        row["jobs"].get("e2e-build", {}).get("status") == "passed"
                        and sp.run(
                            vm_args(
                                "bash",
                                "-ec",
                                "test -s ~/work/web/.next/e2e-web-build.sha256 && test -s ~/work/web/.next/BUILD_ID",
                            ),
                            timeout=25,
                        ).returncode
                    ):
                        # setup.ts also verifies the source fingerprint before reusing the build.
                        row["jobs"]["e2e-build"] = dict(status="waiting")
                if resume:
                    for file in ["guest_ci.sh", "guest_step.py"]:
                        upload(file)
                else:
                    prepare(sha)
                for name, seconds in JOBS:
                    item = row["jobs"][name]
                    if item["status"] == "passed":
                        continue
                    if (
                        name == "external"
                        and sp.run(vm_args("bash", "-c", "test -s ~/external.env"), timeout=25).returncode
                    ):
                        item.update(status="unconfigured")
                        save()
                        continue
                    blocked = [p for p in dependencies(name) if row["jobs"][p]["status"] != "passed"]
                    if blocked:
                        item.update(status="blocked", reason=",".join(blocked))
                        save()
                        continue
                    if shutil.disk_usage(d.HOME).free < 13 * 1024**3:
                        raise RuntimeError("host-disk")
                    print(d.now(), name, flush=True)
                    item.update(status="running", at=d.now())
                    save()
                    tick = time.time()
                    filename = name.replace(" ", "-") + ".log"
                    if (dest / filename).exists():
                        (dest / filename).rename(dest / (filename + "." + str(int(time.time()))))
                    phase, code = execute(name, seconds, dest / filename)
                    item.update(status=phase, code=code, seconds=int(time.time() - tick), log=filename)
                    if phase in ("passed", "failed"):
                        summary = results(dest / filename)
                        if summary:
                            item["summary"] = summary
                    save()
            row["phase"] = complete(row)
        except Exception as e:
            reason = str(e) if isinstance(e, RuntimeError) else type(e).__name__
            for job in row["jobs"].values():
                if job["status"] == "running":
                    job.update(status="interrupted", reason=reason)
            row.update(phase="error", error=reason)
            raise
        finally:
            save()


if __name__ == "__main__":
    main("--now" in sys.argv)
