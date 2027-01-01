"""Interrupt and recover a keep-data uninstall on a disposable test system."""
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
UBUNTU_STATE = Path("/var/tmp/hcm-native-removal-recovery-ubuntu")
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


def retained_inventory(owner, *, seed=False):
    from hcm import desktop_client, managed_backup, managed_runtime, managed_service

    home = Path(owner.pw_dir)
    state = home / ".local/state/hermes-config-manager"
    protected = managed_service.STATE
    if seed:
        config = managed_service.owner_configuration()
        runtime = managed_service.runtime_for(config)
        root = managed_runtime.verify_daemon(owner.pw_uid)
        target = managed_backup.reserve_archive(protected, "uninstall")
        managed_backup.create_archive(protected, target, managed_service.home_roots(runtime, root),
                                      managed_service.archive_binding(config))
        # No root writes into owner directories. Preserve unrelated launchers,
        # backups and preferences beside the managed data.
        create = """import os, sys
from pathlib import Path
for name in sys.argv[1:]:
    path = Path(name)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with path.open("xb") as stream:
        stream.write(os.urandom(32))
"""
        run(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-I", "-c", create,
             str(home / ".local/bin/unrelated-helper"), str(home / "fixture-owner-backup.zip"),
             str(state / "fixture-relay.json")], "Seed unrelated owner assets", 10, check=True)
    files = [home / ".local/bin/unrelated-helper", home / "fixture-owner-backup.zip", state / "fixture-relay.json"]
    files.extend((state / desktop_client.DESKTOP_PREFERENCES).glob("*/preferences.json"))
    files.extend(path for path in (protected / "backups").rglob("*") if path.is_file())
    assert any(path.suffix == ".zip" and path.parent == protected / "backups" for path in files)
    snapshot = {}
    for path in files:
        with path.open("rb") as stream:
            snapshot[str(path)] = hashlib.file_digest(stream, "sha256").hexdigest()
    return {"assignments": managed_service.assignment_fingerprint(), "assets": snapshot}


def confirm_retirement():
    from hcm import managed_runtime, managed_service

    record = managed_service.retention_record()
    assert record["authorityRetired"] is True and record["steps"]["bindings"] == "done"
    assert not set(record["boundary"]["roles"].values()).intersection(managed_service.containers_present())
    for role, policy in managed_service.policy_paths().items():
        assert policy.read_bytes() == managed_service.fresh_policies()[role]
        assert not policy.with_name(managed_runtime.GATEWAY_TOKEN_FILE).exists()
    if managed_service.MODEL_ROUTE.exists():
        assert not json.loads(managed_service.MODEL_ROUTE.read_text())["enabled"]


def removal_phase():
    from hcm import managed_service

    if managed_service.UNIT_PATH.exists() or list((managed_service.CODE / "hcm").glob("*.py")):
        raise RuntimeError("The fixture did not reach protected service deletion.")
    record = managed_service.retention_record()
    return record["phase"], record["steps"].get("service"), managed_service.removal_reference(record)


def interrupt(owner, evidence_dir):
    from hcm import managed_service

    if not managed_service.UNIT_PATH.is_file() or managed_service.RETAINED.exists():
        raise RuntimeError("The removal fixture requires a fresh installed protected service.")
    evidence_dir.mkdir(mode=0o700)
    home = Path(owner.pw_dir)
    tools = home / ".local/share/hermes-managed-tools"
    version = (tools / "current").read_text().strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-dev)?", version):
        raise RuntimeError("The retained tools pointer did not identify a version.")
    before = volume_snapshot(owner, seed=True)
    inventory = retained_inventory(owner, seed=True)
    check = run(["runuser", "-u", owner.pw_name, "--", "/usr/bin/python3", "-I", "-B", "-c", REVIEW,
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
    (evidence_dir / "proof.json").write_text(json.dumps({"boot": BOOT.read_text().strip(), "reference": reference, "volumes": before, "inventory": inventory}))
    print("PASS: interrupted real keep-data uninstall after protected service deletion", flush=True)


def owner_review(choice, command):
    from installed_boundary import terminal

    password = sys.stdin.read()
    checks = {
        "cancel": ("n", 1, "Cancelled."),
        "blocked": ("y", 2, "Desktop cleanup is incomplete"),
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
                status, output = terminal([str(command)], answers, seconds=240)
            except AssertionError:
                raise RuntimeError(f"The retained command timed out after {time.monotonic() - started:.1f}s (limit 240s).") from None
            started = time.monotonic()
            try:
                entered = sender.wait(timeout=5)
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"Administrator input did not finish after {time.monotonic() - started:.1f}s (limit 5s).") from None
            if status != (1 if choice == "blocked" else 0) or (expected is not None and expected not in output) or entered != 0:
                raise RuntimeError(f"The retained command did not confirm {choice} through the owner terminal.")
        finally:
            if sender.poll() is None:
                sender.terminate()


def recovery_evidence(owner, evidence_dir):
    evidence = json.loads((evidence_dir / "proof.json").read_text())
    if BOOT.read_text().strip() == evidence["boot"]:
        raise RuntimeError("The kernel did not reboot after interruption.")
    run(["systemctl", "start", "docker"], "Docker following reboot", 90, check=True)
    initial = ("removing", "intent", evidence["reference"])
    if removal_phase() != initial or volume_snapshot(owner) != evidence["volumes"]:
        raise RuntimeError("The pending removal or retained data changed during reboot.")
    confirm_retirement()
    assert retained_inventory(owner) == evidence["inventory"]
    return initial, evidence["volumes"], evidence["inventory"]


def recover_through_command(owner, password, application_data, evidence, flags):
    from hcm.desktop_client import DESKTOP_PACKAGES
    initial, volumes, inventory = evidence
    packages = Path(owner.pw_dir) / ".local/state/hermes-config-manager" / DESKTOP_PACKAGES
    if not password:
        raise RuntimeError("The disposable owner terminal needs its password for the recovery check.")
    finished = None
    for choice in ("cancel", "blocked", "resume", "complete"):
        # Owner can read the reviewed receipt but cannot retire it during
        # this attempt. Restore permissions before requesting a new review.
        command = ["runuser", "-u", owner.pw_name, "--"]
        if choice == "blocked":
            assert (packages / "current.json").is_file()
            run(command + ["chmod", "500", str(packages)], "Restrict fixture cleanup", 10, check=True)
        try:
            run(command + ["env", f"XDG_DATA_HOME={application_data}", "xvfb-run", "-a",
                           "/usr/bin/python3", __file__, choice, *flags],
                f"Standalone {choice} through the owner terminal", 270, input=password, text=True, check=True)
        finally:
            if choice == "blocked":
                run(command + ["chmod", "700", str(packages)], "Restore fixture cleanup", 10, check=True)
        assert retained_inventory(owner) == inventory
        confirm_retirement()
        assert (packages / "current.json").exists() == (choice in ("cancel", "blocked"))
        phase = removal_phase()
        if choice == "cancel" and phase != initial:
            raise RuntimeError("Cancelling the refreshed removal review changed the protected checkpoint.")
        if choice == "resume" and phase[:2] != ("kept", "done"):
            raise RuntimeError("The recovery command did not finish protected removal.")
        if choice in ("resume", "complete"):
            menus = application_data / "applications"
            if any(os.path.lexists(menus / f"hcm-hermes-{role}.desktop") for role in ("local", "cloud")):
                raise RuntimeError("Standalone recovery left a retired managed Desktop entry registered.")
        if choice == "complete" and phase != finished:
            raise RuntimeError("Re-running the completed command changed the protected record.")
        if volume_snapshot(owner) != volumes:
            raise RuntimeError("Standalone recovery changed the retained volume identities or fixture data.")
        if choice == "resume":
            finished = phase
    print("PASS: standalone command re-reviewed and completed keep-data removal after reboot", flush=True)


def recover_wsl(owner):
    evidence = recovery_evidence(owner, STATE)
    if "sudo" in subprocess.check_output(["id", "-nG", OWNER], text=True, timeout=10).split():
        raise RuntimeError("The disposable owner already belonged to sudo.")
    password = secrets.token_hex(20)
    run(["/usr/sbin/usermod", "-aG", "sudo", OWNER], "Disposable sudo group setup", 15, check=True)
    try:
        run(["/usr/sbin/chpasswd"], "Disposable password setup", 15, input=f"{OWNER}:{password}\n", text=True, check=True)
        recover_through_command(owner, password, Path(owner.pw_dir) / ".local/share", evidence, [])
    finally:
        try:
            run(["/usr/bin/passwd", "-l", OWNER], "Disposable password cleanup", 15, check=True, stdout=subprocess.DEVNULL)
        finally:
            run(["/usr/bin/gpasswd", "-d", OWNER, "sudo"], "Disposable sudo group cleanup", 15, check=True, stdout=subprocess.DEVNULL)


def native_fixture(owner):
    fixture = Path(owner.pw_dir) / ".local/state/hcm-desktop-reboot-fixture"
    root = Path("/usr/lib/hermes-container-manager")
    guard = Path("/var/lib/hcm-package")
    if ("wsl2" in os.uname().release.lower() or not (fixture / "completed").is_file()
            or os.path.lexists(root) or os.path.lexists(guard / "package-transaction.json")
            or not (guard / "hcm-package-guard").is_file()):
        raise RuntimeError("Use the native reboot fixture after both retained menu checks succeed.")
    return fixture


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("interrupt", "recover", "cancel", "blocked", "resume", "complete"))
    parser.add_argument("--native-owner")
    parser.add_argument("--extracted-command", type=Path)
    args = parser.parse_args()
    owner = pwd.getpwnam(args.native_owner or OWNER)
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    if args.native_owner:
        fixture = native_fixture(owner)
        command = args.extracted_command
        if args.stage != "interrupt":
            if command is None or not command.is_file() or not command.resolve().is_relative_to(fixture.resolve()):
                raise RuntimeError("Use the matching extracted recovery command from this Ubuntu fixture.")
        if args.stage in {"interrupt", "recover"}:
            if os.getuid() != 0 or os.environ.get("SUDO_UID") != str(owner.pw_uid):
                raise RuntimeError("Start the native recovery test with sudo from the disposable owner account.")
            if args.stage == "interrupt":
                interrupt(owner, UBUNTU_STATE)
            else:
                evidence = recovery_evidence(owner, UBUNTU_STATE)
                flags = ["--native-owner", owner.pw_name, "--extracted-command", str(command)]
                recover_through_command(owner, sys.stdin.read(), fixture / "data", evidence, flags)
        elif os.getuid() == owner.pw_uid:
            owner_review(args.stage, command)
        else:
            raise RuntimeError("Start the terminal from the disposable owner account.")
        raise SystemExit(0)

    home = Path(owner.pw_dir)
    guard = home / ".local/state/hcm-package"
    backend = home / ".local/share/hermes-container-manager/backend"
    if (args.extracted_command is not None or os.environ.get("WSL_DISTRO_NAME") != DISTRO
            or "wsl2" not in os.uname().release.lower() or os.path.lexists(backend)
            or not (guard / "wsl-pair-removal.json").is_file()):
        raise RuntimeError("Use only the disposable WSL fixture after normal Windows package removal.")
    if args.stage in {"interrupt", "recover"} and os.getuid() == 0:
        if args.stage == "interrupt":
            interrupt(owner, STATE)
        else:
            recover_wsl(owner)
    elif args.stage in {"cancel", "blocked", "resume", "complete"} and os.getuid() == owner.pw_uid:
        command = home / ".local/bin/hermes-managed-remove"
        if args.stage in ("blocked", "resume"):
            fixture = home / "hcm-fixture-deb"
            run(["sha256sum", "--check", "--status", "candidate.sha256"], "Matching DEB", 20, cwd=fixture, check=True)
            command = fixture / "extracted/usr/lib/hermes-container-manager/backend/packaging/hcm-managed-remove"
        owner_review(args.stage, command)
    else:
        raise RuntimeError("The recovery test stage has the wrong fixture user.")
