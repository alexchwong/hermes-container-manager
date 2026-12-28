"""Interrupt the real packaged installer on the fresh run-installed-browser.sh fixture."""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


ROLE_CREATE = [b"create", b"--name", b"hcm-cloud-hermes"]
VOLUMES = ["hcm-cloud-library", "hcm-library-copy", "hcm-local-safe", "hcm-cloud-home", "hcm-local-home"]


def matches(args, stage):
    prefix = [b"/usr/bin/docker", b"--host", b"unix:///run/docker.sock", *stage]
    return args[:len(prefix)] == prefix


def volume_ids():
    volumes = json.loads(subprocess.check_output(["docker", "volume", "inspect", *VOLUMES]))
    assert {item["Name"] for item in volumes} == set(VOLUMES)
    return {item["Name"]: Path(item["Mountpoint"]).stat().st_ino for item in volumes}


def inspect_setup(command):
    raw = subprocess.check_output([*command[:-2], "inspect-recovery", command[-1]])
    result = json.loads(raw)
    assert result["detailState"] == "incomplete" and result["footprint"] == "Incomplete"
    ref = result["setupReference"]
    assert len(ref) == 64
    return ref


def checked_command(command, stale=None):
    reference = inspect_setup(command)
    for wrong in (None, "0" * 64, *([stale] if stale else [])):
        refused = subprocess.run(command + (["--reference", wrong] if wrong else []), capture_output=True)
        assert refused.returncode and b"HCM-FAILURE:recovery-changed" in refused.stderr
        assert b"pulling the managed" not in refused.stdout and inspect_setup(command) == reference
    return [*command, "--reference", reference]


def interrupt(command, stage):
    # Observe the actual Docker child, without test hooks in the privileged installer.
    with subprocess.Popen(command, start_new_session=True) as process:
        children = Path(f"/proc/{process.pid}/task/{process.pid}/children")
        deadline = time.monotonic() + 960
        try:
            while process.poll() is None and time.monotonic() < deadline:
                for pid in children.read_text().split():
                    try:
                        args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
                    except FileNotFoundError:
                        continue
                    if matches(args, stage):
                        os.killpg(process.pid, signal.SIGHUP)
                        assert process.wait(timeout=15) == -signal.SIGHUP
                        print("PASS cancelled installer during", *stage, flush=True)
                        return
                time.sleep(.005)
            raise AssertionError(f"Installer did not reach {stage}, exit={process.poll()}")
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)


if __name__ == "__main__":
    fixture = Path("/var/tmp/hcm-installed-browser")
    protected = Path("/var/lib/hermes-config-manager")
    if len(sys.argv) != 4 or sys.argv[2] != str(fixture / "candidate"):
        raise SystemExit("Requires the disposable packaged installer.")
    command = ["/usr/bin/python3", "-I", sys.argv[2] + "/hcm/managed_service.py", "install", sys.argv[3]]
    identity = protected / "owner.json"
    saved = fixture / "resume-proof"
    if sys.argv[1] == "--finish-disposable":
        before = json.loads(saved.read_text())
        assert volume_ids() == before["volumes"]
        subprocess.run(checked_command(command, before["reference"]), check=True)
        assert volume_ids() == before["volumes"]
        print("PASS both interruptions refused stale comparisons and preserved all five volumes")
        raise SystemExit(0)
    if (sys.argv[1] != "--disposable" or protected.exists()
            or Path("/usr/local/lib/hermes-config-manager").exists()):
        raise SystemExit("Requires a fresh disposable installed-browser test machine.")
    interrupt(command, [b"image", b"pull"])
    original = identity.stat()
    (fixture / "owner-before").write_text(str(original.st_ino))
    resume = checked_command(command)
    interrupt(resume, ROLE_CREATE)
    with saved.open("x") as stream:
        os.fchmod(stream.fileno(), 0o600)
        json.dump(dict(reference=resume[-1], volumes=volume_ids()), stream)
    assert os.path.samestat(original, identity.stat())
    assert not (protected / "boundary.json").exists()
    safe = subprocess.check_output(["docker", "volume", "inspect", "--format", "{{.Mountpoint}}",
                                    "hcm-local-safe"], text=True).strip()
    marker = Path(safe) / "files/initial-setup.txt"
    with marker.open("xb") as stream:
        stream.write(b"before resume")
        os.fchown(stream.fileno(), 10000, 10000)
