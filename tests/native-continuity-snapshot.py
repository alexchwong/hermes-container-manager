"""Capture live protected service, gateway and HCM backend identities."""
import json
from pathlib import Path
import pwd
import subprocess
import sys


def snapshot(owner):
    uid = pwd.getpwnam(owner).pw_uid
    service = subprocess.check_output([
        "systemctl", "show", "hermes-config-manager.service",
        "--property=InvocationID", "--property=MainPID", "--property=ActiveState",
        "--property=NRestarts",
    ], text=True, timeout=12)
    fields = dict(line.split("=", 1) for line in service.splitlines())
    if fields.get("ActiveState") != "active" or not fields.get("InvocationID") or fields.get("MainPID") == "0":
        raise RuntimeError("The protected service is not active.")
    records = json.loads(subprocess.check_output(["docker", "inspect", "hcm-cloud-hermes"], text=True, timeout=12))
    container, = records
    state = container["State"]
    health = state.get("Health", {}).get("Status")
    if not state["Running"] or not state["Pid"] or health in {"unhealthy", "starting"}:
        raise RuntimeError("The real Cloud gateway is not running and healthy enough for the continuity check.")
    workers = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            argv = (proc / "cmdline").read_bytes().split(b"\0")
            if any(b'run_module("hcm.desktop_session"' in arg for arg in argv):
                start = (proc / "stat").read_text().rsplit(") ", 1)[1].split()[19]
                workers.append([proc.name, start])
        except (OSError, IndexError):
            continue
    if len(workers) != 1:
        raise RuntimeError("Could not verify exactly one ordinary HCM backend.")
    return {"boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "service": fields,
            "gateway": [container["Id"], state["StartedAt"], container["RestartCount"], health],
            "backend": workers[0]}


if __name__ == "__main__":
    print(json.dumps(snapshot(sys.argv[1]), sort_keys=True))
