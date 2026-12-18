"""Autonomous fork-only implementation loop with durable gates and idempotent delivery."""

import fcntl
import json
import os
import re
import subprocess as sp
import tempfile
from pathlib import Path
from urllib.parse import quote

import author
import deploy as d
import review
import upstream as u
import validate as v
from issues import TARGET, ship

require = ship.require


def api(path="", method="GET", **fields):
    require(TARGET == "weepsdanky/dify", "Wrong fork")
    if method != "GET":
        require(not any((d.STATE / x).exists() for x in ("pause", "hold")), "Paused")
    return ship.api(TARGET, path, method, **fields)


def setup(db):
    db.execute(
        """create table if not exists jobs(num integer primary key,rev text, at text, phase text, data text)"""
    )
    db.execute("""CREATE TABLE IF NOT EXISTS job_events(
        id INTEGER PRIMARY KEY, num INTEGER, at TEXT, phase TEXT, pr INTEGER, sha TEXT)""")
    db.execute("CREATE INDEX IF NOT EXISTS job_events_at ON job_events(at)")
    db.commit()


def save(db, j, phase):
    j.update(phase=phase, at=d.now())
    with db:
        db.execute(
            "insert or replace into jobs values(?,?,?,?,?)",
            (j["num"], j["rev"], j["at"], phase, json.dumps(j, ensure_ascii=False)),
        )
        db.execute(
            "INSERT INTO job_events(num,at,phase,pr,sha) VALUES (?,?,?,?,?)",
            (j["num"], j["at"], phase, j.get("pr"), j.get("merged")),
        )
    d.save("loop.json", j)
    print(j["at"], j["num"], phase, flush=True)


def origin_ok(j):
    n = j["num"]
    if n < 0:
        from feeds import active

        require(active(n), "Social report withdrawn")
        return
    r = u.gh(f"repos/langgenius/dify/issues/{n}")
    require(r["state"] == "open" and j["rev"].split("|")[0] == r["updated_at"], "Source changed or closed")
    if j["rev"].split("|")[1]:
        pr = u.gh(f"repos/langgenius/dify/pulls/{n}")
        require(not pr["draft"] and pr["head"]["sha"] == j["rev"].split("|")[1], "PR changed")


def choose(db):
    base = None
    for r in db.execute("""select i.*,r.result from items i join reviews r on i.num=r.num and r.rev=i.updated||'|'||i.head
        left join jobs j on j.num=i.num where j.num is null and i.state='OPEN' and i.draft=0
        order by case when i.kind='issues' then 0 else 1 end,r.at,i.num"""):
        if r["kind"] == "reddit":
            continue
        x = json.loads(r["result"])
        if x["risk"] != "low" or x["value"] not in ("feature", "fix", "review"):
            continue
        if r["kind"] == "pullRequests" and (r["base"] != "main" or x["scope"] != "partial diff"):
            continue
        info = r["title"] + "\n" + r["body"][:3000] + "\n" + " ".join(x.get("paths", []))
        if r["kind"] == "pullRequests" and re.search(
            r"(?i)(fix(?:es)?|clos(?:e|es)|resolve[sd]?)\s+#\d+", info
        ):
            continue
        base = base or d.git("rev-parse", "origin/main")
        if not author.candidates(base, info):
            continue
        return dict(num=r["num"], rev=review.rev(r), kind=r["kind"], analysis=x)


def prep(db, j):
    n = j["num"]
    base = ship.ref(TARGET, "main")
    require(
        base == d.git("rev-parse", "origin/main") == d.read("history.json")[-1]["sha"],
        "Await deployment",
    )
    origin_ok(j)
    r = db.execute("select * from items where num=?", (n,)).fetchone()
    context = [j["analysis"]]
    if n > 0 and r["kind"] == "issues":
        for related in db.execute(
            """select r.result from items i join reviews r on r.num=i.num and r.rev=i.updated||'|'||i.head
           where i.kind='pullRequests' and i.state='OPEN' and instr(i.body,?)>0 limit 2""",
            ("#" + str(n),),
        ):
            context.append(json.loads(related[0]))
    filename = f"proposal-{n}.json"
    p = d.read(filename, {})
    if p.get("base") != base:
        from reflect import clean_test

        context.append({"test guidance only": d.read("lessons.json", {}).get("rules", [])})
        p = author.generate(
            base,
            " ".join(j["analysis"].get("paths", [])) + "\n" + r["title"] + "\n" + r["body"],
            context,
        )
        p["test"] = clean_test(p["test"])
        d.save(filename, p)
    save(db, j, "testing")
    with tempfile.TemporaryDirectory(dir=d.HOME) as temp:
        root = Path(temp).resolve() / "clone"
        proof = v.verify(root, p, abs(n), context)
        user = ship.api_user()
        require(user["login"] == "weepsdanky", "Wrong account")
        j.update(title=p["title"], base=base, proof=proof, branch=f"codex/loop-{n}-{base[:8]}")
        source = (
            "https://github.com/langgenius/dify/"
            + ("pull/" if r["kind"] == "pullRequests" else "issues/")
            + str(n)
            if n > 0
            else "Local feedback " + str(abs(n))
        )
        j["source"] = source
        ship.git(
            root,
            "-c",
            "user.name=" + user["login"],
            "-c",
            f"user.email={user['id']}+{user['login']}@users.noreply.github.com",
            "commit",
            "-q",
            "-m",
            j["title"],
            "-m",
            "Source " + source,
        )
        j.update(head=ship.git(root, "rev-parse", "HEAD"), tree=ship.git(root, "rev-parse", "HEAD^{tree}"))
        origin_ok(j)
        require(
            ship.ref(TARGET, "main") == base and not any((d.STATE / x).exists() for x in ("pause", "hold")),
            "Target moved or paused",
        )
        save(db, j, "pushing")
        branch = j["branch"]
        ship.git(
            root,
            "push",
            "--force-with-lease=refs/heads/" + branch + ":",
            f"https://github.com/{TARGET}.git",
            "HEAD:refs/heads/" + branch,
        )
        save(db, j, "pushed")


def advance(db, j):
    head = j["head"]
    if j["phase"] in ("pushing", "pushed"):
        require(ship.ref(TARGET, j["branch"]) == head, "Head changed")
        api(
            "/statuses/" + head,
            "POST",
            state="success",
            context="dify-mini/regression",
            description="Offline regression failed before, passed after. Independent Codex review passed.",
        )
        prs = api("/pulls?state=all&base=main&head=" + quote("weepsdanky:" + j["branch"], safe=""))
        pr = (
            prs[0]
            if prs
            else api(
                "/pulls",
                "POST",
                head=j["branch"],
                base="main",
                draft=False,
                title=j["title"],
                body=f"Automated fix for the independent Dify fork.\n\nSource {j['source']}\n\nOffline regression failed on `{j['base']}` and passed on `{head}`. A second Codex pass reviewed the patch. Local verification covers the targeted change only.\n\nTest: `python3 scripts/test_regression_{abs(j['num'])}.py`",
            )
        )
        j.update(pr=pr["number"], url=pr["html_url"])
        save(db, j, "pr")
    if j["phase"] == "pr":
        path = "/pulls/" + str(j["pr"])
        pr = api(path)
        require(
            pr["head"]["repo"]["full_name"] == TARGET
            and pr["head"]["sha"] == head
            and pr["base"]["ref"] == "main"
            and not pr["draft"],
            "PR changed",
        )
        if pr["merged"]:
            merged = pr["merge_commit_sha"]
        else:
            require(pr["state"] == "open", "PR closed")
            require(
                not any(r["state"] == "CHANGES_REQUESTED" for r in api(path + "/reviews")),
                "Changes requested",
            )
            import prci

            require(ship.ref(TARGET, "main") == j["base"], "Base moved before CI")
            result = prci.ensure(j["pr"], head, j["base"])
            if result["phase"] == "error":
                return
            require(result["phase"] == "success" and result.get("posted"), "Local incremental CI failed")
            require(not result.get("merge", "").startswith("local-tree:"), "Waiting for GitHub merge preview")
            statuses = api("/commits/" + head + "/status")["statuses"]
            require(
                any(s["context"] == prci.CONTEXT and s["state"] == "success" for s in statuses),
                "Missing incremental CI status",
            )
            require(
                any(s["context"] == "dify-mini/regression" and s["state"] == "success" for s in statuses),
                "Missing controller check",
            )
            require(not any(s["state"] in ("failure", "error") for s in statuses), "Failing status")
            checks = api("/commits/" + head + "/check-runs?per_page=100")["check_runs"]
            require(
                not any(s["conclusion"] in ("failure", "timed_out", "action_required") for s in checks),
                "Failed check",
            )
            origin_ok(j)
            require(
                ship.ref(TARGET, "main") == j["base"]
                and d.read("deploy.json")["phase"] == "ready"
                and d.read("ci.json", {}).get("phase") == "passed",
                "Base or deployment changed",
            )
            m = api(path + "/merge", "PUT", merge_method="squash", sha=head)
            require(m["merged"], "GitHub refused merge")
            merged = m["sha"]
        j["merged"] = merged
        save(db, j, "merged")
        sp.run(["launchctl", "kickstart", f"gui/{os.getuid()}/local.difyship.deploy"])
    if j["phase"] == "merged":
        c = api("/git/commits/" + j["merged"])
        require(
            c["tree"]["sha"] == j["tree"] and [x["sha"] for x in c["parents"]] == [j["base"]],
            "Unexpected merge tree",
        )
        row = next((r for r in d.read("history.json") if r["sha"] == j["merged"]), None)
        if row:
            j["version"] = row["version"]
            reply(db, j)
            save(db, j, "live")


def reply(db, j):
    path = f"/issues/{j['pr']}/comments"
    marker = "<!-- mini:" + j["merged"] + " -->"
    if not any(marker in x["body"] for x in api(path)):
        api(
            path,
            "POST",
            body=f"Deployed to the private Mac mini instance as `{j['version']}` after container, API and UI health checks passed. This change applies to this fork only.\n\n"
            + marker,
        )


def main(db):
    setup(db)
    if (d.STATE / "pause").exists() or (d.STATE / "hold").exists():
        return
    pending = db.execute(
        "select data from jobs where phase not in ('live','held','skipped') order by at limit 1"
    ).fetchone()
    if not pending and (
        d.read("deploy.json")["phase"] != "ready"
        or not d.read("health.json")["live"]
        or d.read("ci.json", {}).get("phase") != "passed"
    ):
        return
    j = json.loads(pending[0]) if pending else choose(db)
    if not j:
        return
    try:
        if not pending:
            save(db, j, "authoring")
            prep(db, j)
        if j["phase"] in ("authoring", "testing"):
            raise ValueError("Interrupted generation")
        advance(db, j)
    except Exception as exc:
        detail = (
            str(exc)
            if isinstance(exc, (ValueError, ship.Stop)) and "failed (" not in str(exc)
            else type(exc).__name__
        )
        j.update(reason=detail[:170], errors=j.get("errors", 0) + 1)
        if j.get("merged"):
            save(db, j, "merged")
        elif j["phase"] in ("authoring", "testing") or j["errors"] >= 3:
            save(db, j, "held")
        else:
            save(db, j, j["phase"])
        print(j["reason"], flush=True)


if __name__ == "__main__":
    with (d.STATE / "loop.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            # A nightly repair is checking its merge. Retry on the next launchd tick.
            raise SystemExit
        main(u.connect())
