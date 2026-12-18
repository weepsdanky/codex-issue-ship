"""One authorized queue pass in a macOS GUI LaunchAgent."""

import fcntl
import json
import sys

import deploy as d

sys.path.insert(0, str(d.HOME / "controller"))
import ship

TARGET = "weepsdanky/dify"
TRACKER = "weepsdanky/codex-issue-ship"
CFG = d.STATE / "controller.json"
VERIFY = ship.verify


def verify(root, sha, cfg):
    files = (
        ship.git(root, "diff", "--no-renames", "--name-only", "-z", sha + "^", sha)
        .rstrip("\0")
        .split("\0")
    )
    ship.validate_paths(files, cfg["allow"])
    test = """python3 - <<'TEST'
import ast,json,sys,subprocess,pathlib
files=json.loads('''FILES''')
for name in files:
    p=pathlib.Path(name)
    if name.endswith('.py'):
        ast.parse(p.read_text(),filename=name,feature_version=(3,13))
        if name.startswith('scripts/test_'):
            subprocess.run([sys.executable,'-B',name],check=True,timeout=120)
    if name.endswith('.json'):
        json.loads(p.read_text())
    if name.endswith(('.ts','.tsx','.js','.jsx')):
        subprocess.run(['node','-e', '''const ts=require("typescript"), fs=require("fs"), path=process.argv[1];
const file=ts.createSourceFile(path,fs.readFileSync(path,"utf8"),ts.ScriptTarget.Latest);
for(const d of file.parseDiagnostics) console.error(d.messageText);
if(file.parseDiagnostics.length) process.exit(1);''',name], check=True,timeout=90)
TEST""".replace("FILES", json.dumps(files))
    return VERIFY(root, sha, dict(cfg, test=test))


def main():
    lock = (d.STATE / "issues.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    d.save("issues.json", dict(at=d.now(), phase="polling"))
    try:
        if ship.api_user()["login"] != "weepsdanky":
            raise RuntimeError("Check gh account")
        ship.run("codex", "login", "status")
        if not CFG.exists():
            ship.run(
                sys.executable,
                str(d.HOME / "controller/ship.py"),
                "--config",
                str(CFG),
                "init",
                TARGET,
                "--tracker",
                TRACKER,
                "--base",
                "main",
                "--mode",
                "pr",
                "--image",
                "difyship-check:1",
                "--allow",
                "web/",
                "--allow",
                "api/",
                "--allow",
                "scripts/",
                "--allow",
                "dify-agent/",
                "--allow",
                "packages/",
                "--test",
                'echo "Run via bin/issues.py for the scoped verifier" >&2; exit 1',
            )
        cfg = json.loads(CFG.read_text())
        if (cfg["repo"], cfg["tracker"], cfg["mode"], cfg["base"]) != (TARGET, TRACKER, "pr", "main"):
            raise RuntimeError("Unexpected worker configuration")
        ship.verify = verify
        queue = d.STATE / "queue"
        queue.mkdir(exist_ok=True)
        failures = []
        process = ship.process

        def handle(config, number, folder):
            try:
                process(config, number, folder)
                (folder / f"{number}.error").unlink(missing_ok=True)
            except Exception:
                (folder / f"{number}.error").write_text(d.now())
                failures.append(number)
                raise

        ship.process = handle
        ship.watch_once(cfg, queue)
        for p in queue.glob("*.error"):
            num = int(p.stem)
            if num not in failures:
                i = ship.api(TRACKER, f"/issues/{num}")
                if i["state"] != "open" or not any(a["name"] == ship.LABEL for a in i["labels"]):
                    p.unlink()
                else:
                    failures.append(num)
        d.save(
            "issues.json",
            dict(
                at=d.now(),
                phase="attention" if failures else "ready",
                failed=failures,
                prs=[
                    json.loads(p.read_text())["url"]
                    for p in queue.glob("*.json")
                    if "url" in json.loads(p.read_text())
                ],
            ),
        )
    except Exception as e:
        d.save("issues.json", dict(at=d.now(), phase="error", error=type(e).__name__))
        raise


if __name__ == "__main__":
    main()
