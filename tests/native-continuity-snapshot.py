"""Capture live protected service, gateway and HCM backend identities."""
import argparse
import json
from pathlib import Path
import pwd
import subprocess
import time


def identities(uid, *, backend=False):
    found = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            matched = (any(b'run_module("hcm.desktop_session"' in arg for arg in argv) if backend else
                       len(argv) == 5 and argv[2].endswith(b"/hcm-managed-tools") and argv[3:] == [b"role", b"cloud"])
            if matched:
                start = (proc / "stat").read_text().rsplit(") ", 1)[1].split()[19]
                found.append([proc.name, start])
        except (OSError, IndexError):
            continue
    return found


def observe_role(owner, source, expect_open):
    account = pwd.getpwnam(owner)
    workers = identities(account.pw_uid)
    if not expect_open:
        if workers:
            raise RuntimeError("The continuity control expected the independent Desktop to be closed.")
        return None
    if len(workers) != 1:
        raise RuntimeError("Could not verify exactly one independent Cloud Desktop client.")
    probe = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.desktop_client import open_gateway
from hcm.managed_files import owner_token

connection, result = open_gateway("cloud", "status", owner_token(Path.home() / ".local/state/hermes-config-manager"))
connection.close()
raise SystemExit(0 if result["status"] == "connected" else 1)
"""
    subprocess.run(["runuser", "-u", owner, "--", "/usr/bin/python3", "-I", "-B", "-c", probe, source],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12)
    return workers[0]


def snapshot(owner, source, expect_open, *, package_removed):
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
    workers = identities(uid, backend=True)
    if len(workers) != int(not package_removed):
        raise RuntimeError("The number of ordinary HCM backends did not match the package state.")
    return {"boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "service": fields,
            "gateway": [container["Id"], state["StartedAt"], container["RestartCount"], health],
            "backend": workers[0] if workers else None, "desktop": observe_role(owner, source, expect_open)}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner")
    parser.add_argument("backend")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--wait", action="store_true")
    parser.add_argument("--after-uninstall", action="store_true")
    args = parser.parse_args()
    if args.after_uninstall:
        account = pwd.getpwnam(args.owner)
        version = (Path(account.pw_dir) / ".local/share/hermes-managed-tools/current").read_text().strip()
        if not version or Path(version).name != version or version in {".", ".."}:
            raise RuntimeError("The local managed tools pointer is invalid.")
        args.backend = str(Path(account.pw_dir) / ".local/share/hermes-managed-tools/releases" / version)
    if args.wait:
        started = time.monotonic()
        while time.monotonic() - started < 140:
            try:
                observe_role(args.owner, args.backend, expect_open=args.desktop)
                break
            except (RuntimeError, subprocess.SubprocessError):
                time.sleep(0.5)
        else:
            raise RuntimeError(f"Independent Desktop did not connect after {time.monotonic() - started:.1f}s (limit 140s).")
    print(json.dumps(snapshot(args.owner, args.backend, args.desktop, package_removed=args.after_uninstall),
                     sort_keys=True))
