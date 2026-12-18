"""Private per-project state. Each invocation serves a single project."""

import datetime
import json
import os
import subprocess as sp
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

import ship

HOME = Path(os.environ.get("ISSUE_SHIP_HOME", Path.home() / ".issue-ship")).resolve()
SRC, STATE = HOME / "source", HOME / "state"


def read(name, fallback=None):
    p = STATE / name
    return json.loads(p.read_text()) if p.exists() else fallback


def write(path, text):
    with tempfile.NamedTemporaryFile("w", dir=path.parent, delete=False) as f:
        f.write(text)
    Path(f.name).replace(path)


def save(name, value):
    write(STATE / name, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


CFG = read("config.json", {})
SOURCE = CFG.get("source", "")
TARGET = CFG.get("target", "")
BRANCH = CFG.get("branch", "main")
BOOT = CFG.get("boot")
REF = "refs/remotes/origin/" + BRANCH
ZONE = ZoneInfo("Asia/Shanghai")


def now():
    return datetime.datetime.now(ZONE).isoformat(timespec="microseconds")


def run(*args):
    return sp.run(args, check=True, capture_output=True, timeout=180, text=True).stdout


def git(*args):
    return ship.git(SRC, *args)


def export(sha, path):
    # Use a private index so testing a commit cannot move the checkout.
    with tempfile.TemporaryDirectory(dir=HOME) as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=tmp + "/index")
        for args in (
            ["read-tree", sha],
            ["checkout-index", "-a", "--prefix=" + str(path) + "/"],
        ):
            ship.run("git", "-c", "core.hooksPath=/dev/null", *args, cwd=SRC, env=env)


def writable():
    ship.require(
        CFG.get("mode") == "auto" and TARGET and TARGET != SOURCE,
        "Auto mode requires a separate target",
    )
    ship.require(not any((STATE / x).exists() for x in ("pause", "hold")), "Paused")
    ship.require(ship.api_user()["login"] == CFG["login"], "GitHub account changed")
