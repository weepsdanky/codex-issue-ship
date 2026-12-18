"""Resumable read-only GitHub mirror. Public source repository."""

import datetime as dt
import fcntl
import json
import sqlite3
import subprocess as sp
import time
from concurrent.futures import ThreadPoolExecutor

from . import runtime as d

DB = d.STATE / "upstream.sqlite3"
KINDS = ("issues", "pullRequests")


def connect():
    db = sqlite3.connect(DB, timeout=25)
    db.row_factory = sqlite3.Row
    db.execute("pragma journal_mode=WAL")
    db.executescript("""
    CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT);
    CREATE TABLE IF NOT EXISTS items(num INTEGER PRIMARY KEY, kind TEXT, title TEXT, body TEXT,
     state TEXT, created TEXT, updated TEXT, head TEXT, draft INTEGER, base TEXT);
    CREATE INDEX IF NOT EXISTS by_queue ON items(kind,state,updated);
    CREATE TABLE IF NOT EXISTS reviews(num INTEGER, rev TEXT, at TEXT, result TEXT, PRIMARY KEY(num,rev));
    CREATE TABLE IF NOT EXISTS attempts(at TEXT PRIMARY KEY, ids TEXT, status TEXT);
    """)
    return db


def get(db, key, default=""):
    r = db.execute("select value from meta where key=?", (key,)).fetchone()
    return r[0] if r else default


def put(db, key, val):
    db.execute("insert or replace into meta values(?,?)", (key, str(val)))


def gh(*args):
    for n in range(3):
        try:
            ret = sp.run(["gh", "api", *args], capture_output=True, timeout=65)
            if ret.returncode == 0:
                data = json.loads(ret.stdout)
                if isinstance(data, dict) and data.get("errors"):
                    raise RuntimeError("GitHub returned partial data")
                return data
            if b"rate limit" in ret.stderr.lower() or b"HTTP 403" in ret.stderr:
                raise RuntimeError("GitHub API throttled")
            reason = ret.stderr[:160].decode(errors="replace")
        except (sp.TimeoutExpired, ValueError):
            reason = "GitHub timeout or invalid JSON"
        if n < 2:
            time.sleep(3 * 2**n)
    raise RuntimeError(reason)


def page(kind, cursor, mode):
    extra = "headRefOid isDraft baseRefName" if kind == "pullRequests" else ""
    order = "CREATED_AT,direction:ASC" if mode == "history" else "UPDATED_AT,direction:DESC"
    states = "states:[OPEN]," if mode == "open" else ""
    query = (
        """query($c:String,$owner:String!,$repo:String!){repository(owner:$owner,name:$repo){
      rows:KIND(first:100,after:$c,STATES orderBy:{field:ORDER}){
        totalCount pageInfo{hasNextPage endCursor} nodes{number title body state createdAt updatedAt EXTRA}
      }} rateLimit{remaining}}""".replace("KIND", kind)
        .replace("STATES", states)
        .replace("ORDER", order)
        .replace("EXTRA", extra)
    )
    owner, repo = d.SOURCE.split("/")
    a = [
        "graphql",
        "-f",
        "owner=" + owner,
        "-f",
        "repo=" + repo,
        "-f",
        "query=" + query,
    ]
    if cursor:
        a += ["-f", "c=" + cursor]
    data = gh(*a)["data"]
    if data["rateLimit"]["remaining"] < 150:
        raise RuntimeError("Reserving last 150 GitHub points")
    return data["repository"]["rows"]


def write_page(db, kind, nodes):
    db.executemany(
        """insert into items values (?,?,?,?,?,?,?,?,?,?)
       on conflict(num) do update set title=excluded.title, body=excluded.body, state=excluded.state,
       updated=excluded.updated,head=excluded.head,draft=excluded.draft,base=excluded.base
       where excluded.updated>=items.updated""",
        [
            (
                x["number"],
                kind,
                x["title"],
                x["body"] or "",
                x["state"],
                x["createdAt"],
                x["updatedAt"],
                x.get("headRefOid", ""),
                int(x.get("isDraft", False)),
                x.get("baseRefName", ""),
            )
            for x in nodes
        ],
    )


def sync(kind):
    db = connect()
    for mode in ["delta", "open", "history"]:
        key = kind + mode
        cursor = get(db, key)
        if cursor == "done":
            continue
        since = get(db, kind + "since")
        while True:
            rows = page(kind, cursor, mode)
            nodes = rows["nodes"]
            more = rows["pageInfo"]["hasNextPage"]
            cursor = rows["pageInfo"]["endCursor"]
            if mode == "delta":
                if not since or (nodes and nodes[-1]["updatedAt"] < since):
                    more = False
            with db:
                write_page(db, kind, nodes)
                put(db, kind + "last", d.now())
                put(
                    db,
                    kind + ("active" if mode == "open" else "total"),
                    rows["totalCount"],
                )
                if mode == "delta":
                    if nodes and not get(db, key):
                        t = dt.datetime.fromisoformat(nodes[0]["updatedAt"]) - dt.timedelta(minutes=5)
                        put(db, kind + "next", t.strftime("%Y-%m-%dT%H:%M:%SZ"))
                    if not more:
                        put(db, kind + "since", get(db, kind + "next", since))
                put(db, key, cursor if more else ("" if mode == "delta" else "done"))
            if not more:
                break
            if mode == "history" and time.monotonic() - start > 245:
                return
            time.sleep(0.45)
    db.close()


def stats(db):
    return {
        k: dict(
            total=int(get(db, k + "total", 0)),
            last=get(db, k + "last"),
            complete=get(db, k + "history") == "done",
            count=db.execute("select count(*) from items where kind=?", (k,)).fetchone()[0],
            active=db.execute("select count(*) from items where kind=? and state='OPEN'", (k,)).fetchone()[0],
        )
        for k in KINDS
    }


def main():
    global start
    start = time.monotonic()
    with (d.STATE / "upstream.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        db = connect()
        d.save("upstream.json", dict(at=d.now(), phase="polling", stats=stats(db)))
        try:
            with ThreadPoolExecutor(2) as pool:
                list(pool.map(sync, KINDS))
            info = stats(db)
            d.save(
                "upstream.json",
                dict(
                    at=d.now(),
                    phase="ready" if all(i["complete"] for i in info.values()) else "backfill",
                    stats=info,
                ),
            )
        except Exception as exc:
            d.save(
                "upstream.json",
                dict(at=d.now(), phase="error", stats=stats(db), error=type(exc).__name__),
            )
            raise
