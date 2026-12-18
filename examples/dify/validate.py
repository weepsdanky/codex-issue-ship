"""Gates common to every autonomous change. No model or test has repository credentials."""

import json
import os
import re
import subprocess as sp
from pathlib import Path

import author
import deploy as d
import review
from issues import ship

require = ship.require

from checks import ENV_TEST, check, existing_tests


def fixture(root, proposal, num):
    changes = proposal["changes"]
    require(0 < len(changes) <= 3 and all(author.allowed(p) for p in changes), "Unexpected files")
    test = f"scripts/test_regression_{num}.py"
    require((root / test).resolve() == root / test, "Unsafe test path")
    require(not (root / test).exists() and not (root / test).is_symlink(), "Existing test")
    is_env = bool(set(changes) & set(author.ENV))
    if is_env:
        require(set(changes) <= set(author.ENV), "Mixed scope")
    root.chmod(0o755)
    for p in changes:
        require((root / p).resolve() == root / p and (root / p).is_file(), "Not a regular file")
    api = any(p.startswith("api/") for p in changes)
    if api:
        require(all(p.startswith("api/") for p in changes), "Mixed scope")
    if api:
        proposal["test"] = "# dify-test-runtime: api\n" + proposal["test"]
    cases = [proposal["test"]] + ([ENV_TEST] if is_env else [])
    for script in cases:
        r = check(root, script, api)
        require(r.returncode != 0 and "AssertionError" in r.stderr, "Missing failing assertion on baseline")
    for p, contents in changes.items():
        (root / p).write_text(contents)
    (root / test).write_text(proposal["test"])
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
    for script in cases:
        require(check(root, script, api).returncode == 0, "Regression still fails")
    require(existing_tests(root, changes), "Missing or failing project tests")
    return diff, test


def checkout(root, base):
    ship.git(
        None,
        "clone",
        "-q",
        "--no-checkout",
        "--no-hardlinks",
        "--no-local",
        "--depth=1",
        "--branch",
        "main",
        str(d.SRC),
        str(root),
    )
    # Local source checkout stays pinned. Fetch the currently deployed remote-tracking ref explicitly.
    ship.git(root, "fetch", "-q", "--depth=1", "origin", "refs/remotes/origin/main")
    ship.git(root, "checkout", "-q", "--detach", "FETCH_HEAD")
    require(ship.git(root, "rev-parse", "HEAD") == base, "Source moved")


def verify(root, proposal, num, context):
    old = os.umask(0o022)
    try:
        checkout(root, proposal["base"])
    finally:
        os.umask(old)
    diff, test = fixture(root, proposal, num)
    guard = review.model(
        """Independently review this candidate patch for automatic merge into an independent Dify fork. Reject any risky operation, obfuscation, private information, test gaming, breakage, unrelated changes, user-controlled commands, credentials or network activity. Accept only minimal low-risk fixes with a meaningful regression test for the report. Candidate passed an offline container trial (test assertion failed before and passed after). Answer reason in Chinese in <=100 characters. Data follows.\n"""
        + json.dumps([context, diff], ensure_ascii=False),
        author.PROOF,
    )
    require(guard["ok"] is True, "Independent review declined: " + guard["reason"][:170])
    return guard["reason"]
