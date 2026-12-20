"""Package the standalone build of a reviewed web repair, without a host source mount."""

import fcntl
import shutil
import io
import re
import subprocess as sp
import tarfile
import tempfile
import time
from pathlib import Path, PurePosixPath

import deploy as d
import nightly

RECIPE = b"""FROM node:24-bookworm-slim
WORKDIR /app
ENV MARKETPLACE_API_URL=https://marketplace.dify.ai MARKETPLACE_URL=https://marketplace.dify.ai
ENV CONSOLE_API_URL=http://127.0.0.1:5001 APP_API_URL=http://127.0.0.1:5001 TZ=UTC
EXPOSE 3000
ENV NODE_ENV=production DEPLOY_ENV=PRODUCTION PORT=3000 HOSTNAME=0.0.0.0 NEXT_TELEMETRY_DISABLED=1
COPY --chown=1001:1001 web/.next/standalone/ ./targets/next/
COPY --chmod=755 web/docker/entrypoint.sh ./entrypoint.sh
USER 1001:1001
ENTRYPOINT ["/bin/bash","./entrypoint.sh"]
"""
PROBE = """fetch('http://127.0.0.1:3000/install').then(async r=>{
if(!r.ok || !(await r.text()).includes('<html')) process.exit(1)
}).catch(()=>process.exit(1))"""


def build_main(sha, tree):
    """Build an already merged web update in a separate guest checkout."""
    if not re.fullmatch("[a-f0-9]{40}", sha) or d.git("rev-parse", sha + "^{tree}") != tree:
        raise ValueError("Invalid release tree")
    d.git("merge-base", "--is-ancestor", sha, "origin/main")
    with (d.STATE / "web-ci.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if shutil.disk_usage(d.HOME).free < 14 * 1024**3:
            raise nightly.WorkerError("host-disk")
        nightly.boot()
        nightly.guard("release-reset")
        try:
            nightly.upload("guest_ci.sh")
            with sp.Popen(["git", "-C", d.SRC, "archive", sha], stdout=sp.PIPE) as proc:
                sp.run(
                    nightly.vm_args(
                        "bash",
                        "-ec",
                        'test "$(df --output=avail -k / | tail -1)" -ge 6291456; mkdir ~/release-web; cd ~/release-web; tar xf -',
                    ),
                    stdin=proc.stdout,
                    timeout=240,
                    check=True,
                )
                if proc.wait(timeout=20):
                    raise RuntimeError("Archive failed")
            log = d.HOME / "logs" / ("release-web-" + sha[:12] + ".log")
            with log.open("wb") as dest:
                nightly.guard("release", log=dest, timeout=1950)
            return package(tree, release=True)
        finally:
            nightly.guard("release-reset")


def package(tree, release=False):
    if not re.fullmatch("[a-f0-9]{40}", tree):
        raise ValueError("Invalid tree")
    cmd = nightly.vm_args(
        "bash",
        "-ec",
        ("cd ~/release-web; " if release else "cd ~/work; ")
        + "test -f web/.next/standalone/web/server.js; cp -a web/.next/static web/.next/standalone/web/.next/; cp -a web/public web/.next/standalone/web/; tar cf - web/.next/standalone web/docker/entrypoint.sh",
    )
    with tempfile.TemporaryDirectory(dir=d.HOME) as folder, tempfile.TemporaryFile(dir=folder) as context:
        with (
            sp.Popen(cmd, stdout=sp.PIPE) as proc,
            tarfile.open(fileobj=proc.stdout, mode="r|") as src,
            tarfile.open(fileobj=context, mode="w") as dst,
        ):
            info = tarfile.TarInfo("Dockerfile")
            info.size = len(RECIPE)
            dst.addfile(info, io.BytesIO(RECIPE))
            for item in src:
                p = PurePosixPath(item.name)
                if (
                    not (p.is_relative_to("web/.next/standalone") or str(p) == "web/docker/entrypoint.sh")
                    or ".." in p.parts
                    or p.name in (".env", ".env.local", ".npmrc")
                    or not (item.isfile() or item.isdir() or item.issym() or item.islnk())
                ):
                    raise ValueError("Unexpected build content")
                dst.addfile(item, src.extractfile(item) if item.isfile() else None)
            if proc.wait(timeout=60):
                raise RuntimeError("Artifact export failed")
        context.seek(0)
        iid = Path(folder) / "id"
        sp.run(
            [
                "docker",
                "build",
                "--network=none",
                "--iidfile",
                iid,
                "--label",
                "local.difyship.managed=true",
                "--label",
                "local.difyship.tree=" + tree,
                "-",
            ],
            stdin=context,
            timeout=600,
            check=True,
        )
        image = iid.read_text().strip()
    cid = d.run(
        "docker",
        "run",
        "--network=none",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges",
        "--memory=1024m",
        "-d",
        image,
    ).strip()
    try:
        for _ in range(25):
            time.sleep(1)
            if not sp.run(["docker", "exec", cid, "node", "-e", PROBE], check=False, timeout=12).returncode:
                d.save("web-proof-" + tree + ".json", {"tree": tree, "image": image, "at": d.now()})
                return image
        raise RuntimeError("Web smoke failed")
    finally:
        d.run("docker", "rm", "-f", cid)
