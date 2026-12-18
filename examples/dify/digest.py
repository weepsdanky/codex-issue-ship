"""Archive the last completed 09:30 window even when the management laptop is asleep."""

import datetime as dt
import subprocess as sp
import sys
import daily
import deploy as d

_, end = daily.window(dt.datetime.now(daily.ZONE), True)
folder = d.HOME / "reports"
folder.mkdir(exist_ok=True)
path = folder / (end.date().isoformat() + ".md")
if (
    not path.exists()
    or "## 凌晨全量测试" not in path.read_text()
    or "待核实" in path.read_text()
    or "本地 CI —" in path.read_text()
):
    text = sp.check_output([sys.executable, d.HOME / "bin/daily.py", "--scheduled"], text=True, timeout=180)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)
print(path)
