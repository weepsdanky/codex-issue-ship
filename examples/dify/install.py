import os
import plistlib
import subprocess as sp
from pathlib import Path

root = Path.home() / "DifyShip"
agents = Path.home() / "Library/LaunchAgents"
agents.mkdir(parents=True, exist_ok=True)
domain = f"gui/{os.getuid()}"
(root / "bin/launch").chmod(0o700)
for role, secs in [
    ("deploy", 90),
    ("prci", 60),
    ("nightly", 86400),
    ("repair", 120),
    ("scheduled", 21600),
    ("digest", 300),
    ("issues", 300),
    ("monitor", 300),
    ("upstream", 300),
    ("review", 300),
    ("loop", 60),
    ("board", 60),
    ("feeds", 1800),
    ("reflect", 21600),
]:
    label = "local.difyship." + role
    job = agents / (label + ".plist")
    spec = dict(
        Label=label,
        ProgramArguments=[str(root / "bin/launch"), role],
        StartInterval=secs,
        RunAtLoad=True,
        WorkingDirectory=str(root),
        StandardErrorPath=str(root / "logs/launch.err"),
        ProcessType="Background",
    )
    if role == "nightly":
        del spec["StartInterval"]
        spec["StartCalendarInterval"] = {"Hour": 1, "Minute": 0}
        spec["ProcessType"] = "Standard"
    if role == "prci":
        spec["ProcessType"] = "Standard"
    if (
        job.exists()
        and plistlib.loads(job.read_bytes()) == spec
        and sp.run(
            ["launchctl", "print", domain + "/" + label], stdout=sp.DEVNULL, stderr=sp.DEVNULL
        ).returncode
        == 0
    ):
        continue
    if job.exists():
        sp.run(["launchctl", "bootout", domain, str(job)], check=False)
    job.write_bytes(plistlib.dumps(spec))
    sp.run(["launchctl", "bootstrap", domain, str(job)], check=True)
    print("started", label)
