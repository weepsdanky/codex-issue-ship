"""Only use explicitly named public sources. No personal Discord sessions."""

import datetime as dt
import hashlib
import re

from . import review
from . import runtime as d
from . import upstream as u


def discord_info(db, fetch, cfg):
    GUILD = cfg["guild"]
    invite = fetch("https://discord.com/api/v10/invites/" + cfg["invite"], {}, "")
    if invite["guild"]["id"] != GUILD:
        raise ValueError("Discord invite changed")
    key = "discord.com/channels/" + GUILD + "/"
    refs = [
        x[0]
        for x in db.execute(
            "select num from items where kind in ('issues','pullRequests') and instr(lower(body),?)>0 order by updated desc",
            (key,),
        )
    ]
    return dict(guild=GUILD, name=invite["guild"]["name"], references=refs)


def channels(cfg, fetch):
    GUILD = cfg["guild"]
    raw = fetch(
        "https://discord.com/api/v10/guilds/" + GUILD + "/channels",
        {},
        "Bot " + cfg["discord_bot"],
    )
    found = [
        r["id"]
        for r in raw
        if r["type"] in (0, 5)
        and re.search(
            "support|feedback|bug|help|feature|question|讨论|问题|建议|質問|不具合",
            r.get("name", ""),
            re.IGNORECASE,
        )
        and not r.get("nsfw")
    ]
    requested = cfg.get("channels") or found
    allowed = {r["id"] for r in raw if r["type"] in (0, 5) and not r.get("nsfw")}
    if not requested or not set(requested) <= allowed:
        raise ValueError("Missing text channels")
    return requested[:8]


def reddit(db, sub):
    today = dt.date.today()
    schema = review.obj(posts=dict(type="array", items=review.obj(url=review.S, summary=review.S)))
    data = review.model(
        f"""Use web search for site:reddit.com/r/{sub}/comments/ user issues, bug reports or feature requests in the past 30 days as of {today}. Only include exact public post permalinks from results, no usernames or quotes, with a brief Chinese summary of each report. Never guess a URL. Empty results are acceptable. At most 6.""",
        schema,
        cheap=True,
        search=True,
    )
    new = 0
    with db:
        for item in data["posts"][:6]:
            m = re.fullmatch(
                r"https://(?:www\.)?reddit\.com/r/"
                + re.escape(sub)
                + r"/comments/([a-z0-9]{4,14})(?:/[a-zA-Z0-9_/-]*)?/?",
                item["url"],
                re.IGNORECASE,
            )
            if not m:
                continue
            ident = -int(hashlib.sha256(("reddit" + m[1]).encode()).hexdigest()[:12], 16)
            link = f"https://www.reddit.com/r/{sub}/comments/" + m[1] + "/"
            t = d.now()
            new += db.execute(
                "insert or ignore into items values (?,?,?,?,?,?,?,?,?,?)",
                (
                    ident,
                    "reddit",
                    f"r/{sub} · " + m[1],
                    item["summary"][:480],
                    "OPEN",
                    t,
                    t,
                    "",
                    0,
                    "",
                ),
            ).rowcount
            u.put(db, "link" + str(ident), link)
    return new
