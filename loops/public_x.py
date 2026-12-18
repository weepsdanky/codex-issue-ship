"""Best-effort search for indexed public posts. Verify text using X oEmbed before triage."""

import datetime as dt
import re
from html.parser import HTMLParser

from . import review
from .feeds import fetch


class Plain(HTMLParser):
    def __init__(self):
        super().__init__()
        self.body = []
        self.inside = False

    def handle_starttag(self, tag, attrs):
        if tag == "p":
            self.inside = True

    def handle_endtag(self, tag):
        if tag == "p":
            self.inside = False

    def handle_data(self, data):
        if self.inside:
            self.body.append(data)


def discover(accounts):
    handles = [x.lower() for x in accounts]
    today = dt.date.today()
    prompt = f"""Today is {today}. Search the public web for recent X posts from the last 14 days by or mentioning {handles}. Use site:x.com and relevant public mentions in English, Chinese or Japanese. Include only exact x.com or twitter.com status URLs returned by web search, up to 8. Never guess an ID. No results means an empty array."""
    result = review.model(
        prompt,
        review.obj(urls=dict(type="array", items=review.S)),
        cheap=True,
        search=True,
    )
    rows = []
    for url in result["urls"][:8]:
        match = re.fullmatch(
            r"https://(?:www\.)?(?:twitter|x)\.com/([A-Za-z0-9_]{1,20})/status/([0-9]{15,21})(?:\?.*)?",
            url,
        )
        if not match:
            continue
        ident = match[2]
        stamp = ((int(ident) >> 22) + 1288834974657) / 1000
        if not 0 <= (today - dt.datetime.fromtimestamp(stamp).date()).days <= 14:
            continue
        try:
            response = fetch(
                "https://publish.twitter.com/oembed",
                {
                    "url": "https://twitter.com/" + match[1] + "/status/" + ident,
                    "omit_script": "true",
                },
                "",
            )
            parser = Plain()
            parser.feed(response["html"])
            text = " ".join(parser.body)
            if match[1].lower() in handles or re.search(
                r"@(" + "|".join(map(re.escape, handles)) + r")\b", text, re.IGNORECASE
            ):
                rows.append(dict(id=ident, text=text))
        except Exception:
            continue
    return rows
