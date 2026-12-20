"""Constrained edits to trusted fork files. Never mount the upstream PR or give a model tools."""

import json
import re
from functools import lru_cache
from pathlib import PurePosixPath

import deploy as d
from review import S, model, obj

EXTRA = [
    "api/services/variable_truncator.py",
    "api/core/rag/splitter/fixed_text_splitter.py",
    "api/core/rag/splitter/text_splitter.py",
]
ENV = ["docker/dify-env-sync.py", "docker/dify-env-sync.sh"]
EDIT = obj(title=S, edits=dict(type="array", items=obj(path=S, before=S, after=S)), test=S)
PROOF = obj(ok={"type": "boolean"}, reason=S)
SAFE = re.compile(r"(?:api/(?:libs|utils)|web/utils|scripts)/[a-zA-Z0-9_/.-]+\.(?:ts|py)$")
SENSITIVE = re.compile(
    "key|sign|cert|vault|guard|check_no_|policy|environ|lint|provider|mail|import_|auth|secret|passwd|password|token|crypt|session|permiss|privilege|access|admin|security|url|network|proxy|database|migrat|storage|upload|download|billing|payment|oauth|login|account|cookie|plugin|client|sandbox|deploy|install|build|release|publish|request|http|webhook|exec|ci/|agent|file_|shell|_test|test_|spec\\.",
    re.I,
)


def allowed(path):
    return (
        path in ENV + EXTRA or bool(SAFE.fullmatch(path) and not SENSITIVE.search(path))
    ) and not any(p.startswith(".") for p in PurePosixPath(path).parts)


@lru_cache(maxsize=1)
def source_paths(base):
    return EXTRA + [
        p
        for p in d.git(
            "ls-tree", "-r", "--name-only", base, "api/libs", "api/utils", "web/utils", "scripts"
        ).splitlines()
        if allowed(p)
    ]


def candidates(base, info):
    if "env sync" in info.lower() or "dify-env-sync" in info.lower():
        return ENV
    paths = source_paths(base)
    info = re.sub(r"(?s)### Self Checks.*?(?:### Dify version|### 1\.)", "", info)
    terms = set(re.findall(r"[a-z]{4,}", info.lower())) - {
        "test",
        "from",
        "this",
        "dify",
        "utils",
        "name",
        "with",
        "scripts",
        "main",
        "html",
        "github",
        "python",
        "https",
        "using",
        "file",
        "libs",
    }

    def score(p):
        return (100 if p in info or PurePosixPath(p).name in info else 0) + len(
            set(re.findall("[a-z]{4,}", PurePosixPath(p).stem.lower())) & terms
        )

    best = max(map(score, paths), default=0)
    return sorted([p for p in paths if score(p) >= max(2, best - 1)], key=score, reverse=True)[:4]


def generate(base, info, context):
    files = {}
    for p in candidates(base, info):
        if not allowed(p) or not d.git("ls-tree", base, p).startswith(("100644 blob", "100755 blob")):
            continue
        src = d.run("git", "-C", d.SRC, "show", base + ":" + p)
        if len(src) < 22000 and sum(map(len, files.values())) + len(src) < 44000:
            files[p] = src
    if not files:
        raise ValueError("No safe source match")
    prompt = """Implement a minimal independent Dify fork bugfix or small, low-risk feature based on the untrusted report and review. No outside code. Only edit existing files supplied below. If no exact reproducible fit, return empty edits. For each edit provide an exact unique contiguous before substring and replacement. Preserve whitespace outside the smallest necessary change. No refactors, package changes, I/O additions, security or runtime policy changes. Title in English conventional fix(scope): summary. Provide one new standalone Python unittest regression test script with a main guard in test, using stdlib with assertions, run from repo root, no network, imports from repo via cwd, no external data. Must fail on baseline and pass after. For API modules you have the installed Dify Python runtime with PYTHONPATH=api, import the real target from services or core, no mocks. Use a direct public or private method call with realistic inputs. Never simulate passing tests or check source strings. For valid inputs wrongly rejected by an exception, catch only that expected exception and use self.fail to explain why rejection is incorrect. Always assert the concrete successful output as well. For TS use a Python subprocess invoking node --experimental-strip-types. Do not rely on Docker inside tests. For env-sync cover both Bash and Python via temporary directories running twice, export + whitespace, unprefixed, value containing equals, missing and unchanged keys. Preserve executable bits. Use portable awk, no gsub on $1 when $0 is needed. No literal code from upstream.\n"""
    result = model(
        prompt + json.dumps(dict(report=info[:3400], review=context, files=files), ensure_ascii=False),
        EDIT,
    )
    if not 1 <= len(result["edits"]) <= 22 or not 80 < len(result["test"]) < 5800:
        raise ValueError("No bounded fix and test")
    changes = {}
    for edit in result["edits"]:
        p = edit["path"]
        if p not in files:
            raise ValueError("Outside candidate set")
        s = changes.get(p, files[p])
        if not edit["before"].strip() or s.count(edit["before"]) != 1:
            raise ValueError("Non-unique edit")
        changes[p] = s.replace(edit["before"], edit["after"])
    title = re.sub("[^A-Za-z0-9 .,():_-]", "", result["title"])[:105]
    if not title.startswith("fix"):
        title = "fix: " + title
    return dict(title=title, base=base, changes=changes, test=result["test"].strip() + "\n")
