"""Pinned tools for the isolated Linux arm64 CI worker."""

import base64
import hashlib
import io
import json
from pathlib import Path
import shutil
import subprocess
import time
import urllib.request
import zipfile

ROOT = Path.home() / ".local"
BIN = ROOT / "bin"


def get(url):
    for attempt in range(6):
        try:
            with urllib.request.urlopen(url, timeout=90) as response:
                return response.read()
        except OSError:
            if attempt == 5:
                raise
            time.sleep(2 + attempt)


def npm(package, version, binary):
    dist = json.loads(get(f"https://registry.npmjs.org/{package}/{version}"))["dist"]
    payload = get(dist["tarball"])
    if dist["integrity"] != "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode():
        raise ValueError(package)
    dest = ROOT / package
    dest.mkdir(exist_ok=True, parents=True)
    subprocess.run(["tar", "xz", "-C", str(dest), "--strip-components=1"], input=payload, check=True)
    link = BIN / binary.split("/")[-1].split(".")[0]
    link.unlink(missing_ok=True)
    link.symlink_to(dest / binary)
    link.chmod(0o755)
    print(link, flush=True)


def main():
    BIN.mkdir(exist_ok=True, parents=True)
    data = json.loads(get("https://pypi.org/pypi/uv/0.14.0/json"))
    wheel = next(x for x in data["urls"] if x["filename"].endswith("manylinux_2_28_aarch64.whl"))
    content = get(wheel["url"])
    if hashlib.sha256(content).hexdigest() != wheel["digests"]["sha256"]:
        raise ValueError("uv")
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        with (
            z.open(next(n for n in z.namelist() if n.endswith("/uv"))) as src,
            (BIN / "uv").open("wb") as dst,
        ):
            shutil.copyfileobj(src, dst)
        (BIN / "uv").chmod(0o755)
    print("uv installed", flush=True)
    subprocess.run(
        [BIN / "uv", "tool", "install", "--python", "3.13", "--no-build", "ast-grep-cli==0.51.4"], check=True
    )
    npm("@oven/bun-linux-aarch64", "1.4.5", "bin/bun")
    npm("node-linux-arm64", "24.24.0", "bin/node")
    npm("pnpm", "12.25.1", "bin/pnpm.mjs")
    npm("npm", "11.6.2", "bin/npm-cli.js")
    (BIN / "npm").unlink(missing_ok=True)
    (BIN / "npm").symlink_to(ROOT / "npm/bin/npm-cli.js")


if __name__ == "__main__":
    main()
