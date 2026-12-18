"""Scheduled and manual local replay. Serialize with live deployments."""

import fcntl
import deploy as d
import local_ci


def main():
    with (d.STATE / "deploy.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        history = d.read("history.json", [])
        if not history:
            return
        sha = history[-1]["sha"]
        local_ci.gate(d, sha, history[-2]["sha"] if len(history) > 1 else None)
        if not d.healthy(sha)[0]:
            raise RuntimeError("Unhealthy deployment")


if __name__ == "__main__":
    main()
