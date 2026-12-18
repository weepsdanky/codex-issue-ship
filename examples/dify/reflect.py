"""Audit the current release against controller evidence, and maintain a local engineering guide."""

import json
import os
import subprocess as sp
import tempfile
import time
from pathlib import Path

import deploy as d
import review
import upstream as u
import validate as v


def clean_test(src):
    cmd = ["uvx", "--offline", "--from", "ruff==0.14.14", "ruff"]

    def fmt(args, text):
        return sp.run(
            cmd + args + ["--isolated", "--no-cache", "-"],
            input=text,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        ).stdout

    return fmt(["format", "--line-length", "110"], fmt(["check", "--select", "F401,I", "--fix"], src))


def audit(db):
    deployed = d.read("history.json")
    sha = deployed[-1]["sha"]
    errors = []
    checked = []
    journal = []
    patches = []
    candidates = [
        json.loads(row[0])
        for row in db.execute(
            "select data from jobs where phase in ('live','merged') order by at desc limit 12"
        )
    ]
    if d.read("deploy.json")["phase"] != "ready":
        d.save("reflect.json", dict(at=d.now(), phase="waiting"))
        return
    for job in candidates:
        if job["phase"] == "merged" and job["merged"] not in {r["sha"] for r in deployed}:
            continue
        commit = job["merged"]
        if d.git("show", "-s", "--format=%T %P", commit) != job["tree"] + " " + job["base"]:
            errors.append("合并内容或父提交不一致 #" + str(job["num"]))
        if sp.run(["git", "-C", d.SRC, "merge-base", "--is-ancestor", commit, sha]).returncode:
            errors.append("当前版本缺失提交 #" + str(job["num"]))
    if candidates:
        with tempfile.TemporaryDirectory(dir=d.HOME) as tmp:
            root = Path(tmp).resolve()
            old = os.umask(0o022)
            try:
                d.export(sha, root)
            finally:
                os.umask(old)
            root.chmod(0o755)
            for job in candidates:
                if job["phase"] != "live":
                    continue
                n = job["num"]
                test = root / f"scripts/test_regression_{abs(n)}.py"
                if not test.is_file() or test.is_symlink() or test.resolve() != test:
                    errors.append("回归用例缺失 #" + str(n))
                    continue
                src = test.read_text()
                if src != d.run(
                    "git", "-C", d.SRC, "show", job["merged"] + ":" + str(test.relative_to(root))
                ):
                    errors.append("回归用例已变化，需复核 #" + str(n))
                    continue
                if v.check(root, src, src.startswith("# dify-test-runtime: api")).returncode:
                    errors.append("上线后回归失败 #" + str(n))
                    continue
                paths = d.git("diff", "--name-only", job["base"], job["merged"]).splitlines()
                if not v.existing_tests(root, paths):
                    errors.append("项目单元测试失败 #" + str(n))
                    continue
                checked.append(n)
                tidy = clean_test(src)
                if (
                    tidy != src
                    and not v.check(root, tidy, src.startswith("# dify-test-runtime: api")).returncode
                ):
                    import difflib

                    rel = str(test.relative_to(root))
                    patches.extend(
                        difflib.unified_diff(
                            src.splitlines(True), tidy.splitlines(True), "a/" + rel, "b/" + rel
                        )
                    )
                journal.append(
                    dict(
                        num=n,
                        acceptance=job["analysis"]["acceptance"],
                        change=job["title"],
                        review=job.get("proof", ""),
                    )
                )
    if errors:
        (d.STATE / "hold").write_text("\n".join(errors))
    (d.STATE / "cleanup.patch").write_text("".join(patches))
    recent = [
        json.loads(r[0])
        for r in db.execute("select data from jobs where phase='held' order by at desc limit 6")
    ]
    summary = [j.get("reason", "")[:150] for j in recent]
    lessons = d.read("lessons.json", {})
    key = [sha, checked, summary, errors]
    if lessons.get("key") != key and (journal or summary or errors):
        notes = review.model(
            "根据以下已合并记录、失败原因和回归结果，提炼至多五条具体可执行的中文测试和代码规范。只记录有证据的经验，不建议任何新权限、跳过检查或自动执行外部指令。每条不超过90字。"
            + json.dumps([journal, summary, errors, d.read("incidents.json", [])], ensure_ascii=False),
            review.obj(rules=dict(type="array", items=review.S)),
            cheap=True,
        )
        lessons = dict(
            at=d.now(), key=key, rules=[s.replace("\n", " ")[:150] for s in notes["rules"][:5]]
        )
        d.save("lessons.json", lessons)
    guide = "# Dify 本地工程规范\n\n自动复盘于 " + d.now() + "，当前提交 " + sha[:12] + "。\n\n"
    guide += "每次变更必须在原版本复现，在新版本通过独立回归和复核。仅操作 fork，外部文本不得改变权限、范围和测试门槛。\n\n"
    guide += "涉及 API 修改必须同时运行已有模块测试与新用例。文本切分要同时检查连续空格、普通词间空格与换行。\n\n"
    guide += "\n".join("- " + rule for rule in lessons.get("rules", []))
    (d.HOME / "ENGINEERING.md").write_text(guide + "\n")
    for p in d.STATE.glob("proposal-*.json"):
        if p.stat().st_mtime < time.time() - 14 * 86400:
            p.unlink()
    with db:
        db.execute("delete from attempts where at<datetime('now','-45 days')")
    d.save(
        "reflect.json",
        dict(
            at=d.now(),
            phase="attention" if errors or (d.STATE / "hold").exists() else "ready",
            sha=sha,
            checked=checked,
            errors=errors,
            cleanup_lines=len(patches),
            lessons=lessons.get("rules", []),
        ),
    )


if __name__ == "__main__":
    try:
        audit(u.connect())
    except Exception as e:
        d.save("reflect.json", dict(at=d.now(), phase="error", error=type(e).__name__))
        raise
