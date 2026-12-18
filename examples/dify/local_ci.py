"""Run the deployed fork's regression scripts before promotion, or replay a local revision."""

import argparse
import os
from pathlib import Path
import re
import tempfile

if __package__:
    from loops import checks
else:
    import checks


def verify(repo, revision, previous=None):
    sha = repo.git("rev-parse", "--verify", "--end-of-options", revision + "^{commit}")
    with tempfile.TemporaryDirectory(dir=repo.HOME) as tmp:
        root = Path(tmp).resolve()
        old = os.umask(0o022)
        try:
            repo.export(sha, root)
        finally:
            os.umask(old)
        root.chmod(0o755)
        paths = repo.git(
            "diff", "--name-only", "--no-renames", previous or sha + "^", sha
        ).splitlines()
        tests = set(
            repo.git("ls-tree", "-r", "--name-only", sha, "scripts").splitlines()
        )
        if previous:
            tests.update(
                repo.git(
                    "ls-tree", "-r", "--name-only", previous, "scripts"
                ).splitlines()
            )
        ran = []
        for name in sorted(tests):
            if not re.fullmatch(r"scripts/test_regression_[0-9]+\.py", name):
                continue
            test = root / name
            if not test.is_file() or test.resolve() != test:
                raise RuntimeError("Missing regression " + name)
            script = test.read_text()
            if checks.check(
                root, script, script.startswith("# dify-test-runtime: api")
            ).returncode:
                raise RuntimeError("Failed regression " + name)
            ran.append(name)
        modules = [
            p
            for p in paths
            if p.startswith(("api/core/rag/splitter/", "api/utils/", "api/libs/"))
            or p == "api/services/variable_truncator.py"
        ]
        if not checks.existing_tests(root, modules):
            raise RuntimeError("Missing or failing Dify unit tests")
        return dict(sha=sha, regressions=ran, modules=modules)


def gate(repo, sha, previous):
    try:
        result = verify(repo, sha, previous)
    except Exception as exc:
        repo.save(
            "ci.json",
            dict(at=repo.now(), phase="failed", sha=sha, error=type(exc).__name__),
        )
        raise
    repo.save("ci.json", dict(at=repo.now(), phase="passed", **result))
    print("Local CI", result, flush=True)


if __name__ == "__main__":
    import deploy

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("revision", nargs="?", default="origin/main")
    print(verify(deploy, parser.parse_args().revision))
