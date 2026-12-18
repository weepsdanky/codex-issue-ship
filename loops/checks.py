"""Shared local checks, also used by the Dify deployment adapter."""

import subprocess as sp
from pathlib import Path

# Test that both sync implementations respect existing values and never evaluate .env contents.
ENV_TEST = r"""
import pathlib,tempfile,subprocess
for binary,ext in [('bash','sh'),('python3','py')]:
 with tempfile.TemporaryDirectory() as tmp:
  root=pathlib.Path(tmp)
  file=root/'.env'
  original='# note\nexport COMPOSE_PROFILES=qdrant,postgresql\nexported=yes\n  export\tEXTRA=a=b\nEMPTY=\nREGULAR=other\n'
  file.write_text(original)
  (root/'.env.example').write_text('COMPOSE_PROFILES=weaviate\nEXTRA=test\nexported=no\nEMPTY=default\nREGULAR=old\nNEW_KEY=added\n')
  for i in range(2):
   cmd=[binary,'/src/docker/dify-env-sync.'+ext]
   subprocess.run(cmd,cwd=tmp,check=True,capture_output=True,timeout=12)
   contents=file.read_text()
   assert contents.startswith(original)
   assert [v for v in contents[len(original):].splitlines() if v and not v.startswith('#')]==['NEW_KEY=added']
   if i: assert contents==first
   first=contents
"""


def check(root, script, api=False, image="dify-loop:1"):
    opts = []
    if api:
        # Reuse runtime dependencies, load the module under test from the archived tree.
        image = sp.check_output(
            ["docker", "inspect", "difyship-api-1", "--format", "{{.Image}}"],
            text=True,
            timeout=15,
        ).strip()
        opts = ["-e", "PYTHONPATH=/src/api:/app/api"]

    return sp.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--read-only",
            "--cap-drop=ALL",
            "--security-opt=no-new-privileges",
            "--user=65534:65534",
            "--memory=512m",
            "--pids-limit=48",
            "--cpus=1",
            "--tmpfs=/tmp:rw,nosuid,size=64m",
            "-e",
            "PYTHONPATH=/src",
            "--mount",
            f"type=bind,src={root},dst=/src,readonly",
            "-w",
            "/src",
            "-e",
            "HOME=/tmp",
            "-e",
            "PYTHONDONTWRITEBYTECODE=1",
            *opts,
            "--entrypoint",
            "python3",
            "-i",
            image,
            "-B",
            "-",
        ],
        input=script,
        text=True,
        timeout=80,
        capture_output=True,
    )


def existing_tests(root, paths):
    cases = set()
    for name in paths:
        if not name.startswith("api/") or not name.endswith(".py"):
            continue
        rel = Path(name).relative_to("api")
        candidate = Path("api/tests/unit_tests") / rel.parent / ("test_" + rel.name)
        if name.startswith("api/core/rag/splitter/"):
            candidate = Path("api/tests/unit_tests/core/rag/splitter/test_text_splitter.py")
        if not (root / candidate).is_file():
            return False
        cases.add(str(candidate))
    if not cases:
        return True
    script = (
        "import pytest,sys;sys.exit(pytest.main("
        + repr(
            [
                "-o",
                "addopts=-p no:opik -p no:langsmith_plugin -p no:deepeval --import-mode=importlib",
                "-q",
                "-p",
                "no:cacheprovider",
                "--disable-warnings",
                "--tb=short",
                "--noconftest",
                *sorted(cases),
            ]
        )
        + "))"
    )
    result = check(root, script, True)
    return result.returncode == 0 and " passed" in result.stdout
