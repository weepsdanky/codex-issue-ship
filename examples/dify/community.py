"""Only use explicitly named public sources. No personal Discord sessions."""

import datetime as dt
import hashlib
import re

import deploy as d
import review
import upstream as u

GUILD = "1082486657678311454"
OFFICIAL = "(from:dify_ai OR from:DifyJapan OR @dify_ai OR @DifyJapan) -is:retweet"


def discord_info(db, fetch):
    invite = fetch("https://discord.com/api/v10/invites/FngNHpbcY7", {}, "")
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
    raw = fetch(
        "https://discord.com/api/v10/guilds/" + GUILD + "/channels", {}, "Bot " + cfg["discord_bot"]
    )
    found = [
        r["id"]
        for r in raw
        if r["type"] in (0, 5)
        and re.search(
            "support|feedback|bug|help|feature|question|讨论|问题|建议|質問|不具合",
            r.get("name", ""),
            re.I,
        )
        and not r.get("nsfw")
    ]
    requested = cfg.get("channels") or found
    allowed = {r["id"] for r in raw if r["type"] in (0, 5) and not r.get("nsfw")}
    if not requested or not set(requested) <= allowed:
        raise ValueError("Missing Dify text channels")
    return requested[:8]


def reddit(db):
    today = dt.date.today()
    schema = review.obj(posts=dict(type="array", items=review.obj(url=review.S, summary=review.S)))
    data = review.model(
        f"""Use web search for site:reddit.com/r/difyai/comments/ user issues, bug reports or feature requests in the past 30 days as of {today}. Only include exact public post permalinks from results, no usernames or quotes, with a brief Chinese summary of each report. Never guess a URL. Empty results are acceptable. At most 6.""",
        schema,
        cheap=True,
        search=True,
    )
    new = 0
    with db:
        for item in data["posts"][:6]:
            m = re.fullmatch(
                r"https://(?:www\.)?reddit\.com/r/difyai/comments/([a-z0-9]{4,14})(?:/[a-zA-Z0-9_/-]*)?/?",
                item["url"],
                re.I,
            )
            if not m:
                continue
            ident = -int(hashlib.sha256(("reddit" + m[1]).encode()).hexdigest()[:12], 16)
            link = "https://www.reddit.com/r/difyai/comments/" + m[1] + "/"
            t = d.now()
            new += db.execute(
                "insert or ignore into items values (?,?,?,?,?,?,?,?,?,?)",
                (ident, "reddit", "r/difyai · " + m[1], item["summary"][:480], "OPEN", t, t, "", 0, ""),
            ).rowcount
            u.put(db, "link" + str(ident), link)
    return new
