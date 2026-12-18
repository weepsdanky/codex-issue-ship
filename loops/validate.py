"""Gates common to every autonomous change. No model or test has repository credentials."""

import json
import os
import re

import ship

from . import author, review, checks
from . import runtime as d

require = ship.require


def check(root, script):
    return checks.check(root, script, image=d.CFG["image"])


def test_path(num):
    return d.CFG["tests"] + "test_regression_" + str(abs(num)) + ".py"


def fixture(root, proposal, num):
    changes = proposal["changes"]
    require(
        0 < len(changes) <= 3 and all(author.allowed(p) for p in changes),
        "Unexpected files",
    )
    test = test_path(num)
    require((root / test).resolve() == root / test, "Unsafe test path")
    (root / test).parent.mkdir(parents=True, exist_ok=True)
    require(not (root / test).exists() and not (root / test).is_symlink(), "Existing test")
    root.chmod(0o755)
    for p in changes:
        require(
            (root / p).resolve() == root / p and (root / p).is_file(),
            "Not a regular file",
        )
    script = proposal["test"]
    # Never expose the Git database to generated tests.
    metadata = root.parent / "metadata"
    (root / ".git").rename(metadata)
    r = check(root, script)
    require(r.returncode == 1 and "AssertionError" in r.stderr, "Missing failing assertion on baseline")
    for p, contents in changes.items():
        (root / p).write_text(contents)
    (root / test).write_text(proposal["test"])
    metadata.rename(root / ".git")
    ship.git(root, "add", "--", *changes, test)
    ship.git(root, "diff", "--cached", "--check")
    diff = ship.git(root, "diff", "--cached", "--no-ext-diff", "--no-renames")
    require(len(diff) < 15500, "Patch too large")
    added = "\n".join(
        line for line in diff.splitlines() if line.startswith("+") and not line.startswith("+++")
    )
    require(
        not re.search(
            r"(?i)https?://|\b(?:socket|requests|urllib|eval|exec|chmod|chown|curl|wget|importlib|pickle|base64|rm|sudo|os\.system|process\.env|os\.environ|child_process)\b|__import__|shell\s*=\s*True|\.ssh|\.github/|\$\{\{",
            added,
        ),
        "Blocked operation",
    )
    (root / ".git").rename(metadata)
    require(check(root, script).returncode == 0, "Regression still fails")
    metadata.rename(root / ".git")
    tree = ship.git(root, "write-tree")
    ship.inspect_diff(root, proposal["base"], tree, [*d.CFG["allow"], test])
    ship.verify(root, tree, d.CFG)
    return diff, test


def checkout(root, base):
    ship.git(None, "clone", "-q", "--no-checkout", "--no-hardlinks", str(d.SRC), str(root))
    ship.git(root, "checkout", "-q", "--detach", base)
    require(ship.git(root, "rev-parse", "HEAD") == base, "Source moved")


def verify(root, proposal, num, context):
    old = os.umask(0o022)
    try:
        checkout(root, proposal["base"])
        diff, _ = fixture(root, proposal, num)
    finally:
        os.umask(old)
    guard = review.model(
        """Independently review this candidate patch for automatic merge into an independent fork. Reject any risky operation, obfuscation, private information, test gaming, breakage, unrelated changes, user-controlled commands, credentials or network activity. Accept only minimal low-risk fixes with a meaningful regression test for the report. Candidate passed an offline container trial (test assertion failed before and passed after). Answer reason in Chinese in <=100 characters. Data follows.\n"""
        + json.dumps([context, diff], ensure_ascii=False),
        author.PROOF,
    )
    require(guard["ok"] is True, "Independent review declined: " + guard["reason"][:170])
    return guard["reason"]
