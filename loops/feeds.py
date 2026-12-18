"""Read-only Discord and X intake. Tokens are supplied locally by the machine owner."""

import hashlib
import json
import re
import time
import urllib.parse
import urllib.request

from . import community, review
from . import runtime as d
from . import upstream as u


def fetch(url, params, auth):
    req = urllib.request.Request(
        url + "?" + urllib.parse.urlencode(params),
        headers=({"Authorization": auth} if auth else {}) | {"User-Agent": "IssueShip/1.0"},
    )

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *args):
            return None

    with urllib.request.build_opener(NoRedirect()).open(req, timeout=30) as r:
        return json.load(r)


def active(n):
    db = u.connect()
    return bool(
        db.execute(
            "select 1 from items where num=? and state='OPEN' and kind in ('discord','x')",
            (n,),
        ).fetchone()
    )


def intake(db, kind, rows):
    seen = []
    for r in rows:
        ident = -int(hashlib.sha256((kind + str(r["id"])).encode()).hexdigest()[:12], 16)
        if u.get(db, "feed" + str(ident)):
            continue
        text = r.get("text", r.get("content", ""))
        if not text or r.get("author", {}).get("bot"):
            continue
        if re.search(
            r"(?i)(bearer |api[_-]?key\s*[:=]|sk-[a-z0-9]{10}|password\s*[:=]|gh[pousr]_)",
            text,
        ):
            continue
        seen.append(dict(num=ident, text=text[:1300]))
    if not seen:
        return 0
    chosen = seen
    if kind == "x":
        result = review.model(
            "Keep only concrete "
            + d.SOURCE
            + " product problems, reproducible bugs and actionable feature requests. Reject ads, reposts and unrelated content. Return matching num IDs. "
            + json.dumps(seen, ensure_ascii=False),
            review.obj(ids={"type": "array", "items": {"type": "integer"}}),
            cheap=True,
        )
        chosen = [s for s in seen if s["num"] in result["ids"]]
    with db:
        for s in seen:
            u.put(db, "feed" + str(s["num"]), d.now())
        for s in chosen:
            t = d.now()
            if kind == "x":
                raw = next(
                    x
                    for x in rows
                    if -int(
                        hashlib.sha256((kind + str(x["id"])).encode()).hexdigest()[:12],
                        16,
                    )
                    == s["num"]
                )
                if str(raw["id"]).isdigit():
                    u.put(
                        db,
                        "link" + str(s["num"]),
                        "https://x.com/i/status/" + str(raw["id"]),
                    )
            db.execute(
                "insert or ignore into items values (?,?,?,?,?,?,?,?,?,?)",
                (
                    s["num"],
                    kind,
                    kind + " feedback",
                    s["text"],
                    "OPEN",
                    t,
                    t,
                    "",
                    0,
                    "",
                ),
            )
    return len(chosen)


def main(db):
    conf = d.STATE / "feeds.json"
    cfg = {}
    if conf.exists():
        if conf.stat().st_mode & 0o077:
            raise PermissionError("chmod 600 state/feeds.json")
        cfg = json.loads(conf.read_text())
    accounts = cfg.get("accounts", [])
    if any(not re.fullmatch("[a-zA-Z0-9_]{1,20}", x) for x in accounts):
        raise ValueError("Bad X account")
    if accounts:
        cfg.setdefault(
            "query",
            "(" + " OR ".join("from:" + x + " OR @" + x for x in accounts) + ") -is:retweet",
        )
    for key, pattern in [
        ("guild", r"[0-9]{15,22}"),
        ("invite", r"[-a-zA-Z0-9_]+"),
        ("reddit", r"[a-zA-Z0-9_]+"),
    ]:
        if key in cfg and not re.fullmatch(pattern, cfg[key]):
            raise ValueError("Invalid " + key)
    status = {
        "at": d.now(),
        "x": "disabled",
        "discord": "disabled",
        "x_accounts": accounts,
    }
    try:
        if cfg.get("invite"):
            status["discord_server"] = community.discord_info(db, fetch, cfg)
            status["discord"] = "references"
    except Exception as e:
        status["discord"] = "error " + type(e).__name__
    for kind in ("x", "discord"):
        try:
            if kind == "x" and cfg.get("x_bearer") and cfg.get("query"):
                params = {"query": cfg["query"], "max_results": 20}
                if u.get(db, "x_since"):
                    params["since_id"] = u.get(db, "x_since")
                rows = fetch(
                    "https://api.x.com/2/tweets/search/recent",
                    params,
                    "Bearer " + cfg["x_bearer"],
                ).get("data", [])
                status[kind] = intake(db, kind, rows)
                if rows:
                    with db:
                        u.put(db, "x_since", max(int(x["id"]) for x in rows))
                status["x_mode"] = "api"
            elif kind == "x" and accounts and cfg.get("indexed_search", True):
                from . import public_x

                status["x_mode"] = "indexed"
                last = d.read("x-scan.json", {})
                if time.time() - last.get("time", 0) > 21600:
                    rows = public_x.discover(accounts)
                    last = dict(
                        time=time.time(),
                        at=d.now(),
                        verified=len(rows),
                        new=intake(db, kind, rows),
                    )
                    d.save("x-scan.json", last)
                status["x"] = last["new"]
                status["x_scan"] = last["at"]
                status["verified"] = last["verified"]
            if kind == "discord" and cfg.get("discord_bot"):
                status[kind] = 0
                for cid in community.channels(cfg, fetch):
                    if not re.fullmatch("[0-9]{15,22}", cid):
                        raise ValueError("Bad channel")
                    params = {"limit": 50}
                    if u.get(db, "dc" + cid):
                        params["after"] = u.get(db, "dc" + cid)
                    rows = fetch(
                        "https://discord.com/api/v10/channels/" + cid + "/messages",
                        params,
                        "Bot " + cfg["discord_bot"],
                    )
                    if rows and all(not r.get("content") for r in rows):
                        raise PermissionError("Missing message content")
                    status[kind] += intake(db, kind, rows)
                    if rows:
                        with db:
                            u.put(db, "dc" + cid, max(int(x["id"]) for x in rows))
        except Exception as exc:
            status[kind] = "error " + type(exc).__name__
    try:
        if not cfg.get("reddit"):
            return d.save("channels.json", status)
        rr = d.read("reddit-scan.json", {})
        if time.time() - rr.get("time", 0) > 21600:
            rr = dict(time=time.time(), at=d.now(), new=community.reddit(db, cfg["reddit"]))
            d.save("reddit-scan.json", rr)
        status["reddit"] = rr["new"]
        status["reddit_scan"] = rr["at"]
    except Exception as e:
        status["reddit"] = "error " + type(e).__name__
    d.save("channels.json", status)
