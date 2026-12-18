"""Read an expected shell step only from the trusted main workflow in the CI guest."""

import json
import sys
from pathlib import Path
import yaml


def extract(workflow, job, match, shard, version):
    spec = yaml.load(Path(".github/workflows/" + workflow + ".yml").read_text(), Loader=yaml.BaseLoader)
    if match == "services" and job == "vector-backends":
        services = {}
        for name, config in spec["jobs"][job]["services"].items():
            services[name] = {
                "image": config["image"],
                "ports": ["127.0.0.1:" + p for p in config["ports"]],
                "environment": config.get("env", {}),
            }
            if name == "elasticsearch":
                services[name]["healthcheck"] = {
                    "test": ["CMD", "curl", "-fsS", "http://localhost:9200/_cluster/health"],
                    "interval": "10s",
                    "timeout": "5s",
                    "retries": 30,
                }
        return json.dumps({"services": services})
    candidates = [
        s["run"]
        for s in spec["jobs"][job]["steps"]
        if (match in s.get("run", "") or match == s.get("name") and "run" in s)
    ]
    if len(candidates) != 1:
        raise ValueError(f"Workflow drift: {workflow}/{job}/{match}")
    cmd = candidates[0]
    for k, v in {
        "shardIndex": shard,
        "shardTotal": "2",
        "pg-version": version,
        "mysql-version": version,
        "shard": shard,
    }.items():
        cmd = cmd.replace("${{ matrix." + k + " }}", v)
    if "${{" in cmd:
        raise ValueError("Unresolved Actions expression")
    if workflow == "knowledge-fs-ci":
        return cmd
    return (
        cmd.replace("--download-web-build ", "")
        .replace("-n auto", "-n 2")
        .replace("uv run --project api ", "uv run --project api --no-sync ")
        .replace("--no-sync --no-sync ", "--no-sync ")
    )


if __name__ == "__main__":
    print(extract(*sys.argv[1:]))
