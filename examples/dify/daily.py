"""Read-only, Beijing-time Dify delivery report. Stdout is a standalone Markdown file."""

import argparse
import datetime as dt
import json
import re
import sqlite3
import urllib.request
import http.client
from zoneinfo import ZoneInfo

import deploy as d

ZONE = ZoneInfo("Asia/Shanghai")
FORK = "https://github.com/weepsdanky/dify"
UP = "https://github.com/langgenius/dify"
PHASE = {
    "testing": "正在测试",
    "authoring": "编写补丁",
    "held": "未通过门槛",
    "pr": "PR 待合并",
    "merged": "已合并，待核验发布",
    "live": "已发布",
    "pushing": "推送中",
    "pushed": "待建 PR",
    "skipped": "跳过",
}
VALUE = {"fix": "待修复", "feature": "功能建议", "review": "待复核", "question": "咨询", "defer": "暂缓"}
RISK = {"low": "低", "medium": "中", "high": "高"}


def parse(s):
    return dt.datetime.fromisoformat(s).astimezone(ZONE)


def window(now, scheduled=False):
    end = now.astimezone(ZONE).replace(microsecond=0)
    if scheduled:
        cut = end.replace(hour=9, minute=30, second=0)
        end = cut if end >= cut else cut - dt.timedelta(days=1)
    return end - dt.timedelta(days=1), end


def safe(text):
    # All titles and model summaries are untrusted display data.
    clean = " ".join(str(text).split())[:155]
    return re.sub(r"([\\`*_{}\[\]<>|!#])", r"\\\1", clean)


def page(n):
    url = f"https://api.github.com/repos/weepsdanky/dify/pulls?base=main&state=closed&sort=updated&direction=desc&per_page=100&page={n}"
    for attempt in range(3):
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "DifyShip-report"}), timeout=20
            ) as res:
                return json.load(res)
        except (OSError, http.client.HTTPException, ValueError):
            if attempt == 2:
                raise


def merged_prs(start, end):
    seen = {}
    n = 1
    while True:
        rows = page(n)
        for r in rows:
            if r["merged_at"] and start <= parse(r["merged_at"]) < end and r["base"]["ref"] == "main":
                seen[r["number"]] = r
        if len(rows) < 100 or parse(rows[-1]["updated_at"]) < start:
            break
        n += 1
    return sorted(seen.values(), key=lambda r: r["merged_at"])


def activity(db, start, end):
    a, b = start.isoformat(), end.isoformat()
    work = {}
    for r in db.execute(
        """SELECT r.num,r.result,i.kind,i.title FROM reviews r JOIN items i ON i.num=r.num
     WHERE r.at>=? AND r.at<? AND i.kind IN ('issues','pullRequests') ORDER BY r.at""",
        (a, b),
    ):
        x = json.loads(r["result"])
        work[r["num"]] = dict(
            kind=r["kind"],
            title=r["title"],
            finding=x.get("finding", ""),
            status=VALUE.get(x["value"], "已评审") + " · " + RISK.get(x["risk"], "未知") + "风险",
        )
    # Include jobs that were reviewed earlier or crossed the reporting boundary.
    events = db.execute(
        """SELECT j.num,j.phase,j.at,j.data,i.kind,i.title FROM jobs j JOIN items i ON i.num=j.num
        WHERE j.at<? AND i.kind IN ('issues','pullRequests') ORDER BY j.at""",
        (b,),
    ).fetchall()

    def apply(r, pr=None, version=None):
        if r["num"] not in work and r["at"] < a:
            return
        entry = work.setdefault(r["num"], dict(kind=r["kind"], title=r["title"], finding=""))
        entry.update(status=PHASE.get(r["phase"], "处理中"), pr=pr, version=version)

    for r in events:
        j = json.loads(r["data"])
        apply(r, j.get("pr"), j.get("version"))
    seen = {x["num"] for x in events}
    for r in db.execute(
        """SELECT e.*,i.kind,i.title FROM job_events e JOIN items i ON i.num=e.num
        WHERE e.at>=? AND e.at<? AND i.kind IN ('issues','pullRequests') ORDER BY e.id DESC""",
        (a, b),
    ):
        if r["num"] not in seen:
            apply(r, r["pr"])
        seen.add(r["num"])
    return work


def report(db, start, end, history):
    work = activity(db, start, end)
    issues = sorted(k for k, v in work.items() if v["kind"] == "issues")
    reviewed = sorted(set(work) - set(issues))
    span = [r for r in history if start <= parse(r["at"]) < end]
    releases = [r for r in span if r["sha"] != d.BOOT]
    versions = {r["sha"]: r["version"] for r in history if parse(r["at"]) < end}
    previous = [r for r in history if parse(r["at"]) < end]
    try:
        prs = merged_prs(start, end)
    except (http.client.HTTPException, OSError, ValueError, KeyError, TypeError) as exc:
        prs = None
        problem = type(exc).__name__
    count = str(len(prs)) + " 个" if prs is not None else "待核实"
    links = {
        x.get("pr"): f"[上游 #{n}]({UP}/{'issues' if x['kind'] == 'issues' else 'pull'}/{n})"
        for n, x in work.items()
        if x.get("pr")
    }
    lines = [
        "# Dify 每日交付报告",
        "",
        f"北京时间 {start:%Y-%m-%d %H:%M:%S} 至 {end:%Y-%m-%d %H:%M:%S}，不含截止时刻。",
        "",
        f"处理上游 Issue **{len(issues)} 个**，评审或跟进上游 PR **{len(reviewed)} 个**，fork 的 main 合并 PR **{count}**，成功发布 **{len(releases)} 个更新版本**。",
        "",
    ]
    if previous:
        lines.append("截止版本为 `" + previous[-1]["version"] + "`。")
    if len(span) > len(releases):
        lines.append("另有首次安装 1 次，单独计数。")
    lines += ["", "## 合并到 weepsdanky/dify 的 main", ""]
    if prs is None:
        lines.append(f"GitHub 未能核实合并清单（{problem}），请检查 GitHub 连接。")
    elif not prs:
        lines.append("本期无合并。")
    else:
        for pr in prs:
            n = pr["number"]
            version = versions.get(pr["merge_commit_sha"], "截止时未匹配发布版本")
            if n in links:
                version += " · " + links[n]
            lines.append(
                f"- {parse(pr['merged_at']):%m-%d %H:%M} [#{n}]({FORK}/pull/{n}) {safe(pr['title'])} · {version}"
            )
    lines += ["", "## 成功发布的更新", ""]
    for r in releases:
        lines.append(
            f"- {parse(r['at']):%m-%d %H:%M} [{r['version']}]({FORK}/commit/{r['sha']}) {safe(r['title'])}"
        )
    if not releases:
        lines.append("本期无新版本。")
    for heading, ids, kind in [
        ("处理的上游 Issue", issues, "issues"),
        ("评审或跟进的上游 PR", reviewed, "pull"),
    ]:
        lines += ["", "## " + heading, ""]
        if not ids:
            lines.append("本期无处理记录。")
        for n in sorted(ids, key=lambda i: (not work[i].get("pr"), i)):
            x = work[n]
            label = x["status"]
            if x.get("finding"):
                label += " · " + safe(x["finding"])
            if x.get("pr"):
                label += f" · [fork PR #{int(x['pr'])}]({FORK}/pull/{int(x['pr'])})"
            if x.get("version"):
                label += " · " + safe(x["version"])
            lines.append(f"- [#{n}]({UP}/{kind}/{n}) {safe(x['title'])} · {label}")
    import ci_report

    lines += ci_report.lines(start, end)
    ci = d.read("ci.json", {})
    health = d.read("health.json", {})
    lines += [
        "",
        "## 生成时状态",
        "",
        f"- 本地 CI {ci.get('phase', '—')} · {ci.get('at', '—')} · {len(ci.get('regressions', []))} 条回归测试 · {ci.get('sha', '')[:12]}",
        f"- 服务在线 {health.get('live', '—')} · 告警 {safe(health.get('alerts', []))}",
    ]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scheduled", action="store_true", help="End at the most recent 09:30 Beijing time")
    args = parser.parse_args()
    with sqlite3.connect(d.STATE / "upstream.sqlite3", timeout=20) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        print(
            report(db, *window(dt.datetime.now(ZONE), args.scheduled), d.read("history.json", [])),
            end="",
        )
