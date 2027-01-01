"""Interrupt a real keep-data uninstall on a disposable WSL registration."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import subprocess
import sys
import time


OWNER = "hcm-launch"
DISTRO = "Hcm-Replacement-Ubuntu"
STATE = Path("/var/tmp/hcm-native-removal-recovery")
BOOT = Path("/proc/sys/kernel/random/boot_id")
BOOTSTRAP = "/usr/local/lib/hermes-config-manager"
REVIEW = """
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from hcm.managed_tools_cli import service_review
review, _ = service_review(Path.home() / '.local/state/hermes-config-manager')
assert not review['running']
print(review['reference'])
"""
CUT = """
import os, sys
sys.path.insert(0, sys.argv[1])
from hcm import managed_service
advance = managed_service.advance

def after_delete(record, name, done, action):
    if name == 'service':
        action = interrupt_after(action, done)
    return advance(record, name, done, action)

def interrupt_after(action, done):
    def interrupt():
        action()
        assert done()
        os._exit(73)
    return interrupt

managed_service.advance = after_delete
managed_service.uninstall(sys.argv[2], 'keep')
"""
TYPE_PASSWORDS = """
import subprocess, sys, time
password = sys.stdin.read()
remaining = int(sys.argv[1])
seen = set()
started = time.monotonic()
while remaining and time.monotonic() - started < 220:
    windows = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', '^Hermes Container Manager$'],
                             capture_output=True, text=True, timeout=10).stdout.split()
    for window in windows:
        if window in seen:
            continue
        time.sleep(2)
        subprocess.run(['xdotool', 'windowfocus', window], check=True, timeout=10)
        subprocess.run(['xdotool', 'type', '--clearmodifiers', '--file', '-'],
                       input=password, text=True, check=True, timeout=10)
        subprocess.run(['xdotool', 'key', 'Return'], check=True, timeout=10)
        seen.add(window)
        remaining -= 1
        if not remaining:
            break
    time.sleep(.2)
if remaining:
    raise RuntimeError(f'Administrator terminal did not appear after {time.monotonic() - started:.1f}s (limit 220s).')
"""


def run(command, label, limit, **kwargs):
    started = time.monotonic()
    try:
        return subprocess.run(command, timeout=limit, **kwargs)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{label} timed out after {time.monotonic() - started:.1f}s (limit {limit}s).") from None


def volume_snapshot(owner, *, seed=False):
    from hcm import managed_runtime

    root = managed_runtime.verify_daemon(owner.pw_uid)
    result = {}
    for kind, name in managed_runtime.VOLUMES.items():
        data = root / "volumes" / name / "_data"
        folder = data / "files/default" if kind in {"library", "safe"} else data
        marker = folder / "hcm-native-removal-fixture"
        if seed and kind != "copy":
            with marker.open("xb") as stream:
                stream.write(secrets.token_bytes(32))
            os.chown(marker, *managed_runtime.AGENT)
        info = data.stat()
        result[kind] = [info.st_ino,
                        None if kind == "copy" else hashlib.sha256(marker.read_bytes()).hexdigest()]
    return result


def removal_phase():
    from hcm import managed_service

    if managed_service.UNIT_PATH.exists() or list((managed_service.CODE / "hcm").glob("*.py")):
        raise RuntimeError("The fixture did not reach protected service deletion.")
    record = managed_service.retention_record()
    return record["phase"], record["steps"].get("service"), managed_service.removal_reference(record)


def interrupt(owner):
    from hcm import managed_service

    if not managed_service.UNIT_PATH.is_file() or managed_service.RETAINED.exists():
        raise RuntimeError("The removal fixture requires a fresh installed protected service.")
    STATE.mkdir(mode=0o700)
    home = Path(owner.pw_dir)
    tools = home / ".local/share/hermes-managed-tools"
    version = (tools / "current").read_text().strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-dev)?", version):
        raise RuntimeError("The retained tools pointer did not identify a version.")
    before = volume_snapshot(owner, seed=True)
    check = run(["runuser", "-u", OWNER, "--", "/usr/bin/python3", "-I", "-B", "-c", REVIEW,
                 str(tools / "releases" / version)], "Exact keep-data review", 30, capture_output=True, text=True)
    approved = check.stdout.strip()
    if check.returncode != 0 or not re.fullmatch(r"[a-f0-9]{64}", approved):
        raise RuntimeError("The ordinary owner could not review the exact protected installation.")
    child = run(["/usr/bin/python3", "-I", "-B", "-c", CUT, BOOTSTRAP, approved], "Interrupted uninstall", 240,
                env={**os.environ, "SUDO_UID": str(owner.pw_uid)}, capture_output=True)
    if child.returncode != 73:
        raise RuntimeError("The uninstall did not stop at the test interruption after file deletion.")
    phase, checkpoint, reference = removal_phase()
    if (phase, checkpoint) != ("removing", "intent") or volume_snapshot(owner) != before:
        raise RuntimeError("Interrupted uninstall changed retained data or finished the removal checkpoint.")
    (STATE / "proof.json").write_text(json.dumps({"boot": BOOT.read_text().strip(), "reference": reference, "volumes": before}))
    print("PASS: interrupted real keep-data uninstall after protected service deletion", flush=True)


def owner_review(choice):
    from installed_boundary import terminal

    password = sys.stdin.read()
    checks = {
        "cancel": ("n", 1, "Cancelled."),
        "resume": ("y", 2, None),
        "complete": (None, 1, "Managed Hermes removal is complete."),
    }
    final, count, expected = checks[choice]
    answers = [("Check protected removal records", "y")]
    if final is not None:
        answers.append(("Resume the recorded keep-data removal.", final))
    with subprocess.Popen([sys.executable, "-I", "-c", TYPE_PASSWORDS, str(count)], stdin=subprocess.PIPE, text=True) as sender:
        try:
            sender.stdin.write(password)
            sender.stdin.close()
            started = time.monotonic()
            try:
                status, output = terminal([str(Path.home() / ".local/bin/hermes-managed-remove")], answers, seconds=240)
            except AssertionError:
                raise RuntimeError(f"The retained command timed out after {time.monotonic() - started:.1f}s (limit 240s).") from None
            started = time.monotonic()
            try:
                entered = sender.wait(timeout=5)
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"Administrator input did not finish after {time.monotonic() - started:.1f}s (limit 5s).") from None
            if status != 0 or (expected is not None and expected not in output) or entered != 0:
                raise RuntimeError(f"The retained command did not confirm {choice} through the owner terminal.")
        finally:
            if sender.poll() is None:
                sender.terminate()


def recover(owner):
    evidence = json.loads((STATE / "proof.json").read_text())
    if BOOT.read_text().strip() == evidence["boot"]:
        raise RuntimeError("The WSL kernel did not reboot after interruption.")
    run(["systemctl", "start", "docker"], "Docker following WSL reboot", 90, check=True)
    initial = ("removing", "intent", evidence["reference"])
    if removal_phase() != initial or volume_snapshot(owner) != evidence["volumes"]:
        raise RuntimeError("The pending removal or retained data changed during reboot.")
    if "sudo" in subprocess.check_output(["id", "-nG", OWNER], text=True, timeout=10).split():
        raise RuntimeError("The disposable owner already belonged to sudo.")
    password = secrets.token_hex(20)
    run(["/usr/sbin/usermod", "-aG", "sudo", OWNER], "Disposable sudo group setup", 15, check=True)
    try:
        run(["/usr/sbin/chpasswd"], "Disposable password setup", 15, input=f"{OWNER}:{password}\n", text=True, check=True)
        finished = None
        for choice in ("cancel", "resume", "complete"):
            run(["runuser", "-u", OWNER, "--", "xvfb-run", "-a", "/usr/bin/python3", __file__, choice],
                f"Standalone {choice} through the owner terminal", 270, input=password, text=True, check=True)
            phase = removal_phase()
            if choice == "cancel" and phase != initial:
                raise RuntimeError("Cancelling the refreshed removal review changed the protected checkpoint.")
            if choice == "resume" and phase[:2] != ("kept", "done"):
                raise RuntimeError("The retained command did not finish protected removal.")
            if choice != "cancel":
                menus = Path(owner.pw_dir) / ".local/share/applications"
                if any(os.path.lexists(menus / f"hcm-hermes-{role}.desktop") for role in ("local", "cloud")):
                    raise RuntimeError("Standalone recovery left a retired managed Desktop entry registered.")
            if choice == "complete" and phase != finished:
                raise RuntimeError("Re-running the completed command changed the protected record.")
            if volume_snapshot(owner) != evidence["volumes"]:
                raise RuntimeError("Standalone recovery changed the retained volume identities or fixture data.")
            if choice == "resume":
                finished = phase
    finally:
        try:
            run(["/usr/bin/passwd", "-l", OWNER], "Disposable password cleanup", 15, check=True, stdout=subprocess.DEVNULL)
        finally:
            run(["/usr/bin/gpasswd", "-d", OWNER, "sudo"], "Disposable sudo group cleanup", 15, check=True, stdout=subprocess.DEVNULL)
    print("PASS: retained command re-reviewed and completed keep-data removal after WSL reboot", flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("interrupt", "recover", "cancel", "resume", "complete"))
    args = parser.parse_args()
    owner = pwd.getpwnam(OWNER)
    guard = Path(owner.pw_dir) / ".local/state/hcm-package"
    backend = Path(owner.pw_dir) / ".local/share/hermes-container-manager/backend"
    if (os.environ.get("WSL_DISTRO_NAME") != DISTRO or "wsl2" not in os.uname().release.lower()
            or os.path.lexists(backend) or not (guard / "wsl-pair-removal.json").is_file()):
        raise RuntimeError("Use only the disposable WSL fixture after normal Windows package removal.")
    if args.stage in {"interrupt", "recover"} and os.getuid() == 0:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        (interrupt if args.stage == "interrupt" else recover)(owner)
    elif args.stage in {"cancel", "resume", "complete"} and os.getuid() == owner.pw_uid:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
        owner_review(args.stage)
    else:
        raise RuntimeError("The recovery test stage has the wrong fixture user.")
