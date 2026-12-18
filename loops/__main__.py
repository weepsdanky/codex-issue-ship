"""Install or run a project controller. No target workflow or hosted runner is required."""

import argparse
import datetime as dt
import fcntl
import hashlib
import json
import os
import plistlib
import re
import subprocess as sp
import sys
import time
import tempfile
from pathlib import Path

import ship


def validate(args):
    for name in [args.source, args.target]:
        ship.require(
            re.fullmatch(r"[a-zA-Z0-9-]+/[a-zA-Z0-9_][a-zA-Z0-9._-]*", name),
            "Use OWNER/REPO",
        )
    if args.mode == "auto":
        ship.require(
            args.source.lower() != args.target.lower(),
            "Specify a separate fork with --target",
        )
        ship.require(args.allow and args.test, "Auto requires --allow and --test")
        for path in [*args.allow, args.tests]:
            ship.require(path and not path.startswith("/") and "//" not in path, "Invalid path")
            ship.validate_paths([path], [path])
        ship.require(args.tests.endswith("/"), "--tests must end in /")
        ship.require(re.fullmatch(r"[A-Za-z0-9][\w./:@-]*", args.image), "Invalid image")
        ship.require(
            re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]*[.]", args.prefix) and ".." not in args.prefix,
            "Invalid version prefix",
        )
        if args.deploy:
            hook = Path(args.deploy)
            ship.require(
                hook.is_absolute() and hook.is_file() and os.access(hook, os.X_OK),
                "Use absolute executable hook path",
            )
    else:
        ship.require(not args.deploy and args.release == "local", "Observation cannot deploy")


def install(args, d):
    args.target = args.target or args.source
    validate(args)
    ship.require(not d.CFG, "Already installed. Use start or choose another --home")
    source = ship.api(args.source)
    target = ship.api(args.target) if args.target != args.source else source
    ship.require(not source["private"] and not target["private"], "Public repositories only")
    login = ship.api_user()["login"]
    branch = args.branch or target["default_branch"]
    ship.git(None, "check-ref-format", "--branch", branch)
    ship.run("codex", "login", "status")
    boot = ship.ref(target["full_name"], branch)
    if args.mode == "auto":
        ship.require(
            target.get("parent", {}).get("id") == source["id"] and target["permissions"]["push"],
            "Expected writable fork of source",
        )
        ship.run("docker", "info", "--format", "{{.ServerVersion}}")
        if sp.run(
            ["docker", "image", "inspect", args.image],
            stdout=sp.DEVNULL,
            stderr=sp.DEVNULL,
        ).returncode:
            ship.run("docker", "pull", args.image, timeout=900)
    d.HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    ship.require(not any(d.HOME.iterdir()), "Choose a new empty --home")
    d.STATE.mkdir(mode=0o700, exist_ok=True)
    ship.require(not (d.HOME.stat().st_mode & 0o077), "Choose private --home (0700)")
    if args.mode == "auto":
        # No working tree. Fetch only the deployed branch, excluding remote tags.
        d.SRC.mkdir()
        d.git("init", "-q", "-b", branch)
        d.git(
            "remote",
            "add",
            "origin",
            "https://github.com/" + target["full_name"] + ".git",
        )
        d.git(
            "fetch",
            "--depth=1",
            "--no-tags",
            "origin",
            "refs/heads/" + branch + ":refs/remotes/origin/" + branch,
        )
        d.git("update-ref", "refs/heads/" + branch, boot)
    cfg = {k: v for k, v in vars(args).items() if k not in ("home", "command", "no_start")}
    cfg.update(
        branch=branch,
        login=login,
        source=source["full_name"],
        target=target["full_name"],
        boot=boot,
    )
    d.save("config.json", cfg)
    print("Installed", d.HOME, flush=True)
    if not args.no_start:
        service(d, True)


def service(d, start):
    key = "local.issue-ship." + hashlib.sha256(str(d.HOME).encode()).hexdigest()[:12]
    args = [sys.executable, "-u", "-m", "loops", "--home", str(d.HOME), "watch"]
    cwd = str(Path(__file__).resolve().parents[1])
    if sys.platform == "darwin":
        file = Path.home() / "Library/LaunchAgents" / (key + ".plist")
        domain = f"gui/{os.getuid()}"
        if file.exists():
            sp.run(["launchctl", "bootout", domain, str(file)], check=False)
            file.unlink()
        if start:
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(
                plistlib.dumps(
                    dict(
                        Label=key,
                        ProgramArguments=args,
                        WorkingDirectory=cwd,
                        EnvironmentVariables={"PATH": os.environ["PATH"]},
                        RunAtLoad=True,
                        KeepAlive=True,
                        ThrottleInterval=30,
                        StandardOutPath=str(d.HOME / "service.log"),
                        StandardErrorPath=str(d.HOME / "service.log"),
                    )
                )
            )
            ship.run("launchctl", "bootstrap", domain, str(file))
    else:
        file = Path.home() / ".config/systemd/user" / (key + ".service")
        if start:
            file.parent.mkdir(parents=True, exist_ok=True)

            def quote(s):
                return json.dumps(s, ensure_ascii=False).replace("%", "%%").replace("$", "$$")

            d.write(
                file,
                "[Unit]\nDescription=Issue Ship\n[Service]\nRestart=always\nRestartSec=30\nWorkingDirectory="
                + cwd.replace("%", "%%")
                + "\nEnvironment="
                + quote("PATH=" + os.environ["PATH"])
                + "\nExecStart="
                + " ".join(map(quote, args))
                + "\n[Install]\nWantedBy=default.target\n",
            )
            ship.run("systemctl", "--user", "daemon-reload")
            ship.run("systemctl", "--user", "enable", "--now", file.name)
        elif file.exists():
            ship.run("systemctl", "--user", "disable", "--now", file.name)
            file.unlink()
    print(key, "started" if start else "stopped")


def report(db, d, scheduled, save=False):
    from . import daily

    bounds = daily.window(dt.datetime.now(d.ZONE), scheduled)
    path = d.HOME / ("daily-" + bounds[1].date().isoformat() + ".md")
    if save and path.exists() and "待核实" not in path.read_text():
        return
    with db:
        db.execute("BEGIN")
        text = daily.report(db, *bounds, d.read("history.json", []))
    text += "\n## 生成时运行状态\n\n"
    for name in ["upstream", "review", "deploy", "reflect"]:
        row = d.read(name + ".json", {})
        text += f"- {name} {row.get('phase', '—')} {row.get('at', '')}\n"
    text += "- 社区 " + json.dumps(d.read("channels.json", {}), ensure_ascii=False) + "\n"
    text += "- 暂停标志 " + str([p for p in ("pause", "hold") if (d.STATE / p).exists()]) + "\n"
    if save:
        d.write(path, text)
    else:
        print(text)


def cycle(d, once):
    from . import deploy, feeds, loop, reflect, review
    from . import upstream as u

    with (d.STATE / "worker.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = u.connect()
        loop.setup(db)
        tasks = {
            "sync": (300, u.main),
            "deploy": (90, lambda: deploy.main(db)),
            "daily": (60, lambda: report(db, d, True, True)),
            "feeds": (1800, lambda: feeds.main(db)),
            "review": (300, lambda: review.main(db)),
        }
        if d.CFG["mode"] == "auto":
            tasks.update(
                loop=(60, lambda: loop.main(db)),
                reflect=(21600, lambda: reflect.audit(db)),
            )
        due = {}
        while True:
            failures = []
            for name, (period, fn) in tasks.items():
                if time.monotonic() < due.get(name, 0) or (name == "feeds" and (d.STATE / "pause").exists()):
                    continue
                due[name] = time.monotonic() + period
                try:
                    fn()
                    if name == "loop" and d.read("loop.json", {}).get("phase") == "merged":
                        deploy.main(db)
                        loop.main(db)
                    status = "ok"
                except Exception as e:
                    failures.append(name)
                    status = type(e).__name__
                    if isinstance(e, ship.Stop) and "failed (" not in str(e):
                        status += " " + str(e)[:140]
                    print(d.now(), name, status, flush=True)
                    due[name] = time.monotonic() + 60
                d.save("task-" + name + ".json", dict(at=d.now(), status=status))
            if once:
                ship.require(not failures, "Failed tasks " + str(failures))
                return
            time.sleep(5)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--home", default="~/.issue-ship")
    sub = p.add_subparsers(dest="command", required=True)
    i = sub.add_parser("install")
    i.add_argument("source")
    for key in ("target", "branch", "test", "deploy", "cheap-model", "guidance"):
        i.add_argument("--" + key)
    i.add_argument("--allow", action="append")
    i.add_argument("--tests", default="tests/")
    i.add_argument("--image", default="python:3.12-slim")
    i.add_argument("--mode", choices=["observe", "auto"], default="observe")
    i.add_argument("--release", choices=["local", "github"], default="local")
    i.add_argument("--prefix", default="ship-v0.1.")
    i.add_argument("--no-start", action="store_true")
    for cmd in ["once", "watch", "start", "stop", "status", "pause", "resume", "ci"]:
        sub.add_parser(cmd)
    sub.add_parser("report").add_argument("--scheduled", action="store_true")
    a = p.parse_args()
    os.environ["ISSUE_SHIP_HOME"] = str(Path(a.home).expanduser().resolve())
    from . import runtime as d

    try:
        if a.command == "install":
            return install(a, d)
        ship.require(d.CFG, "Install first")
        if a.command in ("start", "stop"):
            return service(d, a.command == "start")
        if a.command == "pause":
            return (d.STATE / "pause").touch()
        if a.command == "resume":
            return (d.STATE / "pause").unlink(missing_ok=True)
        if a.command == "status":
            print(d.TARGET, d.CFG["mode"], d.read("history.json", [])[-1:])
            for path in sorted(d.STATE.glob("task-*.json")):
                print(path.stem, path.read_text().strip())
            for flag in ("pause", "hold"):
                if (d.STATE / flag).exists():
                    print(flag)
            return
        if a.command == "report":
            from . import loop, upstream

            db = upstream.connect()
            loop.setup(db)
            return report(db, d, a.scheduled)
        if a.command == "ci":
            ship.require(d.CFG["mode"] == "auto", "No test command for observe")
            from .validate import checkout

            sha = d.git("rev-parse", d.REF)
            with tempfile.TemporaryDirectory(dir=d.HOME) as folder:
                root = Path(folder) / "clone"
                checkout(root, sha)
                ship.verify(root, sha, d.CFG)
            return
        cycle(d, a.command == "once")
    except ship.Stop as e:
        raise SystemExit(str(e)) from None


if __name__ == "__main__":
    main()
