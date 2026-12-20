import datetime
import html
import json
import plistlib
import shutil
import subprocess as sp
from pathlib import Path

import deploy as d


def age(record):
    if not record.get("at"):
        return 999999
    return (
        datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(record["at"])
    ).total_seconds()


def status():
    history = d.read("history.json", [])
    dep = d.read("deploy.json", {})
    issue = d.read("issues.json", {})
    current = history[-1] if history else {}
    try:
        target = d.git("rev-parse", "origin/main")
    except Exception:
        target = "unknown"
    live, reason = d.healthy(current["sha"]) if current else (False, "no deployment")
    problems = []
    if not live:
        problems.append("Dify 服务异常")
    if dep.get("phase") == "error" or age(dep) > (
        7200 if dep.get("phase") in ("building", "recovering") else 360
    ):
        problems.append("部署检查异常")
    if issue.get("phase") in ("attention", "error") or age(issue) > (
        1800 if issue.get("phase") == "polling" else 750
    ):
        problems.append("工单处理异常")
    for key, seconds in [
        ("ci", 23400),
        ("upstream", 900),
        ("review", 3000),
        ("agent", 300),
        ("reflect", 23400),
        ("channels", 3000),
    ]:
        s = d.read(key + ".json", {})
        if (
            s.get("phase") in ("error", "attention", "failed")
            or age(s) > seconds
            or any(str(s.get(k, "")).startswith("error") for k in ("x", "discord", "reddit"))
        ):
            problems.append("Agent " + key + " 异常")
    prci = d.read("prci.json", {})
    nightly = d.read("nightly.json", {})
    if age(prci) > (7500 if prci.get("phase") == "running" else 1800) or prci.get("phase") == "attention":
        problems.append("PR 增量检查异常")
    repair = d.read("repair.json", {})
    if repair and (
        age(repair) > (14400 if repair["phase"] == "running" else 600) or repair["phase"] == "attention"
    ):
        problems.append("全量 CI 自动修复需检查")
    active = [name for name, job in nightly.get("jobs", {}).items() if job["status"] == "running"]
    # A long Web PR can own the shared lock. Count queued time separately from hung jobs.
    waiting_web = prci.get("phase") == "running" and age(prci) < 7500
    limit = (
        10800
        if waiting_web
        else 5400
        if any(name.startswith("mysql-containers") for name in active)
        else 3600
    )
    if nightly and (
        nightly["phase"] in ("error", "attention")
        or age(nightly) > 90000
        or (nightly["phase"] == "running" and age(nightly) > limit)
    ):
        problems.append("凌晨全量测试需检查")
    if (d.STATE / "hold").exists() or (d.STATE / "pause").exists():
        problems.append("自动合并已暂停")
    free = round(shutil.disk_usage(d.HOME).free / 1024**3, 1)
    if free < 12:
        problems.append("可用空间不足 12 GiB")
    return dict(
        checked=d.now(),
        live=live,
        probe=reason,
        version=current.get("version", "-"),
        sha=current.get("sha", "-"),
        fetched_main=target,
        deploy=dep,
        ci=d.read("ci.json", {}),
        prci=prci,
        repair=repair,
        nightly={k: nightly[k] for k in ("at", "phase", "started", "sha") if k in nightly},
        issues=issue,
        free_GiB=free,
        alerts=problems,
    )


def render(data):
    desktop = Path.home() / "Desktop"
    link = desktop / "Dify.webloc"
    target = d.URL + ("/install" if data["probe"] == "not_started" else "/apps")
    content = plistlib.dumps(dict(URL=target))
    if not link.exists() or link.read_bytes() != content:
        link.write_bytes(content)
    esc = html.escape
    is_ok = not data["alerts"]
    title = "运行正常" if is_ok else " · ".join(data["alerts"])
    color = "#06775c" if is_ok else "#b43818"
    rows = "".join(
        f'<tr><td>{x["version"]}</td><td>{x["at"][:16].replace("T", " ")}</td><td><a href="https://github.com/weepsdanky/dify/commit/{x["sha"]}">{x["sha"][:10]}</a></td><td>{esc(x["title"])}</td></tr>'
        for x in reversed(d.read("history.json", [])[-30:])
    )
    state = {
        "ready": "正常",
        "polling": "正在检查",
        "building": "正在构建",
        "recovering": "正在恢复",
        "error": "运行失败",
        "attention": "有任务需处理",
    }

    state.update(
        passed="通过", failed="失败", running="运行中", idle="空闲", waiting="等待资源", paused="暂停"
    )

    def phase(k):
        obj = data[k]
        return state.get(obj.get("phase"), "等待首次检查") + " · " + obj.get("at", "")[11:19]

    page = f"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<title>Dify · Mac mini</title><style>body{{font:16px/1.65 system-ui;color:#192737;background:#f5f7fa;margin:7vh auto;padding:0 4%;max-width:1050px}}
a{{color:#1856bb}}header{{color:{color};font-weight:650}}h1{{font-size:34px;margin:.3em 0}}p{{color:#45566a}}
table{{border-collapse:collapse;background:white;width:100%;text-align:left;font-size:14px}}td,th{{padding:13px;border-bottom:1px solid #dfe5ee}}td:nth-child(-n+3){{white-space:nowrap}}
nav a{{display:inline-block;margin-right:1.4em}}nav a:first-child{{background:#1555bb;color:white;text-decoration:none;padding:.55em 1.1em;border-radius:8px}}</style>
<header>● {esc(title)}　/　{data["checked"][:19].replace("T", " ")}</header><h1>Dify　{data["version"]}</h1>
<nav><a href="{target}">打开 Dify</a><a href="Dify%20Agent.html">Agent 工作记录</a><a href="https://github.com/weepsdanky/dify/pulls">查看 PR</a><a href="https://github.com/weepsdanky/codex-issue-ship/issues/new">新建需求</a></nav>
<p>当前提交 {data["sha"][:12]}　·　最近获取的 main {data["fetched_main"][:12]}　·　可用 {data["free_GiB"]} GiB</p>
<p>部署 {phase("deploy")}　/　Codex 工单 {phase("issues")}　/　应用检测 {esc(data["probe"])}</p>
<p>本地 CI {phase("ci")} · {len(data["ci"].get("regressions", []))} 条回归用例 · 桌面「Dify 本地 CI.command」可手动重跑</p>
<p>PR 增量 {phase("prci")} · 全量 {phase("nightly")} · 每日 01:00</p>
<p>全量 CI 自动修复 {phase("repair")} · 待处理 {data["repair"].get("pending", 0)} 项</p>
<h2>最近部署</h2><table><tr><th>本地版本</th><th>时间</th><th>提交</th><th>变更</th></tr>{rows}</table>
<p>每 5 分钟更新。日志与历史记录位于 ~/DifyShip 。</p></html>"""
    tmp = d.STATE / "page.tmp"
    tmp.write_text(page)
    tmp.replace(desktop / "Dify 状态.html")


if __name__ == "__main__":
    data = status()
    prev = d.read("health.json", {})
    d.save("health.json", data)
    print(json.dumps(data, ensure_ascii=False))
    render(data)
    if prev.get("alerts") != data["alerts"] and (prev.get("alerts") or data["alerts"]):
        msg = "、".join(data["alerts"]) or "服务已恢复"
        sp.run(["osascript", "-e", f'display notification "{msg}" with title "Dify · Mac mini"'], timeout=15)
