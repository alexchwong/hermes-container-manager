"""Run the verified independent keep-data removal workflow."""
import json
import os
from pathlib import Path
import re
import secrets
import signal
import stat
import subprocess

from hcm import managed_files, managed_service, privilege
from hcm.desktop_client import desktop_removal_target, locked_packages
from hcm.discovery import read_private_record
from hcm.server import sudo_terminal


RUNNER = """
import os
from pathlib import Path
import pwd
import runpy
import sys

bootstrap, tools, state, code, legacy = sys.argv[1:]
owner = os.getuid()

def verify():
    if legacy == "1":
        checks["verify_no_package_guard"](Path(pwd.getpwuid(owner).pw_dir), owner)
    return checks["verified_tree"](Path(tools), owner)

try:
    checks = runpy.run_path(bootstrap)
    verify()
except (OSError, ValueError, TypeError, KeyError):
    print("Use the matching verified HCM release to repair or extract the managed tools. "
          "Run the extracted command through the existing HCM package guard when present.", file=sys.stderr)
    raise SystemExit(1) from None

sys.dont_write_bytecode = True
sys.path.insert(0, tools)
from hcm.privilege import run

raise SystemExit(run(Path(state), code, verify_source=verify))
"""


def confirmed(label, lines):
    if not os.isatty(0) or not os.isatty(1):
        raise ValueError("Run the command from your Ubuntu desktop terminal.")
    print(label)
    for line in lines:
        print(line)
    try:
        approved = input("Continue with this reviewed action? [y/N] ").strip().lower() == "y"
    except (EOFError, KeyboardInterrupt):
        print()
        approved = False
    if not approved:
        print("Cancelled.")
    return approved


def verify_installed_service():
    if managed_service.service_version() != "current":
        raise ValueError("Use the verified managed tools from the matching installed service release.")
    installed = [managed_service.UNIT_PATH, *(managed_service.CODE / "hcm" / (name + ".py")
                                             for name in managed_service.MODULES)]
    for path in installed:
        for parent in (path, *path.parents):
            info = parent.lstat()
            if info.st_uid != 0 or info.st_mode & 0o022 or stat.S_ISLNK(info.st_mode):
                raise ValueError("The installed service ownership could not be proven. Review protected recovery.")


def service_review(state):
    token = managed_files.owner_token(state)
    with managed_files.FileClient(state).request("GET", "/status?store=safe&path=", token) as response:
        if response.status != 200:
            raise managed_files.FileServiceUnavailable()
        result = json.load(response)
    review = result.get("uninstall")
    if (not isinstance(review, dict) or not isinstance(review.get("reference"), str) or
            not re.fullmatch(r"[a-f0-9]{64}", review["reference"]) or
            not isinstance(review.get("running"), list) or
            any(role not in {"local", "cloud"} for role in review["running"])):
        raise ValueError("Protected removal is unavailable. Close holders and review the exact installation again.")
    verify_installed_service()
    return review, result.get("backupStop")


def execute(state, tools, bootstrap, plan, *, legacy_extraction):
    code = privilege.code_for(plan)
    path = state / f"privilege-{code}.json"
    if not os.environ.get("DISPLAY") or ("wsl2" in os.uname().release.lower() and not Path("/mnt/wslg").is_dir()):
        raise ValueError("Restore the graphical Ubuntu display or WSLg and review removal again.")
    terminal = sudo_terminal(fixed=True)

    def waiting(signum, frame):
        # The caller's terminal cannot establish whether a claim has run.
        try:
            os.write(2, b"\nWaiting for xterm. Use xterm to cancel.\n")
        except OSError:
            pass

    privilege.write_record(path, {"status": "pending", "plan": plan}, durable=True)
    previous = signal.signal(signal.SIGINT, waiting)
    try:
        subprocess.run([terminal, "-T", "Hermes Container Manager", "-e", "/usr/bin/python3", "-I", "-c",
                        RUNNER, str(bootstrap), str(tools), str(state), code,
                        "1" if legacy_extraction else "0"], check=False, start_new_session=True)
        result, _ = read_private_record(path, 512 * 1024)
        if result.get("status") == "pending":
            raise ValueError
        return result
    except (KeyboardInterrupt, OSError, ValueError):
        raise ValueError("The result could not be verified. Run the command again to review recovery.") from None
    finally:
        signal.signal(signal.SIGINT, previous)


def remove(state, tools, bootstrap, *, legacy_extraction=False):
    removing = False
    try:
        with locked_packages(state):
            pass
        try:
            reviewed, impact = service_review(state)
        except (FileNotFoundError, managed_files.FileServiceUnavailable):
            reviewed = None
        if reviewed is not None:
            running = reviewed["running"]
            lines = ["Managed work and Library copying will stop.",
                     "Running roles: " + (", ".join(role.title() for role in running) or "none")]
            if running:
                if not isinstance(impact, dict) or not isinstance(impact.get("roles"), list):
                    raise ValueError("Active work could not be verified. Close both roles and run the command again.")
                for row in impact["roles"]:
                    count = row.get("workers")
                    if row.get("running") and (type(count) is not int or count < 0):
                        raise ValueError("Active work could not be verified. Close both roles and run the command again.")
                    if row.get("role") in {"local", "cloud"}:
                        lines.append(f"{row['role'].title()} active Kanban tasks: {count or 0}")
            operation, reference = "remove-managed", reviewed["reference"]
        else:
            if not confirmed("Check protected removal records", ["This review leaves the managed data and software in place."]):
                return 0
            inspect = privilege.managed_plan(state, secrets.token_hex(16), "inspect-recovery")
            result = execute(state, tools, bootstrap, inspect, legacy_extraction=legacy_extraction)
            recovery = result.get("recovery") or {}
            if result["status"] != "verified":
                print(result.get("message", "The protected recovery records could not be verified."))
                return 1
            if recovery.get("state") in {"removed", "legacy-removed"} and recovery.get("mode") == "keep":
                if not desktop_removal_target(state):
                    print("Managed Hermes removal is complete. The retained volumes and backups remain available.")
                    return 0
            if recovery.get("state") not in {"removing", "legacy-removing", "removed", "legacy-removed"} or recovery.get("mode") != "keep":
                raise ValueError("No matching keep-data removal can be resumed. Repair the owning installation before retrying.")
            operation, reference = "resume-removal", recovery.get("reference")
            lines = ["Resume the recorded keep-data removal.", "Managed roles stay closed while cleanup finishes."]
        plan = privilege.managed_plan(state, secrets.token_hex(16), operation, reference, mode="keep")
        lines.extend(["Both Hermes homes, Imports, Library, Safe, assignments, private archives and backups are kept.",
                      "Managed Desktop launch entries are removed. Local approval and dispatch are reset."])
        if not confirmed("Remove Managed Hermes", lines):
            return 0
        if reviewed is not None and service_review(state)[0] != reviewed:
            raise ValueError("The installation or active work changed. Run the command again to review it.")
        removing = True
        result = execute(state, tools, bootstrap, plan, legacy_extraction=legacy_extraction)
        print(result.get("message", "Check the protected removal result before retrying."))
        return 0 if result["status"] == "verified" else 1
    except KeyboardInterrupt:
        if removing:
            print("Run the command again to review recovery.")
            return 1
        print("Cancelled.")
        return 0
    except (OSError, ValueError) as error:
        print(str(error) if isinstance(error, ValueError) else "Check the owning Ubuntu session and the matching release, then retry.")
        return 1
