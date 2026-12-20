"""Report only controller-authored metadata. Logs and untrusted PR output stay local."""

import datetime as dt
from collections import Counter
from pathlib import Path
import nightly

import deploy as d

LABEL = {
    "passed": "通过",
    "success": "通过",
    "error": "运行异常",
    "failed": "失败",
    "failure": "失败",
    "timeout": "超时",
    "blocked": "前置未通过",
    "unconfigured": "缺凭据",
    "running": "运行中",
    "pending": "等待检查",
    "waiting": "未运行",
    "attention": "需检查",
    "interrupted": "已中断",
}


def lines(start, end):
    out = ["", "## PR 增量测试", ""]
    entries = []
    for path in d.STATE.glob("pr-*-*-*.json"):
        r = d.read(path.name)
        if start <= dt.datetime.fromisoformat(r["at"]) < end:
            entries.append(r)
    for r in sorted(entries, key=lambda r: r["at"]):
        summary = "、".join(k + (" ✓" if v == "pass" else " ×") for k, v in r["checks"].items())
        if not summary:
            summary = r.get("error", "等待执行")
        if r.get("error") and r["checks"]:
            summary += "（" + r["error"] + "）"
        if r.get("merge", "").startswith("local-tree:"):
            summary += "（本地计算合并结果）"
        if any(x["pr"] == r["pr"] and x["head"] == r["head"] and x["at"] > r["at"] for x in entries):
            summary += "（同一提交已在更新的基线上复测）"
        out.append(
            f"- [#{r['pr']}](https://github.com/weepsdanky/dify/pull/{r['pr']}) `{r['head'][:10]}` 对 `{r['base'][:10]}` · {LABEL[r['phase']]} · {r.get('seconds', 0)} 秒 · {summary}"
        )
    if not entries:
        out.append("本期无新的 PR 增量检查记录。")
    out.extend(["", "## 凌晨全量测试", ""])
    reports = []
    for path in [*d.STATE.glob("nightly-????-??-??.json"), *d.STATE.glob("nightly-history-*.json")]:
        r = d.read(path.name)
        if (
            start <= dt.datetime.fromisoformat(r["started"]) < end
            or start <= dt.datetime.fromisoformat(r["at"]) < end
        ):
            reports.append(r)
    if not reports:
        out.append("本期暂无全量记录，未确认通过。")
    for r in sorted(reports, key=lambda r: r["started"]):
        counts = Counter(j["status"] for j in r["jobs"].values())
        if "guest_start_GiB" in r:
            end_free = r.get("guest_end_GiB")
            after = f"结束清理后 {end_free} GiB" if end_free is not None else "尚未确认结束清理"
            out.append(f"CI 虚拟机可用空间 · 开始 {r['guest_start_GiB']} GiB · {after}。")
        if r.get("error"):
            out.append(f"执行环境异常 · {r['error']}。")
        out.extend(
            [
                f"开始 {r['started'][:19]} · `{r['sha'][:12]}` · {LABEL[r['phase']]} · 已用 {r['seconds'] // 60} 分钟。",
                "",
                "，".join(
                    f"{LABEL[s]} {counts[s]}"
                    for s in (
                        "passed",
                        "failed",
                        "timeout",
                        "blocked",
                        "unconfigured",
                        "running",
                        "waiting",
                        "interrupted",
                    )
                    if s != "interrupted" or counts[s]
                )
                + "。",
                "",
                f"Mac mini 日志目录 `{r['logs']}`。",
                "",
                "| 检查 | 结果 | 用时（秒） | 测试统计 | 依赖或日志 |",
                "|---|---|---:|---|---|",
            ]
        )
        for task, item in r["jobs"].items():
            summary = item.get("summary", "")
            if task in ("tools", "e2e-support", "mysql 8.0", "mysql 8.4") and item.get("log"):
                log = Path(r["logs"]) / item["log"]
                if log.is_file():
                    summary = nightly.results(log)
            out.append(
                f"| {task} | {LABEL[item['status']]} | {item.get('seconds', '—')} | {summary or '—'} | {item.get('reason', item.get('log', '—'))} |"
            )
    out.extend(["", "## 全量 CI 自动修复", ""])
    phases = {
        "queued": "待复现",
        "reproduced": "已复现",
        "diagnosed": "已分析",
        "pushing": "正在推送",
        "pushed": "待开 PR",
        "pr": "复测中",
        "adopted": "已接管",
        "verified": "待合并",
        "merged": "等待部署",
        "live": "已上线",
        "held": "需检查",
        "flaky": "复测未复现",
        "superseded": "基线已变化",
        "unconfigured": "缺凭据",
    }
    pending = []
    for path in sorted(d.STATE.glob("repair-????????????????.json")):
        j = d.read(path.name)
        if not start <= dt.datetime.fromisoformat(j["at"]) < end:
            continue
        cols = [
            j["task"],
            phases.get(j["phase"], "进行中"),
            j.get("summary") or LABEL.get(j["observed"], j["observed"]),
        ]
        if cols[-1] == cols[1]:
            cols.pop()
        if j.get("rerun"):
            cols.append("复测 " + j["rerun"])
        if j.get("pr"):
            cols.append(f"[#{int(j['pr'])}](https://github.com/weepsdanky/dify/pull/{int(j['pr'])})")
        if j.get("version"):
            cols.append(j["version"])
        if j.get("reason") and j["phase"] == "held":
            cols.append(j["reason"])
        pending.append("- " + " · ".join(cols))
    out.extend(pending or ["本期无修复状态变化。"])
    return out
