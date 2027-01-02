"""Capture live protected service, gateway and HCM backend identities."""
import argparse
import json
import os
from pathlib import Path
import pwd
import signal
import subprocess
import time


def identities(uid, *, backend=False, role="cloud"):
    found = []
    for proc in Path("/proc").iterdir():
        if not proc.name.isdecimal():
            continue
        try:
            if proc.stat().st_uid != uid:
                continue
            argv = (proc / "cmdline").read_bytes().rstrip(b"\0").split(b"\0")
            # The package guard's own command line repeats the backend's. Count only the backend.
            matched = (any(b'run_module("hcm.desktop_session"' in arg for arg in argv)
                       and not any(arg.endswith(b"/hcm-package-guard") for arg in argv) if backend else
                       len(argv) == 5 and argv[2].endswith(b"/hcm-managed-tools")
                       and argv[3:] == [b"role", role.encode("ascii")])
            if matched:
                start = (proc / "stat").read_text().rsplit(") ", 1)[1].split()[19]
                found.append([proc.name, start])
        except (OSError, IndexError):
            continue
    return found


def observe_role(owner, source, expect_open, *, role="cloud"):
    account = pwd.getpwnam(owner)
    workers = identities(account.pw_uid, role=role)
    if not expect_open:
        if workers:
            raise RuntimeError("The continuity control expected the independent Desktop to be closed.")
        return None
    if len(workers) != 1:
        raise RuntimeError(f"Could not verify exactly one independent {role.title()} Desktop client.")
    probe = """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.desktop_client import open_gateway
from hcm.managed_files import owner_token

connection, result = open_gateway(sys.argv[2], "status", owner_token(Path.home() / ".local/state/hermes-config-manager"))
connection.close()
raise SystemExit(0 if result["status"] == "connected" else 1)
"""
    subprocess.run(["runuser", "-u", owner, "--", "/usr/bin/python3", "-I", "-B", "-c", probe, source, role],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=12)
    return workers[0]


def snapshot(owner, source, expect_open, *, package_removed, role="cloud"):
    uid = pwd.getpwnam(owner).pw_uid
    service = subprocess.check_output([
        "systemctl", "show", "hermes-config-manager.service",
        "--property=InvocationID", "--property=MainPID", "--property=ActiveState",
        "--property=NRestarts",
    ], text=True, timeout=12)
    fields = dict(line.split("=", 1) for line in service.splitlines())
    if fields.get("ActiveState") != "active" or not fields.get("InvocationID") or fields.get("MainPID") == "0":
        raise RuntimeError("The protected service is not active.")
    records = json.loads(subprocess.check_output(["docker", "inspect", f"hcm-{role}-hermes"], text=True, timeout=12))
    container, = records
    state = container["State"]
    health = state.get("Health", {}).get("Status")
    if not state["Running"] or not state["Pid"] or health in {"unhealthy", "starting"}:
        raise RuntimeError(f"The {role.title()} gateway is not running and healthy enough for the continuity check.")
    workers = identities(uid, backend=True)
    if len(workers) != int(not package_removed):
        raise RuntimeError("The number of ordinary HCM backends did not match the package state.")
    return {"boot": Path("/proc/sys/kernel/random/boot_id").read_text().strip(), "service": fields,
            "gateway": [container["Id"], state["StartedAt"], container["RestartCount"], health],
            "backend": workers[0] if workers else None, "desktop": observe_role(owner, source, expect_open, role=role)}


def retained_backend(owner):
    account = pwd.getpwnam(owner)
    tools = Path(account.pw_dir) / ".local/share/hermes-managed-tools"
    version = (tools / "current").read_text().strip()
    if not version or Path(version).name != version or version in {".", ".."}:
        raise RuntimeError("The local managed tools pointer is invalid.")
    return str(tools / "releases" / version)


def wait_role(owner, source, *, role, expect_open, limit=140):
    started = time.monotonic()
    state = "connect" if expect_open else "exit"
    while time.monotonic() - started < limit:
        try:
            return observe_role(owner, source, expect_open, role=role)
        except (RuntimeError, subprocess.SubprocessError):
            time.sleep(0.5)
    raise RuntimeError(f"{role.title()} Desktop did not {state} after {time.monotonic() - started:.1f}s (limit {limit}s).")


def package_access(command, role):
    started = time.monotonic()
    try:
        return subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{role.title()} package guard check took {time.monotonic() - started:.1f}s (limit 20s).") from None


def check_removed_desktop(owner, application_data, package, role, *, wsl=False):
    source = retained_backend(owner)
    menu = application_data / "applications" / f"hcm-hermes-{role}.desktop"
    if not menu.is_file():
        raise RuntimeError(f"The {role.title()} menu entry did not survive HCM removal.")
    if wsl:
        home = Path(pwd.getpwnam(owner).pw_dir)
        guard = home / ".local/state/hcm-package"
        package_root = home / ".local/share/hermes-container-manager/backend"
        lock = guard / "package.lock"
        if not lock.is_file() or lock.is_symlink() or not (guard / "wsl-pair-removal.json").is_file():
            raise RuntimeError("The WSL removal did not retain the package guard and removal receipt.")
        probe = ["flock", "--exclusive", "--nonblock", "--conflict-exit-code", "42", str(lock), "/usr/bin/true"]
    else:
        guard = Path("/var/lib/hcm-package")
        package_root = Path("/usr/lib/hermes-container-manager")
        probe = ["dpkg", "-i", str(package)]
    guard_marker = guard / "package-transaction.json"
    if os.path.lexists(package_root) or os.path.lexists(guard_marker):
        raise RuntimeError("Package removal did not leave a stable independent launcher state.")
    observe_role(owner, source, False, role=role)
    command = ["runuser", "-u", owner, "--", "env", "-u", "WAYLAND_DISPLAY", f"XDG_DATA_HOME={application_data}",
               "xvfb-run", "-a", "bash", "-ec", 'gio launch "$1"; exec sleep infinity', "bash", str(menu)]
    with subprocess.Popen(command, start_new_session=True) as display:
        try:
            worker = wait_role(owner, source, role=role, expect_open=True)
            attempt = package_access(probe, role)
            refused = (attempt.returncode == 42 if wsl else
                       attempt.returncode != 0 and b"HCM or Hermes Desktop is in use" in attempt.stdout)
            if not refused or os.path.lexists(package_root) or os.path.lexists(guard_marker):
                raise RuntimeError(f"Exclusive package access did not refuse independent {role.title()} Desktop.")
            current = snapshot(owner, source, True, package_removed=True, role=role)
            if current["desktop"] != worker:
                raise RuntimeError(f"The package guard check interrupted independent {role.title()} Desktop.")
        finally:
            try:
                os.killpg(display.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            started = time.monotonic()
            try:
                display.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(display.pid, signal.SIGKILL)
                raise RuntimeError(f"Disposable {role.title()} display exit took {time.monotonic() - started:.1f}s (limit 10s).") from None
    wait_role(owner, source, role=role, expect_open=False, limit=20)
    if wsl and package_access(probe, role).returncode != 0:
        raise RuntimeError(f"The WSL package guard stayed busy after independent {role.title()} Desktop exited.")
    effect = "held the WSL package guard" if wsl else "blocked reinstall"
    print(f"PASS: standalone {role.title()} Desktop connected from its menu after HCM removal and {effect}", flush=True)


def check_removed_desktops(owner, application_data, package=None, *, wsl=False, rebooted=False):
    # Reuse the installed service's reviewed setup and its disposable model
    # process. Each menu is then opened with the chosen role already ready.
    from installed_model_route import activate_role, installed_assign, ollama_fixture

    if rebooted:
        activate_role(owner, "cloud")
    try:
        check_removed_desktop(owner.pw_name, application_data, package, "cloud", wsl=wsl)
    finally:
        activate_role(owner, "cloud", endpoint="stop")
    key, _port, _root, serving = ollama_fixture(owner, "native-removal-ollama")
    with serving():
        installed_assign(owner, {key: "local"})
    with serving():
        installed_assign(owner, {key: "local"})
        activate_role(owner, "local")
        try:
            check_removed_desktop(owner.pw_name, application_data, package, "local", wsl=wsl)
        finally:
            activate_role(owner, "local", endpoint="stop")


def installed_roles(owner, backend, application_data):
    from installed_model_route import activate_role, installed_assign, ollama_fixture

    home = Path(owner.pw_dir)
    wsl = "wsl2" in os.uname().release.lower()
    guard = home / ".local/state/hcm-package" if wsl else Path("/var/lib/hcm-package")

    def launch(role):
        command = ["runuser", "-u", owner.pw_name, "--", "env", f"XDG_DATA_HOME={application_data}",
                   f"HCM_DISPOSABLE_NATIVE_UBUNTU={os.environ.get('HCM_DISPOSABLE_NATIVE_UBUNTU', '')}",
                   str(guard / "hcm-package-guard"), *(["--private"] if wsl else []), "--",
                   "/usr/bin/python3", "-I", "-B", "tests/native-tools-repair.py", backend, "--disposable-role", role]
        started = time.monotonic()
        try:
            subprocess.run(command, timeout=240, check=True)
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{role} Desktop repair took {time.monotonic()-started:.1f}s (limit 240s)") from None

    if wsl:
        activate_role(owner, "cloud")
    try:
        launch("cloud")
    finally:
        activate_role(owner, "cloud", endpoint="stop")
    key, _, _, serving = ollama_fixture(owner, "hcm-before-removal-ollama")
    with serving():
        installed_assign(owner, {key: "local"})
    with serving():
        installed_assign(owner, {key: "local"})
        activate_role(owner, "local")
        try:
            launch("local")
        finally:
            activate_role(owner, "local", endpoint="stop")
        installed_assign(owner, {key: "neither"})
    if not wsl:
        activate_role(owner, "cloud")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner")
    parser.add_argument("backend")
    parser.add_argument("--desktop", action="store_true")
    parser.add_argument("--wait", action="store_true")
    removal = parser.add_mutually_exclusive_group()
    removal.add_argument("--installed-roles", type=Path)
    removal.add_argument("--after-uninstall", nargs=2, type=Path, metavar=("XDG_DATA_HOME", "DEB"))
    removal.add_argument("--after-wsl-reboot", metavar="BOOT_ID")
    removal.add_argument("--after-ubuntu-reboot", nargs=2, type=Path, metavar=("XDG_DATA_HOME", "DEB"))
    args = parser.parse_args()
    if args.installed_roles:
        assert os.environ.get("HCM_DISPOSABLE_NATIVE_UBUNTU") == "1" or (
            os.environ.get("WSL_DISTRO_NAME") == "Hcm-Replacement-Ubuntu" and args.owner == "hcm-launch")
        installed_roles(pwd.getpwnam(args.owner), args.backend, args.installed_roles)
    elif args.after_wsl_reboot:
        boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
        owner = pwd.getpwnam(args.owner)
        if "wsl2" not in os.uname().release.lower() or owner.pw_name != "hcm-launch" or boot != args.after_wsl_reboot:
            raise RuntimeError("The role fixture is outside the verified rebooted WSL registration.")
        check_removed_desktops(owner, Path(owner.pw_dir) / ".local/share", wsl=True, rebooted=True)
    elif args.after_ubuntu_reboot:
        if "wsl2" in os.uname().release.lower():
            raise RuntimeError("The native Ubuntu reboot fixture cannot run inside WSL.")
        check_removed_desktops(pwd.getpwnam(args.owner), *args.after_ubuntu_reboot, rebooted=True)
    elif args.after_uninstall:
        check_removed_desktops(pwd.getpwnam(args.owner), *args.after_uninstall)
    else:
        if args.wait:
            wait_role(args.owner, args.backend, role="cloud", expect_open=args.desktop)
        print(json.dumps(snapshot(args.owner, args.backend, args.desktop, package_removed=False), sort_keys=True))
