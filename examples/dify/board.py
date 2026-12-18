"""Local desktop activity view. Untrusted text is never interpolated in markup."""

import html
import json

import deploy as d
import upstream as u


def render(db):
    stats = u.stats(db)
    jobs = [json.loads(r[0]) for r in db.execute("select data from jobs order by at desc limit 50")]
    rows = [
        list(r)
        for r in db.execute("""select i.num,i.kind,i.state,substr(i.title,1,185),substr(i.updated,1,10),r.at,r.result
       from items i left join reviews r on r.num=i.num and r.rev=i.updated||'|'||i.head
       order by r.at desc, i.state='OPEN' desc,i.updated desc""")
    ]
    for r in rows:
        if r[0] < 0:
            r.append(u.get(db, "link" + str(r[0])))
    reviewed = sum(1 for r in rows if r[5])
    live = db.execute("select count(*) from jobs where phase='live'").fetchone()[0]
    summary = dict(
        at=d.now(),
        stats=stats,
        reviewed=reviewed,
        history=db.execute("select count(*) from reviews").fetchone()[0],
        published=live,
        jobs=[{k: j.get(k) for k in ["num", "phase", "url", "version", "reason"]} for j in jobs[:8]],
        review=d.read("review.json", {}),
        upstream=d.read("upstream.json", {}).get("phase"),
        channels=d.read("channels.json", {}),
        reflect=d.read("reflect.json", {}),
        paused=(d.STATE / "pause").exists() or (d.STATE / "hold").exists(),
    )
    for incident in d.read("incidents.json", []):
        if any(row["sha"] == incident["sha"] for row in d.read("history.json")):
            summary.setdefault("corrections", []).append(incident)
    d.save("agent.json", summary)
    rev = summary["review"]
    info = summary["reflect"]
    hist = d.read("history.json")[-1]
    esc = html.escape

    def number(key):
        return sum(x[key] for x in stats.values())

    phase = {
        "pr": "等待合并",
        "held": "已拦截",
        "authoring": "编写补丁",
        "testing": "验证与复核",
        "pushing": "推送",
        "pushed": "创建 PR",
        "merged": "已合并，核验部署",
        "live": "已发版",
    }
    cards = "".join(
        f'<article><b>兼容性修复　{esc(item["version"])}</b>　<a href="https://github.com/weepsdanky/dify/pull/{int(item["pr"])}">PR #{int(item["pr"])} ↗</a><p>{esc(item["description"])}</p></article>'
        for item in summary.get("corrections", [])
    )
    for j in jobs[:8]:
        url = f"https://github.com/weepsdanky/dify/pull/{int(j['pr'])}" if j.get("pr") else ""
        label = f'<a href="{url}">PR #{j["pr"]} ↗</a>' if url else ""
        cards += f"""<article><b>#{j["num"]}　{phase.get(j["phase"], "待处理")}　{esc(j.get("version", ""))}</b>　{label}<br>{esc(j.get("title", j["analysis"]["finding"]))}<p>{esc(j.get("reason", j.get("proof", "")))}</p></article>"""
    review = (
        "正在评审 " + ", ".join("#" + str(i) for i in rev.get("ids", []))
        if rev.get("phase") == "reviewing"
        else {
            "ready": "最近一批已完成",
            "error": "评审异常",
            "idle": "队列空闲",
        }.get(rev.get("phase"), "等待")
    )
    chan = summary["channels"]

    def feed(k):
        val = chan.get(k, "disabled")
        if val == "references":
            return (
                "仅公开引用 "
                + str(len(chan.get("discord_server", {}).get("references", [])))
                + " 条 · 频道未授权"
            )
        return (
            "待接入" if val == "disabled" else ("新增 " + str(val) if isinstance(val, int) else "异常")
        )

    content = (
        f"""<!doctype html><html lang="zh"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Dify Agent · Mac mini</title><style>
body{{background:#f5f7fa;color:#1a2e40;font:15px/1.65 system-ui;margin:4vh auto;max-width:1100px;padding:0 4%}}h1,h2,p{{margin:.4em 0}}h2{{font-size:19px;margin-top:1.4em}}
header,b{{color:#006852}}section{{display:grid;grid-template-columns:repeat(auto-fit,minmax(175px,1fr));gap:12px;margin:1em 0}}
article,details{{padding:15px 19px;background:white;border-radius:12px;border:1px solid #dde5ef;margin-bottom:8px;overflow-wrap:anywhere}}
strong{{font-size:24px;display:block}}p,small{{color:#506174}}summary{{cursor:pointer}}a{{color:#165cc8;text-decoration:none}}
input,select,button{{padding:10px 15px;border:1px solid #abc2d7;border-radius:7px;background:white;margin:4px 5px 10px 0;font-size:14px}}button{{cursor:pointer}}
</style><header>DIFY　 /　 MAC MINI　 ·　 {summary["at"][:19].replace("T", " ")}　 ·　 {hist["version"]}</header>
<h1>Agent 工作记录</h1><p>{"自动合并暂停　" if summary["paused"] else ""}GitHub　{summary["upstream"]}　 ·　{review}　 ·　{rev.get("at", "")[:19]}</p>
<section><article>已同步 / 上游总数<strong>{number("count"):,} / {number("total"):,}</strong></article><article>开放 Issue<strong>{stats["issues"]["active"]:,}</strong></article><article>开放 PR<strong>{stats["pullRequests"]["active"]:,}</strong></article><article>当前版本已评审<strong>{reviewed:,}</strong></article></section>
<p>Discord　{feed("discord")}　 ·　 X @dify_ai / @DifyJapan　{"公开搜索" if chan.get("x_mode") == "indexed" else "API" if chan.get("x_mode") == "api" else ""} {feed("x")}　 ·　 r/difyai 公开搜索 {feed("reddit")}　 ·　复盘　{esc(info.get("phase", "等待"))}　{esc(info.get("at", "")[:16])}</p>
<h2>自动开发与发版　<a href="https://github.com/weepsdanky/dify/pulls?q=is%3Apr">查看 fork ↗</a></h2>{cards or "等待可验证的低风险需求"}
<details><summary>最近一次复盘与测试规范</summary><p>已复测 {esc(str(info.get("checked", [])))}　·　{esc(str(info.get("errors", [])))}</p>{"".join("<p>" + esc(s) + "</p>" for s in info.get("lessons", []))}</details>
<h2>评审与原始记录</h2><p>PR 评审仅覆盖描述和部分差异。展开条目查看结论与验收方式。</p>
<select id="scope"><option value="done">已评审</option><option value="open">开放项</option><option value="todo">待评审</option><option value="all">全部历史</option></select>
<select id="kind"><option value="">所有类型</option><option value="issues">Issue</option><option value="pullRequests">PR</option><option value="x">X</option><option value="discord">Discord</option><option value="reddit">Reddit</option></select>
<input id="query" placeholder="按标题、编号或结论查找"><button id="prev">上一页</button><button id="next">下一页</button><span id="count"></span><div id="list"></div>
<script>const rows="""
        + json.dumps(rows, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        + """;
const el=id=>document.getElementById(id);let start=0;
function show(){
 const sc=el('scope').value,k=el('kind').value,q=el('query').value.trim().toLowerCase().replace(/^#/,'');
 const data=rows.filter(r=>(!k||k===r[1])&&(sc==='all'||(sc==='done'?r[5]:r[2]==='OPEN'&&(sc==='open'||!r[5])))&&(!q||[r[0],r[3],r[6]].join(' ').toLowerCase().includes(q)));
 el('count').textContent=data.length+' 条 · 第 '+(1+start/30)+' 页';el('list').replaceChildren();
 el('next').disabled=start+30>=data.length;el('prev').disabled=start===0;
 for(const [num,type,state,title,date,at,raw,link] of data.slice(start,start+30)){
 const v=raw?JSON.parse(raw):null, box=document.createElement('details');
 const put=(tag,text)=>{const x=document.createElement(tag);x.textContent=text;box.append(x);return x};
 const kind=type==='issues'?'Issue':type==='pullRequests'?'PR':type;
 put('summary',kind+' #'+num+'　'+(v?({low:'低风险',medium:'中风险',high:'高风险'}[v.risk]+'　'+v.finding):title));
 if(v){put('p',title);put('p','处理建议　'+v.action);put('p','验收　'+v.acceptance)}
 put('small',state+'　更新 '+date+(v?'　评审 '+at.slice(0,19).replace('T',' '):'')+'　');
 if(num>0)put('a','原文 ↗').href='https://github.com/langgenius/dify/'+(kind==='PR'?'pull/':'issues/')+num;
 if(num<0&&link&&(link.startsWith('https://x.com/')||link.startsWith('https://www.reddit.com/')))put('a','公开来源 ↗').href=link;
 el('list').append(box);
 }}
for(const id of ['scope','kind','query'])el(id).oninput=()=>{start=0;show()};
el('next').onclick=()=>{start+=30;show()};el('prev').onclick=()=>{start-=30;show()};show();
setInterval(()=>{if(!document.querySelector('details[open]')&&!el('query').value&&start===0&&el('scope').value==='done'&&!el('kind').value)location.reload()},60000);
</script></html>"""
    )
    tmp = d.STATE / "board.tmp"
    tmp.write_text(content)
    tmp.replace(d.STATE / "board.html")


if __name__ == "__main__":
    render(u.connect())
