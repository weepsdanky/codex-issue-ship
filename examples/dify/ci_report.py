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
        out.extend(
            [
                f"开始 {r['started'][:19]} · `{r['sha'][:12]}` · {LABEL[r['phase']]} · 已用 {r['seconds'] // 60} 分钟。",
                "",
                "，".join(
                    f"{LABEL[s]} {counts[s]}"
                    for s in ("passed", "failed", "timeout", "blocked", "unconfigured", "running", "waiting")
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
    return out
