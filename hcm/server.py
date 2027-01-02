"""Protected workspace operations and Linux command-line diagnostics."""
import argparse
import base64
from contextlib import ExitStack
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import runpy
import secrets
import shutil
import socket
import ssl
import stat
import struct
import subprocess
import sys
import threading
import time
from http.client import HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from hcm import backup_envelope, inventory, versions
from hcm import managed_files, native_input, native_output
from hcm import maintenance, models, services
from hcm.cloud_boundary import NFT
from hcm.discovery import asset, diagnostic_report, discover, operation_match, pending_operations, publication_unconfirmed, read_private_record, verify_idle_operations, windows_status, wsl_hardening
from hcm.privilege import writer_gate, sync_record_directory, COMBINED_BACKUP, DOCKER_REMOVAL_RETIRED, UNATTENDED_TERMINALS, code_for, current_plan, docker_plan, managed_plan, plan_change, prerequisite_plan, read_privilege_review, recovery_details_address, write_record
from hcm.terminal_attention import TerminalAttention
from hcm.workspace import Workspace, private_directory


def purge_install_candidate(evidence):
    present = {"service files", "protected state directory"}
    missing = {"systemd unit", "retention marker", "update marker", "HCM-labeled Docker containers",
               "HCM-labeled Docker volumes", "HCM-labeled Docker networks"}
    return (all(evidence.get(key) == "present" for key in present)
            and all(evidence.get(key) == "missing" for key in missing))
MANAGED_REVIEW_SECONDS = 600


def retention_request(request, job):
    """Project only the last inspected keep operation. The root entry rechecks the reference."""
    if request.get("operation") not in {"resume-removal", "reinstall"} or not job:
        return request
    from hcm.confinement import private_text
    try:
        result = json.loads(private_text(job[1], 512 * 1024))
    except (ValueError, OSError):
        return request
    if not isinstance(result, dict) or result.get("status") != "verified":
        return request
    record = result.get("recovery")
    if not isinstance(record, dict) or record.get("mode") != "keep":
        return request
    operation = {"legacy-removing": "resume-removal", "legacy-removed": "reinstall"}.get(record.get("state"))
    if (operation != request["operation"] or not isinstance(record.get("reference"), str)
            or not re.fullmatch("[0-9a-f]{64}", record["reference"])):
        raise ValueError("Check recovery and review the remaining keep-data action.")
    fields = {"removalMode": "keep"} if operation == "resume-removal" else {"choice": "reuse"}
    bound = {"operation": operation, "reference": record["reference"], **fields}
    if any(key not in bound or value != bound[key] for key, value in request.items()):
        raise ValueError("The retained data review changed. Check recovery again.")
    return bound


def update_recovery_request(request, job):
    if request.get("operation") != "recover-update" or request.get("choice") is None:
        return
    from hcm.confinement import private_text

    try:
        result = json.loads(private_text(job[1], 512 * 1024))
        record = result["recovery"]
        if (result["status"] == "verified" and record["state"] in {"update", "cleanup"}
                and record["reference"] == request.get("reference") and record["updateAction"] == request["choice"]):
            return
    except (OSError, ValueError, TypeError, KeyError):
        pass
    raise ValueError("The update recovery changed. Open Review recovery again.")


def kept_layout(installation, marker):
    """Recognise the empty service directories kept by uninstall, for display only."""
    if marker != {"status": "retained", "mode": "keep"}:
        return False
    if installation != "Incomplete":
        return installation == "Missing"
    from hcm import managed_service, protected_engine
    try:
        managed_service.check_keep_directories(empty=True)
    except (OSError, protected_engine.EngineRefused):
        return False
    return True


def recovery_overview(installation, marker, result):
    """Project the last inspection for display only. A hint alone requests another inspection."""
    review = ("Review required", None, None)
    if not result or result.get("status") != "verified":
        return review if marker is not None else (installation, None, None)
    detail = result.get("detailState")
    # A verified backups-only scan has the same display state as its recovery
    # inspection. Keep the page's reviewed destination stable across the scan.
    scan = result.get("storage")
    if isinstance(scan, dict) and scan.get("detailState") == "backups-only" and installation == "Incomplete":
        return review
    if detail in {"uncertain", "incompatible", "backups-only"}:
        return review
    if detail == "incomplete":
        return ("Incomplete", None, None) if installation == "Incomplete" else review
    record = result.get("recovery", {})
    if not record and detail in {"removed", "legacy-removed"}:
        record = {"state": detail, "mode": result.get("removalMode")}
    status = {"removed": "retained", "legacy-removed": "retained",
              "removing": "removing", "legacy-removing": "removing"}.get(record.get("state"))
    if record.get("clientPending"):
        status = "removing"
    if not status:
        return review if marker is not None else (installation, None, None)
    mode = record.get("mode")
    if (not isinstance(marker, dict) or marker.get("status") != status or marker.get("mode") != mode
            or mode not in (None, "backup", "delete", "keep")):
        return review
    return installation, status, mode if mode in ("backup", "delete") else None


def popup_overview(server):
    """Read the private popup result that supplies display evidence."""
    from hcm.confinement import private_text

    job = server.popup
    if not job:
        return False, None
    process, record = job
    try:
        result = json.loads(private_text(record, 512 * 1024))
        if not isinstance(result, dict) or not isinstance(result.get("recovery", {}), dict):
            return True, None
    except (OSError, ValueError):
        return True, None
    prior = server.retained_backup_overview
    if prior and prior[0] == record and (
            result.get("status") in ("cancelled", "refused")
            or result.get("status") == "pending" and process is not None and process.poll() is None):
        return prior[1]
    return True, result


def lifecycle_command(server, state, code, terminal):
    runner = [sys.executable, "-m", "hcm.privilege", str(state), code]
    if server.desktop_tls is not None:
        private = "WSL2" in server.platform
        directory = server.workspace.home / ".local/state/hcm-package" if private else Path("/var/lib/hcm-package")
        guard = [str(directory / "hcm-package-guard"), *(["--private"] if private else []), "--"]
        entry = ("import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
                 "runpy.run_module('hcm.privilege',run_name='__main__',alter_sys=True)")
        source = str(Path(__file__).resolve().parent.parent)
        runner = [*guard, sys.executable, "-I", "-B", "-c", entry, source, str(state), code]
    return [terminal, "-T", "Hermes Container Manager", "-e", *runner]


def adopt_managed_tools(server, *, repair=False, maintenance=False):
    """Publish before changing owner launch entries. The native backend owns the session lock."""
    from hcm.desktop_client import DesktopBusy, folder_advice, locked_packages, register_managed_entries

    package = Path(__file__).resolve().parent.parent
    entry = package / "packaging/hcm-managed-tools"
    if server.desktop_tls is None:
        return
    if not entry.is_file() or not (package / "managed-tools").is_dir():
        raise ValueError("Repair HCM with the matching verified native package.")
    home, state = server.workspace.home, server.workspace.state
    backend = runpy.run_path(str(entry))
    target = home / ".local/bin/hermes-managed-remove"
    source = package / "packaging/hcm-managed-remove"
    contents = source.read_bytes()

    menu_warning = None

    def activate(tools):
        nonlocal menu_warning
        with backend["directory"](target.parent.parent, os.getuid()) as parent:
            try:
                os.mkdir(target.parent.name, mode=0o755, dir_fd=parent)
            except FileExistsError:
                pass
        with backend["directory"](target.parent, os.getuid()) as directory:
            try:
                descriptor = os.open(target.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o700, dir_fd=directory)
            except FileExistsError:
                with backend["read_member"](target.parent, target.name, os.getuid()) as existing:
                    if existing.read(len(contents) + 1) != contents:
                        raise ValueError("A different command owns ~/.local/bin/hermes-managed-remove. Preserve it and use the verified extracted command.")
            else:
                with os.fdopen(descriptor, "wb") as stream:
                    stream.write(contents)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.fsync(directory)
        menu_warning = register_managed_entries(home, tools)

    pointer = home / ".local/share/hermes-managed-tools/current"
    for name in (".local", ".local/share", ".local/bin"):
        try:
            advice = folder_advice(home / name, "~/" + name)
        except FileNotFoundError:
            continue
        if advice:
            server.tools_status = advice
            raise ToolsFolderError(advice)
    if not maintenance and not repair and os.path.lexists(pointer):
        active = backend["active_tree"](home, os.getuid())
        # Preserve a different, already adopted version until reviewed maintenance.
        if active.name != server.app_version:
            stable = home / ".local/state/hcm-package" if "WSL2" in server.platform else Path("/var/lib/hcm-package")
            runpy.run_path(str(stable / "hcm-managed-tools"))["verified_tree"](active, os.getuid())
            server.tools_status = "ready"
            return
    if repair:
        from hcm.managed_tools_cli import verify_installed_service
        verify_installed_service()
    try:
        backend["publish"](package / "managed-tools", home, os.getuid(), lambda: locked_packages(state), activate,
                           repair=repair)
    except DesktopBusy:
        if repair or maintenance:
            raise
        # An open role uses these files. Intact tools need no publication now,
        # and the next start with both roles closed completes their entries.
        backend["verified_tree"](backend["active_tree"](home, os.getuid()), os.getuid())
    server.tools_status = menu_warning or "ready"


class ToolsFolderError(ValueError):
    """Safe, folder-specific advice already published in System status."""


def sudo_terminal(*, fixed=False):
    terminal = "/usr/bin/xterm" if fixed else shutil.which("xterm")
    if not terminal or (fixed and not os.access(terminal, os.X_OK)):
        raise ValueError("HCM cannot find xterm for the sudo password prompt. "
                         "In an Ubuntu terminal run sudo apt install xterm, then rescan and review the operation again.")
    return terminal


def privileged_terminal(server):
    if server.desktop_tls is None:
        return sudo_terminal()
    if "WSL2" in server.platform and not Path("/mnt/wslg").is_dir():
        raise ValueError("WSLg is required for the administrator terminal. Update WSL, restart Ubuntu and rescan before reviewing this operation again.")
    if not os.environ.get("DISPLAY"):
        raise ValueError("xterm needs a working X display. Open HCM from a graphical desktop or repair WSLg, then rescan and review this operation again.")
    return sudo_terminal(fixed=True)


WINDOWS_POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"


def windows_helper(*, start=False):
    """Describe, or open, HCM's own helper window. No caller supplies a path, option or server."""
    def path(option, value):
        done = subprocess.run(["/usr/bin/wslpath", option, value], capture_output=True, text=True, timeout=5, check=True)
        found = done.stdout.rstrip("\n")
        if not found or not found.isprintable() or '"' in found:
            raise ValueError
        return found

    script = Path(__file__).resolve().parent.parent / "hermes-config-manager-windows.ps1"
    try:
        native = path("-w", str(script))
    except (OSError, ValueError, subprocess.SubprocessError):
        return {"command": None, "opens": False}
    arguments = f'-NoProfile -ExecutionPolicy Bypass -File "{native}" -ManagedModel'
    result = {"command": "powershell " + arguments, "opens": False}
    try:
        interop = Path("/proc/sys/fs/binfmt_misc/WSLInterop").read_text().startswith("enabled")
        program = path("-u", WINDOWS_POWERSHELL)
        result["opens"] = interop and os.access(program, os.X_OK)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    if start:
        if not result["opens"]:
            raise ValueError("Ubuntu cannot start Windows programs here. Copy the shown command into Windows PowerShell instead.")
        quoted = arguments.replace("'", "''")
        # -ExecutionPolicy applies to that one window. No Windows setting changes.
        done = subprocess.run([program, "-NoProfile", "-NonInteractive", "-Command",
                               f"Start-Process -FilePath '{WINDOWS_POWERSHELL}' -ArgumentList '{quoted}' -WorkingDirectory $env:USERPROFILE"],
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        if done.returncode:
            raise ValueError("Windows did not open the helper. A company policy may block scripts. Copy the shown command into Windows PowerShell instead.")
        return {"status": "opened"}
    return result


def operation_error(error):
    from hcm.desktop_client import DesktopBusy

    if isinstance(error, (DesktopBusy, ValueError)):
        return str(error)
    if isinstance(error, PermissionError):
        return "Access denied. Check ownership and permissions with the installation owner, then rescan."
    if isinstance(error, FileNotFoundError):
        return "A required file or program is missing. Rescan the installation and check prerequisites."
    if isinstance(error, (TimeoutError, subprocess.TimeoutExpired)):
        return "The operation timed out. Check service status and Activity before repeating it."
    if getattr(error, "errno", None) == errno.ENOSPC:
        return "Storage is full. Check df -h in Ubuntu, free space and rescan before retrying."
    return "The operation failed. Check Activity and rescan the affected component before repeating any steps."


def workflow_status(server):
    """Both store endpoints must report the same protected boundary."""
    previous = None
    for store in ("library", "safe"):
        with server.file_client.request("GET", f"/status?store={store}&path=", server.token) as response:
            status = json.load(response) if response.status == 200 else {}
        if (not status.get("checkedAt") or not status.get("reference")
                or any(status.get(key) for key in ("incident", "folderIssue", "updateCleanup", "updateVerification"))
                or {row["environment"] for row in status["environments"]} != {"local", "cloud"}
                or previous and previous != (status["reference"], status.get("serviceUpdateReference"))):
            raise ValueError("Review the managed service, file access and pending recovery before proceeding.")
        previous = status["reference"], status.get("serviceUpdateReference")
    return status


def setup_decision(server, installation):
    """Pair public discovery with the latest completed private inspection only."""
    from hcm import managed_service
    from hcm.confinement import private_text

    state = server.workspace.state
    check = {"mode": "check"}
    if any(inventory.setup_marker(state / name) != "missing" for name in ("managed-retained.json", "managed-update.json")):
        return check
    job = server.popup
    if job and job[0] and job[0].poll() is not None:
        try:
            result = json.loads(private_text(job[1], 512 * 1024))
            if result.get("inspection") and result.get("operation") == "inspect-recovery":
                when = result["inspectedAt"]
                deadline = int(when + MANAGED_REVIEW_SECONDS)
                if (result.get("status") != "verified" or result.get("setupTarget") != str(state)
                        or not when <= time.monotonic() < deadline or job is getattr(server, "cancelled_setup", None)):
                    return check
                detail = result.get("detailState")
                proof = {"inspection": result["inspection"], "deadline": deadline}
                if detail == "absent" and installation == "Missing" and result.get("recovery", {}).get("state") == "absent":
                    return dict(proof, mode="fresh")
                if (detail == "incomplete" and installation in ("Incomplete", "Installed")
                        and installation == result.get("footprint")
                        and re.fullmatch("[a-f0-9]{64}", result.get("setupReference") or "")):
                    return dict(proof, mode="resume", reference=result["setupReference"])
                if detail != "installed" or installation != "Installed":
                    return check
                return dict(proof, mode="installed")
            if result.get("detailState") in ("absent", "incomplete") or result.get("operation") == "inspect-recovery":
                return check
        except (AttributeError, KeyError, TypeError, ValueError, OSError):
            return check
    if installation == "Missing" and inventory.setup_marker(managed_service.STATE) == "missing":
        return {"mode": "clean"}
    if installation == "Installed":
        return {"mode": "installed"}
    return check


def setup_plan(server, nonce, decision):
    from hcm import agent_release

    mode = decision["mode"]
    if mode == "check":
        raise ValueError("Check the previous installation before reviewing setup.")
    if mode == "installed" and "inspection" not in decision:
        workflow_status(server)
    if mode == "clean":
        decision = {"mode": "fresh"}
    if decision["mode"] == "fresh":
        decision = {**decision, "agent": agent_release.discover()}
    return managed_plan(server.workspace.state, nonce, setup=decision)


def setup_step(plan):
    return next((step["setup"] for step in plan.get("steps", [plan]) if step.get("setup")), None)


def setup_matches(server, plan):
    proof = setup_step(plan)
    if not proof:
        return True
    decision = setup_decision(server, inventory.managed_installation())
    if decision == {"mode": "clean"}:
        decision = {"mode": "fresh"}
    # Compare local setup evidence here. The executor separately rechecks the release.
    return {key: value for key, value in proof.items() if key != "agent"} == decision


def invalidate_setup(server, plan):
    if setup_step(plan):
        server.cancelled_setup = server.popup


def review_deadline(plan):
    limit = time.monotonic() + MANAGED_REVIEW_SECONDS
    return min(limit, (setup_step(plan) or {}).get("deadline", limit))


def workflow_result(server):
    current = server.workflow
    result = json.loads(current.read_text()) if isinstance(current, Path) else current
    if result.get("status") == "pending" and result.get("current") == "desktop":
        active = getattr(server, "desktop_progress", None)
        if active and active[0] == current:
            try:
                detail = json.loads(active[1].read_text())
            except (OSError, ValueError):
                return result
            if detail.get("status") == "pending":
                result.update({k: detail[k] for k in ("message", "bytesDone", "bytesTotal") if k in detail})
            elif detail.get("status") == "verified":
                result["message"] = "Checking the installed Desktop version…"
    plan = result.get("next") or result
    if plan.get("operation") == "setup" and plan.get("stage") == "review":
        approved = server.plans.get("workflow")
        if (not approved or plan.get("code") != approved[0] or time.monotonic() >= server.managed_deadline
                or not setup_matches(server, plan)):
            return {"status": "interrupted"}
    if server.desktop_tls is not None and result.get("status") == "pending":
        return {**result, "needsOwner": server.native_attention_status()["needsOwner"]}
    return result


def workflow_plan(server, operation, nonce):
    from hcm import agent_release, desktop_client, discovery, managed_service
    home, state = server.workspace.home, server.workspace.state
    setup = operation == "setup"
    installation = inventory.managed_installation()
    desktop = desktop_client.installed_package_evidence(state)
    version = managed_service.service_version() if installation == "Installed" else None
    parts = {"service": {"installed": version, "available": code_for(managed_service.digests(managed_service.payload()))},
             "desktop": {"installed": desktop}, "hcm": {"installed": server.app_version},
             "agent": {"eligible": False, "reason": "Maintenance does not change the installed runtime."}}
    result = {"operation": operation, "nonce": nonce, "installation": installation,
              "components": parts, "steps": [], "stage": "review"}
    steps = result["steps"]

    def pause(reason):
        return {**result, "stage": "inspect", "reason": reason, "steps": []}

    if setup:
        problem = desktop_client.display_problem(desktop_client.display_state(os.environ), "WSL2" in server.platform)
        if problem and not problem.startswith("Install the private X11"):
            return pause(problem)
        docker = discovery.docker_evidence()
        absence = discovery.docker_absence(docker)
        if absence == "absent":
            steps.append({**docker_plan(), "nonce": nonce})
        elif absence != "present" or docker.get("socketState") != "valid":
            return pause("Check Docker installation, access and systemd. Resume after the host is ready.")
        if not os.access(desktop_client.BWRAP, os.X_OK):
            steps.append({**prerequisite_plan("bubblewrap"), "nonce": nonce})
        if problem:
            steps.append({**prerequisite_plan("xephyr"), "nonce": nonce})
        if not os.access(NFT, os.X_OK):
            steps.append({**prerequisite_plan("nftables"), "nonce": nonce})
        if steps:
            return result
        decision = setup_decision(server, installation)
        if decision["mode"] in ("fresh", "resume"):
            steps.append(setup_plan(server, nonce, decision))
            return result
        if decision["mode"] == "check":
            return pause("Check the previous installation before continuing.")
        if decision["mode"] == "clean":
            steps.append(managed_plan(state, nonce, "inspect-recovery"))
            return result
    if installation != "Installed" or version not in {"current", "different"}:
        return pause("Inspect the protected installation and compatible service package.")
    status = workflow_status(server)
    parts["agent"].update(installed=status.get("agentVersion"), image=status.get("image"))
    if not setup:
        try:
            parts["agent"]["available"] = agent_release.discover()["version"]
        except ValueError:
            parts["agent"]["available"] = None
    update_reference = status.get("serviceUpdateReference")
    parts["service"].update(eligible=version == "different" and not setup, reference=update_reference)
    if version == "different":
        if setup:
            return pause("Review the service upgrade before continuing setup.")
        if not isinstance(update_reference, str) or not re.fullmatch(r"[a-f0-9]{64}", update_reference):
            return pause("The current runs could not be verified for an update. Check Managed Hermes and use its matching package.")
        steps.append(managed_plan(state, nonce, "update", update_reference))
    if setup and desktop["status"] in {"unverified", "damaged"}:
        if desktop["status"] == "unverified":
            return pause("Review Desktop receipt recovery in Managed Hermes before continuing setup.")
        return pause("Check the Linux Desktop release and review the available repair or update.")
    if setup and desktop["status"] == "absent":
        release = versions.linux_desktop_release()
        parts["desktop"].update(eligible=True, available=release["version"])
        steps.append({"kind": "desktop", "installedPackage": desktop, "release": release,
                      "packageReuse": desktop_client.desktop_package_expectation(state, release),
                      "effect": "Verify the official Linux Desktop and keep the previous package."})
    if not steps:
        result["stage"] = "complete"
    return result


def review_workflow(server, operation):
    server.plans.clear()
    plan = workflow_plan(server, operation, secrets.token_hex(16))
    if plan["steps"]:
        server.managed_deadline = review_deadline(plan)
        code = code_for(plan)
        server.plans["workflow"] = (code, plan)
        return {**plan, "code": code}
    return plan


class NativeTerminalJob:
    def __init__(self):
        self.process = None
        self.finished = False

    def poll(self):
        if self.process is not None:
            return self.process.poll()
        return 1 if self.finished else None


def reserve_native_terminal(server, plan, record, family, step, deadline):
    identity, saved = read_privilege_review(record)
    if saved != {"status": "pending", "plan": plan}:
        raise ValueError("The terminal review changed. Rescan and review the operation again.")
    operation = plan.get("operation") or plan["kind"]
    request = server.terminal_attention.reserve(family, operation, step, deadline)
    job = NativeTerminalJob()
    if operation in {COMBINED_BACKUP, "portable-create"} and plan.get("retained"):
        server.retained_backup_overview = (record, popup_overview(server))
    else:
        server.retained_backup_overview = None
    server.popup = (job, record)
    server.popup_display = (record, {"terminal": "window", "family": family, "operation": operation})
    return request, job, identity, saved


def dispatch_native_terminal(server, reservation, record, plan, terminal, recheck, selected=None, selected_key=None,
                             exported=None):
    request, job, identity, saved = reservation
    try:
        if not server.terminal_attention.wait(request):
            raise ValueError("HCM could not confirm attention for the administrator terminal. Bring HCM to the foreground and review the operation again.")
        with ExitStack() as transfer:
            with server.lock:
                current = recheck()
                if current != plan:
                    raise ValueError(plan_change(plan, current))
                if privileged_terminal(server) != terminal:
                    raise ValueError("The administrator terminal changed. Rescan and review the operation again.")
                code = code_for(plan)
                current_identity, current_record = read_privilege_review(record)
                if not os.path.samestat(identity, current_identity) or saved != current_record:
                    raise ValueError("The terminal review changed. Rescan and review the operation again.")
                if plan.get("nativeBackup") or selected or exported:
                    listener = transfer.enter_context(native_input.transfer_listener(code))
                source = transfer.enter_context(selected.open()) if selected else None
                key_stream = transfer.enter_context(selected_key.open()) if selected_key else None
                with server.native_admission:
                    if server.native_stopping or not server.terminal_attention.begin(request):
                        raise ValueError("The terminal reservation ended. Review the operation again.")
                    inspect = plan.get("operation") == "inspect-recovery"
                    server.open_recovery_details(record, code if inspect else None)
                    job.process = subprocess.Popen(lifecycle_command(server, server.workspace.state, code, terminal))
            try:
                if plan.get("nativeBackup") or selected:
                    native_input.send_input(listener, source, key_stream, selected_key.proof if selected_key else None)
                if exported:
                    native_input.send_output(listener, exported.file)
            finally:
                job.process.wait()
            if plan.get("operation") in {"install", "update", "reinstall", "repair-service", "recover-update"}:
                result, _ = read_private_record(record, 512 * 1024)
                if result.get("status") == "verified":
                    adopt_managed_tools(server, maintenance=True)
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        if job.process is None:
            server.open_recovery_details(None)
            try:
                current_identity, current_record = read_privilege_review(record)
                if os.path.samestat(identity, current_identity) and saved == current_record:
                    cancelled = server.terminal_attention.was_cancelled(request)
                    message = "Administrator approval was cancelled before opening xterm." if cancelled else operation_error(error)
                    write_record(record, {**saved, "status": "cancelled" if cancelled else "refused",
                                          "completed": [], "message": message}, durable=True)
            except (OSError, ValueError):
                pass  # The original evidence still requires review.
    finally:
        if selected:
            selected.close()
        if selected_key:
            selected_key.close()
        job.finished = True
        if exported:
            exported.ready.set()
            with server.lock:
                if exported.abandoned and server.native_export is exported:
                    server.record_native_export(exported, "uncertain")
        server.terminal_attention.finish(request)


def execute_workflow(server, plan, record):
    from hcm import desktop_client, managed_service
    state = server.workspace.state
    done = []
    name = None
    try:
        if workflow_plan(server, plan["operation"], plan["nonce"]) != plan:
            raise ValueError("The reviewed installation or release changed. Rescan and review again.")
        for step_number, step in enumerate(plan["steps"], start=1):
            kind = step["kind"]
            name = step.get("operation", kind)
            pending = {"status": "pending", "operation": plan["operation"], "completed": done, "current": name}
            write_record(record, {**pending, "message": "Checking installation requirements…"})
            target = state / ("workflow-step-" + secrets.token_hex(16) + ".json")
            if kind == "desktop":
                workflow_status(server)
                if managed_service.service_version() != "current":
                    raise ValueError("Verify the service update before installing Desktop.")
                desktop_client.check_install_receipt(state, step)
                server.desktop_progress = (record, target)
                try:
                    desktop_client.install_package(state, step, target)
                finally:
                    server.desktop_progress = None
            else:
                if current_plan(state, step) != step:
                    raise ValueError("The protected review changed. Rescan before continuing.")
                terminal = privileged_terminal(server)
                code = code_for(step)
                target = state / f"privilege-{code}.json"
                write_record(target, {"status": "pending", "plan": step})
                write_record(record, {**pending, "message": "Waiting for administrator approval…",
                                      "terminal": "window"})
                if server.desktop_tls is not None:
                    with server.lock:
                        deadline = min(server.managed_deadline, review_deadline(step))
                        reserved = reserve_native_terminal(server, step, target, "workflow", step_number, deadline)
                    dispatch_native_terminal(server, reserved, target, step, terminal, lambda: current_plan(state, step))
                else:
                    process = subprocess.Popen(lifecycle_command(server, state, code, terminal))
                    server.popup = (process, target)
                    process.wait()
            result = json.loads(target.read_text())
            if result["status"] != "verified":
                raise ValueError(result.get("message", "The operation was interrupted. Inspect recovery before retrying."))
            if kind == "desktop":
                write_record(record, {**pending, "message": "Checking the installed Desktop version…"})
                if desktop_client.installed_version(state) != step["release"]["version"]:
                    raise ValueError("Desktop verification failed. Inspect its receipt and previous package.")
            done.append(name)
            message = ("Managed Hermes installed. Checking Hermes Desktop…" if name in ("managed", "install") else
                       "Desktop installed. Verifying setup…" if kind == "desktop" else "Checking the next step…")
            write_record(record, {**pending, "current": "checking", "message": message})
        next_plan = review_workflow(server, plan["operation"])
        write_record(record, {"status": "verified" if next_plan["stage"] == "complete" else "paused",
                              "completed": done, "next": next_plan})
    except (ValueError, RuntimeError, OSError, HTTPException, KeyError, TypeError, subprocess.SubprocessError) as error:
        write_record(record, {"status": "interrupted", "operation": plan["operation"],
                              "current": name, "completed": done, "message": operation_error(error)}, durable=True)


def public_providers(rows):
    providers = ("absent", "openrouter", "openai-codex", "ollama", "custom", "unknown")
    states = ("absent", "blocked", "invalid", "unknown", "saved", "configured", "sign-in-required")
    if not isinstance(rows, list) or any(
            not isinstance(row, dict) or set(row) != {"profile", "raw", "selected", "state"}
            or not isinstance(row["profile"], str) or not re.fullmatch("[a-z][a-z0-9-]{0,63}", row["profile"])
            or row["raw"] not in providers or row["selected"] not in providers or row["state"] not in states
            for row in rows):
        return []
    return rows


REFRESH_DRAIN_SECONDS = 5
FOCUS_READS = frozenset({
    "/api/overview", "/api/inventory", "/api/models/rescan",
    "/api/managed/desktop/local", "/api/managed/desktop/cloud",
    "/api/files/status?store=library&path=",
})


class LocalServer(ThreadingHTTPServer):
    def __init__(self, home, state, platform, desktop=None, *, desktop_tls=None, request_handler=None):
        self.token = secrets.token_urlsafe(32)
        self.workspace = Workspace(home, state)
        self.platform = platform
        self.lock = threading.Lock()
        self.plans = {}
        self.tools_status = None
        self.adoption_pending = False
        self.adoption_thread = None
        self.managed_deadline = 0
        self.popup = None
        self.recovery_details = None
        self.recovery_names = None
        self.popup_display = None
        self.retained_backup_overview = None
        self.vendor_job = None
        self.desktop = desktop
        self.desktop_tls = desktop_tls
        self.native_admission = threading.Condition()
        self.native_pending = {}
        self.native_refreshes = set()
        self.native_connections = 0
        self.native_stopping = False
        self.native_exit_locks = ExitStack()
        self.native_inputs = {}
        self.native_input_references = set()
        self.native_input_timers = {}
        self.native_export = None
        self.terminal_attention = TerminalAttention()
        self.desktop_processes = {}
        self.file_client = managed_files.FileClient(state)
        self.workflow = {"status": "idle"}
        source = Path(__file__).resolve().parent
        try:
            self.app_version = (source.parent / "VERSION").read_text().strip()
        except OSError:
            self.app_version = "Unknown"
        self.windows_helper = None
        if "WSL2" in platform:
            try:
                self.windows_helper = (source.parent / "hermes-config-manager-windows.ps1").read_bytes()
            except FileNotFoundError:
                pass
        super().__init__(("127.0.0.1", 0), request_handler or Handler)
        self.authority = f"127.0.0.1:{self.server_port}"

    def service_actions(self):
        if self.adoption_pending:
            self.adoption_pending = False
            self.adoption_thread = threading.Thread(target=self.initial_adoption)
            self.adoption_thread.start()

    def initial_adoption(self):
        with self.lock:
            if self.native_stopping or self.vendor_job or self.popup:
                return
            try:
                if inventory.managed_installation() == "Installed":
                    self.tools_status = "checking"
                    adopt_managed_tools(self)
            except ToolsFolderError:
                pass
            except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
                self.tools_status = "unavailable"

    def native_attention_status(self):
        attention = self.terminal_attention.status()
        worker = self.vendor_job
        busy = bool(worker and worker[0].is_alive())
        needs_owner = attention["needsOwner"] or busy
        popup = self.popup
        if attention["status"] == "running" and attention["operation"] in UNATTENDED_TERMINALS and popup:
            try:
                result, _ = read_private_record(popup[1], 512 * 1024)
                if result.get("operation") == attention["operation"] and result.get("needsOwner") is False:
                    needs_owner = False
            except (OSError, ValueError):
                pass
        return {**attention, "busy": busy, "needsOwner": needs_owner}

    def discard_native_input(self, reference):
        entry = self.native_inputs.pop(reference, None)
        if entry:
            entry[1].close()
            self.native_input_timers.pop(reference).cancel()
        for family in ("desktop", "managed"):
            saved = self.plans.get(family)
            if saved and reference in (saved[1].get("source"), saved[1].get("outputReference"), saved[0]):
                del self.plans[family]
                for identifier, (_, item) in list(self.native_inputs.items()):
                    if item.consumer == "backup-key" and item.review == saved[0]:
                        self.discard_native_input(identifier)

    def reviewed_native_input(self, reference, operation, consumer="appimage"):
        entry = self.native_inputs.get(reference) if isinstance(reference, str) else None
        if not entry or entry[0] != operation or entry[1].consumer != consumer or entry[1].expires <= time.monotonic():
            raise ValueError("The file selection expired or changed. Choose it again.")
        return entry[1]

    def consume_native_input(self, reference):
        _, entry = self.native_inputs.pop(reference)
        self.native_input_timers.pop(reference).cancel()
        return entry

    def has_default_backup_key(self, plan):
        key_id = plan["backupReview"]["summary"]["keyId"]
        try:
            return backup_envelope.read_key(backup_envelope.key_path(self.workspace.home), os.getuid())["id"] == key_id
        except (OSError, backup_envelope.BackupKeyError):
            return False

    def record_native_export(self, transfer, status):
        try:
            result, _ = read_private_record(transfer.record, 512 * 1024)
            if result.get("status") == "verified" and result.get("nativeExport") == transfer.reference:
                saved = status == "saved" and transfer.delivered
                result["portable"]["exported"] = saved
                result.update(status="verified" if saved else "uncertain" if status != "refused" else "failed",
                              message=("The private ZIP copy was verified. The managed original remains available." if saved else
                                       "Inspect the selected destination before retrying. The managed backup remains available."
                                       if status != "refused" else
                                       "The copy was refused. The managed backup remains available. Choose a new destination."))
                write_record(transfer.record, result, durable=True)
        finally:
            self.native_export = None
            transfer.close()

    def process_request_thread(self, request, address):
        if self.desktop_tls is None:
            super().process_request_thread(request, address)
            return
        with self.native_admission:
            if self.native_stopping:
                request.close()
                return
            self.native_connections += 1
            worker = threading.current_thread()
            self.native_pending[worker] = time.monotonic() + .2
            self.native_admission.notify_all()
        try:
            # A peer that never completes TLS must not block the accept loop.
            request.settimeout(10)
            try:
                request = self.desktop_tls.wrap_socket(request, server_side=True)
            except OSError:
                request.close()
                return
            super().process_request_thread(request, address)
        finally:
            with self.native_admission:
                self.native_connections -= 1
                self.native_pending.pop(worker, None)
                self.native_refreshes.discard(worker)
                self.native_admission.notify_all()

    def classify_native_request(self, refresh=False):
        worker = threading.current_thread()
        with self.native_admission:
            self.native_pending.pop(worker, None)
            if refresh:
                self.native_refreshes.add(worker)
            self.native_admission.notify_all()

    def drain_focus_reads(self):
        # Caller holds admission and the mutation lock. The six focus reads
        # finish without the mutation lock. Never wait for a transfer.
        deadline = time.monotonic() + REFRESH_DRAIN_SECONDS
        while self.native_connections > 1 and not self.native_stopping:
            if self.native_connections != 1 + len(self.native_refreshes) + len(self.native_pending):
                return
            # Connections still in TLS/header parsing get only a short grace.
            remaining = min([deadline, *self.native_pending.values()]) - time.monotonic()
            if remaining <= 0:
                return
            self.native_admission.wait(remaining)

    def reconcile_interruptions(self):
        """Only an explicit rescan may settle a stranded private record."""
        state = self.workspace.state
        from hcm.desktop_client import locked_packages

        def stranded():
            for path in sorted(state.iterdir()):
                if match := operation_match(path.name):
                    entry, _ = read_private_record(path, 131072)
                    if entry.get("status") in ("pending", "uncertain") or publication_unconfirmed(entry):
                        yield path, match, entry

        # An open Desktop holds its role lock in normal use.
        if next(stranded(), None) is None:
            return
        with self.native_admission, locked_packages(state), writer_gate(state, reconcile=True):
            if self.native_export or self.native_stopping:
                raise ValueError("Inspect the export destination and wait for active work before rescanning.")
            boot = Path("/proc/sys/kernel/random/boot_id").read_text().strip()
            if not re.fullmatch(r"[a-f0-9-]{36}", boot):
                raise ValueError("Cannot verify system startup. Check Ubuntu and rescan.")
            waiting = []
            for path, match, entry in stranded():
                code = match[2]
                plan = entry.get("plan")
                if plan is not None and (not isinstance(plan, dict) or match[1] == "privilege" and code_for(plan) != code):
                    raise ValueError("Operation evidence changed. Review the installation and recovery records.")
                # A permanent claim alone says nothing about descendants. Only
                # a never-started review or a verified boot boundary suffices.
                safe = unstarted = False
                if match[1] == "privilege":
                    claim = state / ("claim-" + code)
                    try:
                        fd = os.open(claim, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                    except FileNotFoundError:
                        if plan and entry == {"status": "pending", "plan": plan}:
                            safe = unstarted = True
                    else:
                        with os.fdopen(fd, "rb") as stream:
                            info = os.fstat(fd)
                            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                                    or info.st_nlink != 1 or info.st_mode & 0o077):
                                raise ValueError("Inspect the private administrator claim before retrying.")
                            started = stream.read(64).decode("ascii").strip()
                            safe = bool(re.fullmatch(r"[a-f0-9-]{36}", started) and started != boot)
                if not safe and match[1] == "privilege":
                    if not os.path.lexists(claim) or (not plan and not isinstance(entry.get("completed"), list)):
                        raise ValueError("Inspect administrator operation " + code[:12] +
                                         " and its claim in Activity before continuing.")
                if not safe:
                    # Legacy claims lack a boot identity. Anchor this exact
                    # observation without ever editing the pending operation.
                    witness = state / ("rescan-" + path.name)
                    observed = code_for(entry)
                    try:
                        previous, _ = read_private_record(witness, 1024)
                    except FileNotFoundError:
                        previous = {}
                    if (previous.get("digest") != observed or previous.get("boot") == boot
                            or not re.fullmatch(r"[a-f0-9-]{36}", str(previous.get("boot", "")))):
                        write_record(witness, {"digest": observed, "boot": boot}, durable=True)
                        waiting.append(path.stem[:24])
                        continue
                protected = not plan or plan.get("kind") == "managed"
                installation = inventory.managed_installation() if protected else None
                if "nativeExport" in entry:
                    portable = entry.get("portable")
                    guidance = "Inspect the original managed backup and ZIP destination before continuing."
                    if (installation != "Installed" or not isinstance(entry["nativeExport"], str)
                            or not re.fullmatch("[0-9a-f]{64}", entry["nativeExport"])
                            or not isinstance(portable, dict) or portable.get("exported") is not False
                            or type(portable.get("size")) is not int or not 0 < portable["size"] < 2**63):
                        raise ValueError(guidance)
                    receipt = backup_envelope.summary_record(state, portable.get("id"))
                    if (type(receipt.get("size")) is not int or receipt["size"] != portable["size"]
                            or receipt["digest"] != portable.get("digest")
                            or "summary" in portable and portable["summary"] != receipt["summary"]):
                        raise ValueError(guidance)
                if installation == "Incomplete":
                    raise ValueError("Inspect incomplete Managed Hermes installation and Recovery before continuing.")
                if installation == "Installed":
                    # Check health only. The operation may have changed its own
                    # reviewed reference before it was interrupted.
                    workflow_status(self)
                if read_private_record(path, 131072)[0] != entry:
                    raise ValueError("Operation evidence changed. Check Activity and rescan.")
                interrupted = {**entry, "status": "interrupted", "previousStatus": entry["status"],
                               "message": "Outcome unknown. Inspect affected files and review recovery before retrying."}
                if unstarted:
                    # Claim last. A refusal above must leave the review unclaimed,
                    # or the next rescan would take it for a started one.
                    os.close(os.open(claim, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
                    sync_record_directory(state)
                try:
                    write_record(path, interrupted, durable=True)
                except OSError:
                    if read_private_record(path, 131072)[0] == interrupted:
                        write_record(path, entry, durable=True)
                    raise
            if waiting:
                raise ValueError("Cannot prove all writers stopped for " + waiting[0] +
                                 ". Inspect Activity and recovery, then use Check again after a safe Ubuntu reboot.")

    def cancel_plan(self, family, code):
        saved = self.plans.get(family)
        if not saved or saved[0] != code:
            return False
        del self.plans[family]
        if family == "workflow":
            invalidate_setup(self, saved[1])
            self.workflow = {"status": "cancelled"}
        for reference, (_, item) in list(self.native_inputs.items()):
            if item.review == code or reference == saved[1].get("source"):
                self.discard_native_input(reference)
        return True

    def expire_plans(self):
        now = time.monotonic()
        for family, saved in list(self.plans.items()):
            if family in {"managed", "docker", "prerequisite", "workflow"}:
                deadline = self.managed_deadline
            elif family == "maintenance":
                deadline = self.startup_deadline
            elif family in {"desktop", "service", "desktop-cleanup"}:
                deadline = saved[2]
            else:
                continue
            if now >= deadline:
                self.cancel_plan(family, saved[0])

    def prepare_native_quit(self, *, commit=True):
        """Called by the authenticated host while holding the mutation lock."""
        from hcm.desktop_client import locked_packages
        state = self.workspace.state
        with self.native_admission:
            for role, process in self.desktop_processes.items():
                if process.poll() is None:
                    raise ValueError(f"Close {role.title()} Hermes Desktop before quitting HCM.")
            current = self.workflow
            if isinstance(current, Path):
                try:
                    current = json.loads(current.read_text())
                except (OSError, ValueError):
                    current = None
            self.expire_plans()
            if (self.plans or self.native_export or any(item.expires > time.monotonic() for _, item in self.native_inputs.values()) or
                    not isinstance(current, dict) or current.get("status") in {"pending", "uncertain"}):
                raise ValueError("A review or unverified operation is still open. Check Activity and resolve it before quitting.")
            self.drain_focus_reads()
            if self.native_connections != 1 or self.native_stopping:
                raise ValueError("Another HCM request is active. Wait for it to finish before quitting.")
            with ExitStack() as held:
                held.enter_context(locked_packages(state))
                if not verify_idle_operations(state):
                    raise ValueError("Saved operations are unverified. Inspect Activity and use Check again in System status before quitting.")
                if commit:
                    self.native_exit_locks.enter_context(held.pop_all())
                    self.native_stopping = True

    def open_recovery_details(self, record, code=None):
        if self.recovery_details:
            self.recovery_details[1].close()
        self.recovery_details = self.recovery_names = None
        if code is None:
            return
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        try:
            listener.bind(recovery_details_address(code))
            listener.listen(4)
            listener.setblocking(False)
            self.recovery_details = (record, listener)
        except OSError:
            listener.close()
            raise

    def recovery_for_page(self, record, recovery):
        issues = recovery.get("restoreIssues", [])
        if not issues:
            return recovery
        with self.lock:
            if self.recovery_details and self.recovery_details[0] == record:
                listener = self.recovery_details[1]
                try:
                    connection, _ = listener.accept()
                    with connection:
                        _, owner, _ = struct.unpack("3i", connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                        if owner == os.getuid():
                            connection.settimeout(0.2)
                            names = json.loads(connection.recv(128 * 1024))
                            if isinstance(names, list) and len(names) == len(issues) and all(
                                    name is None or isinstance(name, str) for name in names):
                                self.recovery_names = (record, names)
                except (OSError, ValueError):
                    pass
            if self.recovery_names and self.recovery_names[0] == record:
                names = self.recovery_names[1]
                return {**recovery, "restoreIssues": [{**issue, "file": name} for issue, name in zip(issues, names)]}
        return recovery

    def server_close(self):
        if self.adoption_thread:
            self.adoption_thread.join()
        try:
            self.open_recovery_details(None)
            super().server_close()
        finally:
            if self.native_export:
                self.native_export.close()
                self.native_export = None
            for timer in self.native_input_timers.values():
                timer.cancel()
            self.native_input_timers.clear()
            for _, item in self.native_inputs.values():
                item.close()
            self.native_inputs.clear()
            self.native_exit_locks.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        # Request paths and headers can contain private values.
        pass

    def reply(self, status, value, mime="application/json"):
        data = json.dumps(value).encode() if mime == "application/json" else value
        self.reply_headers(status, len(data), mime)
        self.end_headers()
        self.wfile.write(data)

    def reply_headers(self, status, length, mime):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(length))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'none'; script-src 'self'; style-src 'self'; "
                         "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")

    def file_browser(self):
        target = self.path.removeprefix("/api/files")
        try:
            operation, _, _ = managed_files.file_request(self.command, target)
            limit = managed_files.BODY_LIMITS.get(operation, 0)
            length = managed_files.body_size(self.headers, limit) if self.command == "POST" else None
        except ValueError as error:
            self.reply(400, {"error": str(error)})
            return
        approval = managed_files.secret_header(self.headers, "X-HCM-Upload-Approval")
        if operation == "/upload" and not approval:
            self.reply(403, {"error": "Review this upload before applying it."})
            return
        options = {}
        if self.server.desktop_tls is not None and operation == "/upload":
            digests = self.headers.get_all("X-HCM-Source-SHA256", [])
            if len(digests) != 1 or not re.fullmatch(r"[a-f0-9]{64}", digests[0]):
                self.reply(403, {"error": "Review a native file selection before uploading.", "outcome": "refused"})
                return
            options["expected_digest"] = digests[0]
        try:
            content = self.rfile if operation in managed_files.BODY_LIMITS else None
            with self.server.file_client.request(self.command, target, self.server.token,
                                                 approval, content, length, **options) as response:
                headers = response.headers
                zipped = operation in ("/archive", "/folder-zip")
                size = managed_files.body_size(headers, managed_files.MAX_ARCHIVE if zipped else managed_files.MAX_UPLOAD)
                transfer = response.status == 200 and (operation == "/download" or zipped)
                mime = "application/octet-stream" if transfer else "application/json"
                if transfer and zipped:
                    mime = "application/zip"
                self.reply_headers(response.status, size, mime)
                if transfer:
                    if headers.get("X-HCM-Source"):
                        self.send_header("X-HCM-Source", headers["X-HCM-Source"])
                    self.send_header("Content-Disposition", headers.get("Content-Disposition", "attachment"))
                self.end_headers()
                try:
                    managed_files.stream(response, self.wfile, size)
                except (OSError, HTTPException):
                    self.close_connection = True
        except managed_files.OlderFileService:
            self.reply(200 if operation == "/status" else 409,
                       {"error": managed_files.OLDER_INSTALLATION, "outcome": "refused", "installationFormat": "older"})
        except managed_files.FileServiceUnavailable:
            self.reply(503, {"error": "The protected file service is unavailable. Check service setup in Managed Hermes, then reopen the store."})
        except (OSError, ValueError, HTTPException):
            if operation == "/delete":
                self.reply(504, {"uncertain": True, "error": "Deletion could not be verified. Refresh and check the selected paths before trying again."})
            elif operation in ("/upload", "/move"):
                self.reply(504, {"uncertain": True, "error": "The write result could not be verified. Refresh the destination and check the original location before trying again."})
            else:
                self.reply(503, {"error": "The file service did not respond. Refresh the store or review its status in Managed Hermes."})

    def allowed(self, api=False):
        if self.headers.get_all("Host") != [self.server.authority]:
            return False
        origins = self.headers.get_all("Origin", [])
        if self.server.desktop_tls is not None:
            if origins != ["hcm://desktop"] or not (api or self.path == "/hermes-config-manager-windows.ps1"):
                return False
            if self.request_version != "HTTP/1.0" or "Transfer-Encoding" in self.headers or "Expect" in self.headers:
                return False
            lengths = self.headers.get_all("Content-Length", [])
            if self.command == "GET" and lengths not in ([], ["0"]):
                return False
            if self.command == "POST":
                route = self.path.partition("?")[0]
                allow_empty = route in ("/api/files/review", "/api/files/upload")
                pattern = r"[1-9][0-9]{0,18}" if route == "/api/transfers/import" else r"[1-9][0-9]{0,11}"
                if len(lengths) != 1 or not (re.fullmatch(pattern, lengths[0]) or allow_empty and lengths == ["0"]):
                    return False
            api = True
        elif origins and origins != [f"http://{self.server.authority}"]:
            return False
        if api:
            tokens = self.headers.get_all("X-HCM-Token", [])
            return (len(tokens) == 1 and tokens[0].isascii()
                    and hmac.compare_digest(tokens[0], self.server.token))
        return True

    def do_GET(self):
        if not self.allowed(self.path.startswith("/api/")):
            self.reply(403, {"error": "Request refused. Reopen HCM from its installed desktop entry."})
            return
        if self.server.desktop_tls is not None:
            self.server.classify_native_request(self.path in FOCUS_READS)
        if self.path == "/api/native/attention" and self.server.desktop_tls is not None:
            self.reply(200, self.server.native_attention_status())
            return
        if self.path == "/api/transfers/export" and self.server.desktop_tls is not None:
            self.export_native_file()
            return
        if self.path.startswith("/api/files/"):
            self.file_browser()
            return
        if self.path == "/hermes-config-manager-windows.ps1" and self.server.windows_helper is not None:
            self.reply(200, self.server.windows_helper, "application/octet-stream")
        elif self.path in ("/api/managed/result", "/api/docker/result", "/api/prerequisite/result"):
            job = self.server.popup
            if job is None:
                self.reply(404, {"error": "No installation started in this session. Rescan the affected components before repeating the operation."})
                return
            process, record = job
            closed = process.poll() is not None
            result = json.loads(record.read_text())
            transfer = self.server.native_export
            if transfer and transfer.record == record and result.get("nativeExport") == transfer.reference:
                self.reply(200, {"status": "pending", "needsOwner": False,
                                 "message": "Saving the protected ZIP to the selected destination."})
                return
            attention = self.server.native_attention_status() if self.server.desktop_tls is not None else None
            if attention and attention["status"] in ("pending", "acknowledged"):
                self.reply(200, {"status": "pending", "message": "Bring HCM to the foreground to open the administrator terminal.",
                                 "needsOwner": True})
                return
            if not closed and result.get("providerFinished"):
                self.reply(200, {"status": "pending", "message": "Finishing the private terminal.",
                                 **({"needsOwner": True} if attention is not None else {})})
                return
            if closed and result["status"] == "pending":
                result.update(status="interrupted", message="Terminal closed before the result was verified. Some steps may have finished. Rescan and check Activity before retrying.")
                if result.get("plan", {}).get("operation") == COMBINED_BACKUP:
                    result["message"] = ("The backup or export may have finished. Review recovery and check storage, "
                                         "and inspect the selected destination privately before exporting again.")
            initial_steps = result.get("plan", {}).get("actions", [])
            portable = result.get("portable")
            if (not isinstance(portable, dict) or not isinstance(portable.get("id"), str)
                    or not re.fullmatch(r"[a-f0-9]{32}", portable["id"]) or type(portable.get("exported")) is not bool):
                portable = None
            elif result["status"] == "verified":
                if (type(portable.get("size")) is not int or not 0 < portable["size"] < 2**63
                        or not isinstance(portable.get("digest"), str) or not re.fullmatch(r"[a-f0-9]{64}", portable["digest"])):
                    portable = None
                else:
                    portable = {key: portable[key] for key in ("id", "exported", "size", "digest")}
            else:
                portable = {key: portable[key] for key in ("id", "exported")}
            self.reply(200, {"status": result["status"], "message": result.get("message", "Terminal is running."),
                             **({"needsOwner": attention["needsOwner"]} if attention is not None else {}),
                             "completedCount": len(result.get("completed", [])),
                             "remainingCount": len(result.get("remaining", initial_steps)),
                             **({"detailState": result["detailState"]} if result["status"] == "verified" and "detailState" in result else {}),
                             **({"removalMode": "keep"} if result.get("status") == "verified"
                                and result.get("removalMode") == "keep" and result.get("detailState") == "removed" else {}),
                             **({"portable": portable} if portable else {}),
                             **({"backupSetup": result["backupSetup"]} if result["status"] == "verified" and "backupSetup" in result else {}),
                             **({"providers": public_providers(result["providers"])}
                                if self.path == "/api/managed/result" and result["status"] == "verified"
                                and "providers" in result else {}),
                             **({"storage": result["storage"]} if result["status"] == "verified" and "storage" in result else {}),
                             **({"recovery": self.server.recovery_for_page(record, result["recovery"])}
                                if result["status"] == "verified" and "recovery" in result else {}),
                             **({"failure": result["failure"]} if result["status"] == "failed" and
                                result.get("failure") in ("backup-rejected", "backup-missing", "backup-changed") else {})})
        elif self.path in ("/api/service/result", "/api/models/result", "/api/maintenance/result",
                           "/api/desktop/result"):
            job = self.server.vendor_job
            if job is None:
                self.reply(404, {"error": "No user operation started in this session. Rescan the affected components before repeating the operation."})
                return
            worker, record = job
            finished = not worker.is_alive()
            result = json.loads(record.read_text())
            if finished and result["status"] == "pending":
                result = {"status": "interrupted", "message": "Operation ended without verification. Rescan before trying again."}
            self.reply(200, {"status": result["status"], "message": result.get("message", "The operation is running."),
                             **{key: result[key] for key in ("bytesDone", "bytesTotal", "instanceHash") if key in result}})
        elif self.path == "/api/report":
            try:
                with self.server.file_client.request("GET", "/status?store=library&path=", self.server.token) as response:
                    evidence = json.loads(response.read(1048577)) if response.status == 200 else {}
                report = diagnostic_report(self.server.workspace.state, self.server.platform, evidence)
            except (OSError, ValueError, HTTPException, TypeError, AttributeError):
                report = diagnostic_report(self.server.workspace.state, self.server.platform)
            self.reply(200, report)
        elif self.path == "/api/discovery":
            entries = discover(self.server.workspace.home, self.server.platform, self.server.workspace.state)
            if "WSL2" in self.server.platform:
                entries.append(asset("Windows helper", "WSL status", windows_status(self.server.workspace.state)))
                entries.extend(wsl_hardening())
            self.reply(200, {"assets": entries})
        elif self.path == "/api/agents/confinement":
            try:
                with self.server.file_client.request("GET", "/status?store=library&path=", self.server.token) as response:
                    payload = json.loads(response.read(262145)) if response.status == 200 else {}
            except (OSError, ValueError, HTTPException):
                payload = {}
            observed = {row["environment"]: row for row in payload.get("environments", [])}
            verified = bool(payload.get("checkedAt") and not payload.get("incident"))
            findings = []
            for role, name in (("cloud", "Cloud Hermes"), ("local", "Local Hermes")):
                row = observed.get(role, {})
                gateway = "Verified" if row.get("gatewayReady") else "Waiting for verification" if row.get("running") else "Stopped"
                findings.append({"name": name, "result": "PASS" if verified and row else "FAIL" if payload.get("incident") else "NOT RUN",
                                 "detail": f"Container identity, network and mounts verified. Gateway {gateway.lower()}." if verified and row
                                 else row.get("reason", "The protected runtime service is unavailable.")})
            if verified:
                publication = payload.get("publication", {}).get("status")
                findings.extend([
                    {"name": "Local Safe", "result": "PASS", "detail": "The verified Cloud container has no Safe mount."},
                    {"name": "Library publication", "result": "PASS" if publication == "fresh" else "WARN",
                     "detail": "The read-only Library copy is current." if publication == "fresh" else "Refresh publication status and review the Library copy in Managed Hermes."},
                ])
            self.reply(200, {"profiles": findings})
        elif self.path == "/api/inventory":
            try:
                self.reply(200, inventory.scan(self.server.workspace.home, self.server.workspace.state,
                                               self.server.platform))
            except (OSError, ValueError, RuntimeError):
                self.reply(409, {"error": "The installation inventory could not be read. Check directory permissions. Check that your account can read the installation and HCM settings directories, then rescan."})
        elif self.path == "/api/workflow/result":
            self.reply(200, workflow_result(self.server))
        elif re.fullmatch(r"/api/models/windows-startup/hcm-[a-f0-9]{16}", self.path):
            from hcm.privilege import windows_startup_status
            try:
                self.reply(200, windows_startup_status(self.server.workspace.state, self.path.rsplit("/", 1)[1]))
            except (OSError, RuntimeError, ValueError, HTTPException):
                self.reply(409, {"error": "Check the paired helper and Windows startup settings, then rescan."})
        elif self.path == "/api/models/startup":
            from hcm.provider_startup import startup_rows
            try:
                with self.server.file_client.request("GET", "/status?store=safe&path=", self.server.token) as response:
                    status = json.load(response) if response.status == 200 else {}
                workspace = self.server.workspace
                self.reply(200, startup_rows(workspace.home, workspace.state, status))
            except (OSError, RuntimeError, ValueError, HTTPException, KeyError, TypeError):
                self.reply(409, {"error": "Check the installed service before reviewing provider startup."})
        elif self.path == "/api/models/rescan":
            protected = []
            selected = None
            try:
                with self.server.file_client.request("GET", "/status?store=safe&path=", self.server.token) as response:
                    status = json.load(response) if response.status == 200 else {}
                if not status.get("incident"):
                    protected = status.get("localServers", [])
                    local = next((item for item in status.get("environments", [])
                                  if item.get("environment") == "local" and item.get("modelConfigured")), None)
                    if local:
                        selected = {"source": local.get("modelSource"), "model": local.get("model"),
                                    "active": local.get("modelReady") is True,
                                    "reconnectRequired": local.get("reconnectRequired") is True}
            except (OSError, HTTPException, ValueError):
                pass
            engines = models.rescan_engines(self.server.workspace.home, protected)
            self.reply(200, {"engines": engines, "protectedSelection": selected})
        elif self.path == "/api/models":
            try:
                result = {}
                try:
                    with self.server.file_client.request("GET", "/status?store=safe&path=", self.server.token) as response:
                        status = json.load(response) if response.status == 200 else {}
                    result["managedLocal"] = next((item for item in status.get("environments", [])
                                                   if item["environment"] == "local"), None)
                    result["modelReference"] = status.get("modelReference")
                    result["activeCloud"] = any(item["environment"] == "cloud" and item.get("running")
                                                for item in status.get("environments", []))
                    result["incident"] = bool(status.get("incident"))
                except (OSError, HTTPException, ValueError):
                    pass
                self.reply(200, result)
            except (OSError, ValueError):
                self.reply(409, {"error": "The selected model source could not be read. Check the model installation, then refresh Models and select the source again."})
        elif self.path in ("/api/managed/desktop/local", "/api/managed/desktop/cloud"):
            from hcm.desktop_client import desktop_lock, open_gateway

            role = self.path.rsplit("/", 1)[1]
            process = self.server.desktop_processes.get(role)
            status = "failed" if process and process.poll() not in (None, 0) else "closed"
            try:
                with desktop_lock(self.server.workspace.state, role) as acquired:
                    live = not acquired or (process is not None and process.poll() is None)
                if live:
                    status = "launching"
                    connection, state = open_gateway(role, "status", managed_files.owner_token(self.server.workspace.state))
                    connection.close()
                    if state.get("status") in {"connected", "gateway-ready"}:
                        status = state["status"]
            except (OSError, ValueError):
                pass
            self.reply(200, {"status": status})
        elif self.path in ("/api/agents/dispatch", "/api/agents/privacy"):
            self.reply(410, {"error": "Host profiles are independent. Select a protected environment in Managed Hermes."})
        elif self.path == "/api/overview":
            from hcm.confinement import private_text
            from hcm.desktop_client import BWRAP, display_state, installed_mark, installed_package_evidence
            state = self.server.workspace.state
            desktop = installed_package_evidence(state)
            desktop_version = desktop["version"]
            from hcm.managed_service import CODE, STATE, service_version
            managed_installation = inventory.managed_installation()
            marker = None
            try:
                marker = json.loads(private_text(state / "managed-retained.json", 128))
                if not isinstance(marker, dict):
                    marker = {}
            except FileNotFoundError:
                pass
            except (OSError, ValueError):
                marker = {}
            # Re-read the terminal result even after a lost HTTP acknowledgement.
            has_display_job, result = popup_overview(self.server)
            # A storage check supersedes recovery evidence. Only the display may
            # follow an unchanged keep marker across that check and its recheck.
            latest = result or {}
            pending = latest.get("plan")
            scan = latest.get("storage")
            kept = kept_layout(managed_installation, marker)
            # Display only: the protected service binds reuse to the exact record and volumes.
            landing = kept and not has_display_job and inventory.setup_marker(state / "managed-update.json") == "missing"
            reuse = None
            if kept and (landing or (latest.get("status") == "verified" and latest.get("detailState") == "removed"
                                     and latest.get("removalMode") == "keep")):
                try:
                    ref = json.loads(private_text(state / "managed-reuse.json", 128))["reference"]
                    if isinstance(ref, str) and re.fullmatch("[a-f0-9]{64}", ref):
                        reuse = ref
                except (KeyError, OSError, TypeError, ValueError):
                    pass
            keep_hint = (kept
                         and ((latest.get("status") == "pending" and isinstance(pending, dict)
                               and pending.get("operation") in ("inspect-storage", "inspect-recovery"))
                              or (latest.get("status") == "verified" and isinstance(scan, dict)
                                  and scan.get("detailState") == "retained")))
            failure = None
            if result and result.get("operation") in ("install", "inspect-recovery"):
                if result.get("failure") in ("setup-invalid", "setup-missing", "setup-owner", "setup-conflict",
                                             "setup-unavailable", "recovery-changed"):
                    failure = result["failure"]
                elif result["operation"] == "inspect-recovery" and result.get("status") in ("failed", "interrupted"):
                    failure = "unknown"
            decision = setup_decision(self.server, managed_installation)
            mode = decision["mode"]
            if mode == "resume":
                managed_installation = "Incomplete"
            if managed_installation == "Missing" and os.path.lexists(STATE) and marker is None and mode != "fresh":
                managed_installation = "Review required"
            managed_installation, retained, removal_mode = recovery_overview(managed_installation, marker, result)
            if kept and retained == "retained" and managed_installation == "Incomplete" and mode != "resume":
                managed_installation = "Missing"
            # A restart-safe UI hint, not authority to install. The fresh
            # reinstall command must verify the reference and protected state.
            post_purge = None
            if (mode == "check" and marker is None and managed_installation == "Incomplete"
                    and desktop["status"] == "absent" and inventory.setup_marker(state / "managed-update.json") == "missing"):
                try:
                    hint = json.loads(private_text(state / "managed-post-purge.json", 128))
                    ref = hint["reference"]
                    if isinstance(ref, str) and re.fullmatch(r"[a-f0-9]{64}", ref):
                        post_purge = ref
                except (KeyError, OSError, TypeError, ValueError):
                    pass
            evidence = inventory.setup_evidence(state) if mode == "check" and not kept else {}
            verify_on_install = (managed_installation == "Incomplete" and desktop["status"] == "absent"
                                 and not post_purge and purge_install_candidate(evidence))
            desktop_display = display_state(os.environ)
            from hcm.desktop_client import desktop_cache_status, installed_review, older_desktop_data
            backups = backup_envelope.saved_summaries(state)
            self.reply(200, {
                "platform": self.server.platform,
                "appVersion": self.server.app_version,
                "locations": {"hcm": str(Path(__file__).resolve().parent.parent),
                              "service": str(CODE), "backups": str(STATE / "backups")},
                "managedDesktop": desktop["status"] == "installed" or self.server.desktop is not None,
                "desktopVersion": desktop_version,
                "desktopPath": desktop["path"],
                "desktopPackageStatus": desktop["status"],
                "desktopReview": installed_review(state),
                "desktopCache": desktop_cache_status(state),
                "olderDesktopData": (not os.path.lexists(state / "older-desktop-notice.json") and older_desktop_data(state)),
                "desktopMark": installed_mark(state) if desktop_version else None,
                "clientIsolation": os.access(BWRAP, os.X_OK),
                "desktopDisplay": desktop_display,
                "cloudFirewall": os.access(NFT, os.X_OK),
                "wslDistro": os.environ.get("WSL_DISTRO_NAME") if "WSL2" in self.server.platform else None,
                "windowsHelper": windows_helper() if "WSL2" in self.server.platform else None,
                "x11IsolationRequired": desktop_display == "x11-needs-xephyr",
                "managedServiceInstalled": managed_installation == "Installed",
                "managedInstallation": managed_installation,
                "toolsStatus": ("Close both Desktop windows, then quit and reopen HCM to finish first setup."
                                if self.server.tools_status == "unavailable" and not os.path.lexists(
                                    self.server.workspace.home / ".local/share/hermes-managed-tools/current")
                                else self.server.tools_status),
                "setupMode": mode,
                "setupEvidence": evidence,
                "verifyPurgeOnInstall": verify_on_install,
                "retainedLanding": landing,
                "reuseReference": reuse,
                "postPurgeReference": post_purge,
                "backupSummaries": backups,
                "backupKeyReminder": bool(backups) and not (state / "backup-key-reminded.json").exists(),
                "privilegedWork": (self.server.popup_display[1] if self.server.popup_display and self.server.popup
                                   and self.server.popup[1] == self.server.popup_display[0]
                                   and self.server.popup[0].poll() is None else None),
                "setupExpires": int(1000 * (time.time() + decision["deadline"] - time.monotonic()))
                                if "deadline" in decision else None,
                "setupFailure": failure,
                "serviceVersion": service_version() if managed_installation == "Installed" else None,
                "managedRetained": retained,
                "retainedKeepHint": keep_hint,
                "managedRemovalMode": removal_mode,
                "managedUpdatePending": (state / "managed-update.json").is_file(),
                "commands": {name: shutil.which(name) for name in ("hermes", "docker", "systemctl")},
                "pending": pending_operations(self.server.workspace.state),
            })
        else:
            self.reply(404, {"error": "Unknown request. Rescan from the installed HCM window."})

    def check_managed_review(self):
        if time.monotonic() >= self.server.managed_deadline:
            self.server.plans.pop("managed", None)
            raise ValueError("The managed review expired. Review the current plan again.")

    def json_request(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not (0 < length <= 8192) or self.headers.get("Content-Type") != "application/json":
            raise ValueError("Expected a small JSON request. Reload HCM and submit the form again.")
        body = self.rfile.read(length)
        if self.server.desktop_tls is not None and len(body) != length:
            raise ValueError("The request body ended early. Retry the operation from HCM.")
        request = json.loads(body)
        if not isinstance(request, dict):
            raise ValueError("Expected a JSON object. Reload HCM and submit the form again.")
        return request

    def update_terminal_attention(self):
        try:
            request = self.json_request()
            if (set(request) != {"id", "step"} or not isinstance(request["id"], str)
                    or not re.fullmatch(r"[a-f0-9]{32}", request["id"])):
                raise ValueError("The administrator terminal acknowledgement is invalid.")
            cancelling = self.path.endswith("/cancel")
            attention = self.server.terminal_attention
            action = attention.cancel if cancelling else attention.acknowledge
            with self.server.native_admission:
                accepted = not self.server.native_stopping and action(request["id"], request["step"])
            if not accepted:
                raise ValueError("The administrator terminal reservation is no longer awaiting attention.")
            self.reply(200, {"status": "cancelled" if cancelling else "acknowledged"})
        except ValueError as error:
            self.reply(409, {"error": str(error)})

    def more_input(self):
        """Report bytes already sent past the framed body, without waiting for the peer to close."""
        limit = self.connection.gettimeout()
        self.connection.settimeout(0)
        try:
            return bool(self.rfile.peek(1))
        except ssl.SSLWantReadError:
            return False
        finally:
            self.connection.settimeout(limit)

    def import_native_input(self):
        def field(name, pattern):
            values = self.headers.get_all("X-HCM-Transfer-" + name, [])
            if len(values) != 1 or not re.fullmatch(pattern, values[0]):
                raise ValueError("The private transfer selection is invalid.")
            return values[0]

        reference = field("Reference", r"[a-f0-9]{64}")
        field("Direction", "import")
        consumer = field("Consumer", "appimage|portable-zip|backup-key")
        operation = field("Operation", "install|update|repair" if consumer == "appimage" else "portable-inspect|portable-restore")
        if reference in self.server.native_input_references or len(self.server.native_input_references) >= 1024:
            raise ValueError("Choose a new file for this review.")
        selected_review = None
        if consumer == "backup-key":
            review_code = field("Review", "[a-f0-9]{64}")
            approved = self.server.plans.get("managed")
            if (not approved or approved[0] != review_code or approved[1].get("operation") != operation or
                    not approved[1].get("nativeBackup") or time.monotonic() >= self.server.managed_deadline):
                raise ValueError("Review the portable ZIP before selecting its backup key.")
            selected_review = approved[1]["backupReview"]["summary"]["keyId"]
        self.server.native_input_references.add(reference)
        for old, (_, item) in list(self.server.native_inputs.items()):
            if consumer != "backup-key" or item.consumer == "backup-key":
                self.server.discard_native_input(old)
        if "WSL2" in self.server.platform:
            size = field("Length", r"[1-9][0-9]{0,18}")
            length = native_input.input_length(size, consumer)
            if (self.headers.get_all("Content-Type") != ["application/octet-stream"] or
                    self.headers.get_all("Content-Length") != [str(length + 65)]):
                raise ValueError("The selected file framing is invalid.")
            name = base64.b64decode(field("Name", r"[A-Za-z0-9+/=]{1,344}"), validate=True).decode("utf-8")
            state = self.server.workspace.state
            required_space = 0 if consumer == "backup-key" else (2 if consumer == "appimage" else 1) * length + 64 * 1024**2
            item = native_input.streamed_input(consumer, name, size, self.rfile, state, self.more_input,
                                               required_space=required_space)
        else:
            request = self.json_request()
            if set(request) != {"name", "path", "size", "identity"} or self.more_input():
                raise ValueError("The private file selection is invalid.")
            item = native_input.local_input(consumer, request["name"], request["size"],
                                            request["path"], request["identity"])
        if consumer == "portable-zip" and not item.name.lower().endswith(".zip"):
            item.close()
            raise ValueError("Choose a portable ZIP file.")
        if selected_review:
            try:
                with item.open() as key_file:
                    _, item.proof = native_input.reviewed_key(key_file, selected_review)
            except (OSError, ValueError):
                item.close()
                raise
            item.review = review_code
        self.server.native_inputs[reference] = (operation, item)

        def expire():
            with self.server.lock:
                self.server.discard_native_input(reference)

        timer = threading.Timer(native_input.SELECTION_LIFETIME, expire)
        timer.daemon = True
        self.server.native_input_timers[reference] = timer
        timer.start()
        self.reply(201, {"status": "selected"})

    def export_native_file(self):
        headers = self.headers
        references = headers.get_all("X-HCM-Transfer-Reference", [])
        with self.server.lock:
            transfer = self.server.native_export
            if (not transfer or transfer.claimed or references != [transfer.reference] or
                    headers.get_all("X-HCM-Transfer-Direction", []) != ["export"] or
                    headers.get_all("X-HCM-Transfer-Consumer", []) != ["portable-zip"]):
                self.reply(409, {"error": "Review the private portable export again."})
                return
            transfer.claimed = True
        try:
            if not transfer.ready.wait(7200):
                raise ValueError("The protected export is still running.")
            result, _ = read_private_record(transfer.record, 512 * 1024)
            item = result["portable"]
            if (result["status"] != "verified" or result.get("nativeExport") != transfer.reference or
                    item.get("exported") is not False or type(item.get("size")) is not int or
                    not 0 < item["size"] < 2**63 or not re.fullmatch(r"[a-f0-9]{64}", item.get("digest", "")) or
                    os.fstat(transfer.file.fileno()).st_size != item["size"]):
                raise ValueError("The protected ZIP could not be prepared.")
        except (OSError, ValueError, TypeError, KeyError):
            self.reply(409, {"error": "Check Activity and the managed backup before exporting again."})
            return
        self.reply_headers(200, item["size"], "application/zip")
        self.send_header("X-HCM-Source", item["digest"])
        self.end_headers()
        try:
            transfer.file.seek(0)
            managed_files.stream(transfer.file, self.wfile, item["size"])
            transfer.delivered = True
        except (OSError, ValueError, HTTPException):
            self.close_connection = True

    def finish_native_export(self, request):
        transfer = self.server.native_export
        status = request.get("status")
        if (not transfer or set(request) != {"reference", "status"} or request["reference"] != transfer.reference or
                status not in ("saved", "refused", "uncertain")):
            raise ValueError("The private export destination no longer matches the reviewed operation.")
        if not transfer.ready.is_set():
            if status == "saved":
                raise ValueError("Wait for the protected portable operation to finish.")
            transfer.abandoned = True
            self.reply(202, {"status": "awaiting-protected-result"})
            return
        self.server.record_native_export(transfer, status)
        self.reply(200, {"status": "recorded"})

    def check_version(self, request):
        app = request.get("app") if self.path == "/api/versions/check" else None
        if "WSL2" in self.server.platform and app not in ("hcm", "managed-agent", "desktop-linux", "desktop-windows"):
            raise ValueError("Available on native Ubuntu only. Use the Windows companion for Windows changes.")
        if app == "hcm":
            from hcm import application_update
            if set(request) != {"app"}:
                raise ValueError("Choose Check HCM release without extra fields.")
            try:
                _, tag = application_update.stable_release_metadata()
            except (OSError, ValueError, HTTPException, KeyError, TypeError):
                self.reply(200, {"latest": None, "status": "Unavailable", "url": None})
            else:
                latest = tag[1:]
                available = offers_hcm(self.server.app_version, latest)
                self.reply(200, {"latest": latest, "status": "Newer version available" if available else "Up to date",
                                 "url": f"https://github.com/{application_update.PROJECT}/releases/tag/{tag}"})
            return
        elif app == "desktop-linux":
            if set(request) != {"app"}:
                raise ValueError("Choose the current Linux Desktop architecture.")
            try:
                package = versions.linux_desktop_release()
            except (OSError, ValueError, HTTPException):
                self.reply(200, {"latest": None, "status": "Official Linux release metadata unavailable."})
            else:
                from hcm.desktop_client import installed_package_evidence

                current = installed_package_evidence(self.server.workspace.state)["version"]
                self.reply(200, {"latest": package["version"], "architecture": package["architecture"],
                                 "reference": code_for(package),
                                 "url": package["url"], "comparison": versions.comparison("hermes", current, package["version"]),
                                 "status": "Official Linux package identified. Verify package bytes before installation."})
        elif app == "desktop-windows":
            if set(request) != {"app"} or "WSL2" not in self.server.platform:
                raise ValueError("Check Windows Desktop from its managed WSL2 distribution.")
            from hcm.windows_desktop import windows_desktop_package

            arch = {"x86_64": "x64", "aarch64": "arm64"}.get(os.uname().machine)
            try:
                release, _ = versions.official_hermes_release()
                package = windows_desktop_package(release, arch, versions.fetch) if release else None
            except (OSError, ValueError, HTTPException, KeyError, TypeError):
                package = None
            self.reply(200, {"latest": package["version"] if package else None, "architecture": arch,
                             "status": "Official Windows package identified." if package else "Official Windows release metadata unavailable."})
        elif app == "managed-agent":
            from hcm import agent_release

            if set(request) != {"app"}:
                raise ValueError("Review the current managed runtime before checking available releases.")
            with self.server.file_client.request("GET", "/status?store=library&path=", self.server.token) as response:
                installed = json.load(response) if response.status == 200 else {}
            try:
                candidate = agent_release.discover()
            except ValueError:
                candidate = None
            latest = candidate["version"] if candidate else None
            switch = installed.get("agentSwitch") or {}
            comparable = versions.comparison("hermes", switch.get("version"), latest)
            eligible = ("agent-switch-v1" in installed.get("capabilities", ()) and not installed.get("incident")
                        and comparable == "Newer version available")
            self.reply(200, {"installed": installed.get("agentVersion"), "image": installed.get("image"),
                             "latest": latest, "candidate": candidate,
                             **({"upgradeReference": switch["reference"]} if eligible and switch.get("reference") else {}),
                             "status": versions.comparison("hermes", installed.get("agentVersion"), latest)
                             if candidate else agent_release.UNAVAILABLE})
        elif self.path == "/api/versions/check":
            app = request.get("app")
            release = versions.check(app, request.get("installed"))
            self.reply(200, release)
        else:
            raise ValueError("Source management has retired. Rescan Local providers instead.")


    def do_POST(self):
        if not self.allowed(api=True):
            self.reply(403, {"error": "Request refused. Reopen HCM from its installed desktop entry."})
            return
        if self.server.desktop_tls is not None:
            self.server.classify_native_request()
        if self.path in ("/api/native/attention", "/api/native/attention/cancel") and self.server.desktop_tls is not None:
            self.update_terminal_attention()
            return
        if self.path in {"/api/docker-remove/plan", "/api/docker-remove/apply"}:
            self.reply(409, {"error": DOCKER_REMOVAL_RETIRED})
            return
        if self.path.startswith("/api/files/"):
            self.file_browser()
            return
        if self.path == "/api/versions/check" and self.server.desktop_tls is not None:
            try:
                self.check_version(self.json_request())
            except (OSError, ValueError, HTTPException):
                self.reply(409, {"error": "Release metadata is unavailable. Check again in System status."})
            return
        # A response can reach a client just before the previous handler
        # releases this lock. Give that handler time to finish its cleanup.
        if not self.server.lock.acquire(timeout=0.2):
            self.reply(409, {"error": "Another change is in progress. Wait for the current operation to finish before starting another."})
            return
        managed_started = False
        try:
            finishing_export = self.path == "/api/transfers/published" and self.server.desktop_tls is not None
            if not finishing_export and self.server.popup and self.server.popup[0].poll() is None:
                self.reply(409, {"error": "A privileged terminal is running. Complete or cancel the operation in the open terminal first."})
                return
            if not finishing_export and self.server.vendor_job and self.server.vendor_job[0].is_alive():
                self.reply(409, {"error": "A user operation is in progress. Wait for the current operation to finish before starting another."})
                return
            if self.path == "/api/transfers/import" and self.server.desktop_tls is not None:
                try:
                    self.import_native_input()
                except (ValueError, OSError, HTTPException):
                    self.reply(409, {"error": "The selected file could not be verified. Choose it again and check available space."})
                return
            request = self.json_request()
            if self.server.desktop_tls is not None:
                self.server.expire_plans()
            if self.path == "/api/native/rescan" and self.server.desktop_tls is not None:
                if request:
                    raise ValueError("Rescan does not take parameters.")
                self.server.reconcile_interruptions()
                self.reply(200, {"status": "checked"})
            elif self.path == "/api/review/cancel":
                if (set(request) != {"family", "code"} or not isinstance(request["family"], str)
                        or not isinstance(request["code"], str)):
                    raise ValueError("Choose the review to cancel.")
                self.server.cancel_plan(request["family"], request["code"])
                self.reply(200, {"status": "cancelled"})
            elif self.path in ("/api/native/quit", "/api/native/quit-check") and self.server.desktop_tls is not None:
                if request:
                    raise ValueError("Quit does not accept operation parameters.")
                if self.path.endswith("-check"):
                    self.server.prepare_native_quit(commit=False)
                    self.reply(200, {"status": "idle"})
                else:
                    self.server.prepare_native_quit()
                    try:
                        self.reply(200, {"status": "stopping"})
                    finally:
                        self.server.shutdown()
            elif self.path == "/api/transfers/discard" and self.server.desktop_tls is not None:
                reference = request.get("reference")
                if set(request) != {"reference"} or not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference):
                    raise ValueError("The private transfer reference is invalid.")
                self.server.discard_native_input(reference)
                self.reply(200, {"status": "discarded"})
            elif self.path == "/api/transfers/published" and self.server.desktop_tls is not None:
                self.finish_native_export(request)
            elif self.path == "/api/workflow/plan":
                if set(request) != {"operation"} or request["operation"] not in ("setup", "upgrade"):
                    raise ValueError("Choose setup or upgrade.")
                self.server.workflow = review_workflow(self.server, request["operation"])
                self.reply(200, self.server.workflow)
            elif self.path in ("/api/workflow/apply", "/api/workflow/cancel"):
                approved = self.server.plans.get("workflow")
                if not approved or request != {"code": approved[0]}:
                    raise ValueError("Review the current workflow again.")
                if time.monotonic() >= self.server.managed_deadline:
                    self.server.cancel_plan("workflow", approved[0])
                    raise ValueError("Review the current workflow again.")
                del self.server.plans["workflow"]
                if self.path.endswith("/cancel"):
                    invalidate_setup(self.server, approved[1])
                    self.server.workflow = {"status": "cancelled"}
                    self.reply(200, self.server.workflow)
                else:
                    if not setup_matches(self.server, approved[1]):
                        raise ValueError("Setup changed. Check the previous installation again.")
                    record = self.server.workspace.state / ("workflow-" + approved[0] + ".json")
                    write_record(record, {"status": "pending", "operation": approved[1]["operation"],
                                          "message": "Verifying the reviewed installation and release…"})
                    self.server.workflow = record
                    worker = threading.Thread(target=execute_workflow, args=(self.server, approved[1], record))
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path in ("/api/managed/desktop/stop", "/api/managed/desktop/restart"):
                role, reference = request.get("environment"), request.get("reference")
                operation = self.path.rsplit("/", 1)[1]
                if (role not in ("cloud", "local") or set(request) != {"environment", "reference"}
                        or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference)):
                    raise ValueError("Review the running environment before confirming the change.")
                from hcm.desktop_client import open_gateway
                state = self.server.workspace.state
                token = managed_files.owner_token(state)
                process = self.server.desktop_processes.get(role)

                def change_environment():
                    connection, result = open_gateway(role, operation, token, action={"actionReference": reference})
                    connection.close()
                    if process is not None and process.poll() is None:
                        process.terminate()
                    return result

                if operation == "stop":
                    self.reply(200, change_environment())
                else:
                    pending = state / f"service-{secrets.token_hex(12)}.json"
                    write_record(pending, {"status": "pending", "message": "Verifying the restarted managed gateway."})

                    def restart():
                        try:
                            if change_environment() != {"status": "verified"}:
                                raise ValueError("Restart result unavailable.")
                        except (OSError, ValueError):
                            write_record(pending, {"status": "failed",
                                                   "message": "Restart was not verified. Rescan Managed Hermes and review the current environment before retrying."})
                        else:
                            write_record(pending, {"status": "verified",
                                                   "message": "The managed gateway restarted. Open Desktop to reconnect."})

                    worker = threading.Thread(target=restart)
                    self.server.vendor_job = (worker, pending)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path == "/api/managed/tools/repair" and self.server.desktop_tls is not None:
                if (request != {"version": self.server.app_version} or self.server.tools_status != "unavailable"
                        or inventory.managed_installation() != "Installed"):
                    raise ValueError("Check the installed release and review the repair again.")
                adopt_managed_tools(self.server, repair=True)
                self.reply(200, {"status": "ready"})
            elif self.path == "/api/managed/desktop/reset":
                from hcm.desktop_client import reset_preferences
                role = request.get("environment")
                if (role not in ("cloud", "local") or set(request) != {"environment", "confirm"}
                        or request["confirm"] is not True):
                    raise ValueError("Choose Local or Cloud and confirm Reset Desktop settings in Components.")
                current = self.server.desktop_processes.get(role)
                if current is not None and current.poll() is None:
                    raise ValueError("Close this environment's Desktop window before resetting its settings.")
                reset_preferences(self.server.workspace.state, role)
                self.reply(200, {"status": "reset"})
            elif self.path == "/api/managed/desktop":
                role = request.get("environment")
                refs = {"actionReference", "switchReference"}
                from hcm.desktop_client import desktop_lock, display_problem, display_state, installed_version, open_gateway
                if (role not in ("cloud", "local") or request.keys() - ({"environment"} | refs)
                        or (self.server.desktop is None and installed_version(self.server.workspace.state) is None)):
                    raise ValueError("Choose an environment and configure the official Hermes Agent Desktop package.")
                if problem := display_problem(display_state(os.environ), "WSL2" in self.server.platform):
                    raise ValueError(problem)
                args = [sys.executable, "-m", "hcm.desktop_client", str(self.server.workspace.state), role]
                if self.server.desktop_tls is not None:
                    # An independent guard belongs to this launch, so closing the
                    # manager cannot release exclusion during Desktop teardown.
                    private = "WSL2" in self.server.platform
                    directory = (self.server.workspace.home / ".local/state/hcm-package" if private
                                 else Path("/var/lib/hcm-package"))
                    args = [str(directory / "hcm-desktop-role"), role]
                if self.server.desktop is not None:
                    args.append(str(self.server.desktop))
                for key, flag in (("actionReference", "--action-reference"), ("switchReference", "--switch-reference")):
                    if key in request:
                        value = request[key]
                        if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
                            raise ValueError("Rescan and review the current environment before launching.")
                        args.extend((flag, value))
                current = self.server.desktop_processes.get(role)
                with desktop_lock(self.server.workspace.state, role) as acquired:
                    launching = not acquired or (current is not None and current.poll() is None)
                if not launching:
                    if self.server.desktop_tls is not None:
                        try:
                            active = self.server.workspace.home / ".local/share/hermes-managed-tools/current"
                            if not os.path.lexists(active) or self.server.tools_status != "ready":
                                adopt_managed_tools(self.server)
                            else:
                                checks = runpy.run_path(str(directory / "hcm-managed-tools"))
                                checks["verified_tree"](checks["active_tree"](self.server.workspace.home, os.getuid()), os.getuid())
                        except ToolsFolderError:
                            raise
                        except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError):
                            self.server.tools_status = "unavailable"
                            raise ValueError("Close both Desktop windows, retry, or review managed tools repair in System status.") from None
                    self.server.desktop_processes[role] = subprocess.Popen(
                        args, stdin=subprocess.DEVNULL, start_new_session=True)
                else:
                    try:
                        connection, result = open_gateway(role, "status", managed_files.owner_token(self.server.workspace.state))
                        connection.close()
                        if result.get("status") == "connected":
                            self.reply(200, {"status": "already-open"})
                            return
                    except (OSError, ValueError):
                        pass
                self.reply(202, {"status": "launching"})
            elif self.path == "/api/windows-helper/open":
                if request or "WSL2" not in self.server.platform:
                    raise ValueError("Open the helper from HCM in Ubuntu on WSL2.")
                self.reply(200, windows_helper(start=True))
            elif self.path == "/api/backup/restore-review":
                if request:
                    raise ValueError("Review the current managed installation.")
                with self.server.file_client.request("GET", "/restore-review?store=safe&path=", self.server.token) as response:
                    review = json.load(response)
                    if response.status != 200 or not isinstance(review, dict) or not isinstance(review.get("reference"), str):
                        raise ValueError("Check that Hermes is closed and review the restore destination again.")
                self.reply(200, {"reference": review["reference"]})
            elif self.path == "/api/managed/profile-removal":
                role, name = request.get("environment"), request.get("profile")
                if (set(request) != {"environment", "profile"} or role not in ("cloud", "local")
                        or not isinstance(name, str) or name == "default" or not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name)):
                    raise ValueError("Choose a non-default managed profile for removal.")
                with self.server.file_client.request("GET", f"/profile-removal?store=safe&path={role}/{name}",
                                                     self.server.token) as response:
                    review = json.load(response)
                    if (response.status != 200 or not isinstance(review, dict)
                            or any(not isinstance(review.get(k), str) or not re.fullmatch(r"[a-f0-9]{64}", review[k])
                                   for k in ("reference", "serviceUpdateReference"))):
                        raise ValueError("The profile could not be verified. Stop the affected environment and review the profile again.")
                self.reply(200, {k: review[k] for k in ("reference", "serviceUpdateReference")})
            elif self.path == "/api/backup/restore-agent":
                from hcm import agent_release

                if request or inventory.managed_installation() != "Missing":
                    raise ValueError("Check the existing installation before choosing an Agent for restore.")
                self.reply(200, {"agent": agent_release.discover()})
            elif self.path == "/api/backup/key-reminded":
                state = self.server.workspace.state
                if request or not backup_envelope.saved_summaries(state):
                    raise ValueError("The backup key reminder is available after a backup is saved.")
                write_record(state / "backup-key-reminded.json", {"shown": True})
                self.reply(200, {"shown": True})
            elif self.path == "/api/desktop/older-data-noted":
                from hcm.desktop_client import older_desktop_data

                state = self.server.workspace.state
                if request or not older_desktop_data(state):
                    raise ValueError("Earlier managed Desktop files were not found.")
                write_record(state / "older-desktop-notice.json", {"shown": True})
                self.reply(200, {"shown": True})
            elif self.path in {"/api/desktop/cleanup/plan", "/api/desktop/cleanup/apply"}:
                from hcm.desktop_client import clean_desktop_cache, review_desktop_cache
                from hcm.privilege import retained_status

                state = self.server.workspace.state
                if retained_status(state) == "removing" or inventory.setup_marker(state / "managed-update.json") != "missing":
                    raise ValueError("Finish the pending maintenance before removing unused Desktop packages.")
                if self.path.endswith("/plan"):
                    if set(request) != {"reference"}:
                        raise ValueError("Check the currently unused Desktop packages first.")
                    review = review_desktop_cache(state)
                    if request["reference"] != code_for(review):
                        raise ValueError("The unused Desktop packages changed. Refresh the list before removing any packages.")
                    code = secrets.token_urlsafe(32)
                    self.server.plans.clear()
                    self.server.plans["desktop-cleanup"] = (code, review, time.monotonic() + 600)
                    self.reply(200, {"code": code, "count": len(review["entries"]),
                                     "bytes": sum(item["size"] for item in review["entries"])})
                else:
                    approved = self.server.plans.get("desktop-cleanup")
                    if (not approved or set(request) != {"code"} or request["code"] != approved[0]
                            or time.monotonic() >= approved[2]):
                        raise ValueError("The package review expired or changed. Review the unused packages again.")
                    del self.server.plans["desktop-cleanup"]
                    self.reply(200, clean_desktop_cache(state, approved[1]))
            elif self.path in ("/api/desktop/plan", "/api/desktop/apply"):
                from hcm.desktop_client import (DESKTOP_RECOVERY_EFFECT, check_install_receipt,
                    desktop_package_expectation, desktop_removal_target, install_package, installed_package_evidence,
                    installed_review, malformed_desktop_target)
                from hcm.privilege import retained_status

                state = self.server.workspace.state
                if retained_status(state) == "removing":
                    raise ValueError("Finish the reviewed uninstall before changing Desktop.")
                if self.path.endswith("/plan") and request == {"operation": "recover"}:
                    reviewed = installed_review(state)
                    target = desktop_removal_target(state)
                    if not reviewed or not malformed_desktop_target(target) or installed_review(state) != reviewed:
                        raise ValueError("No safely recoverable Desktop receipt was found. Check the private package directory.")
                    plan = {"operation": "recover", "desktopTarget": target, "effect": DESKTOP_RECOVERY_EFFECT,
                            "installedReference": reviewed,
                            "installedPackage": installed_package_evidence(state)}
                    code = secrets.token_urlsafe(32)
                    self.server.plans.clear()
                    self.server.plans["desktop"] = (code, plan, time.monotonic() + MANAGED_REVIEW_SECONDS)
                    self.reply(200, {"code": code, **plan})
                elif self.path.endswith("/plan"):
                    source = request.get("source")
                    selected = None
                    if source and self.server.desktop_tls is not None:
                        selected = self.server.reviewed_native_input(source, request.get("operation"))
                    elif source and (not isinstance(source, str) or len(source) > 4096 or not Path(source).is_absolute()):
                        raise ValueError("Supply an absolute path to a matching official AppImage, or leave it empty to download.")
                    if request.keys() - {"source", "operation"}:
                        raise ValueError("Choose a matching official AppImage or review the official download.")
                    reviewed = installed_review(state)
                    desktop = installed_package_evidence(state)
                    if not reviewed:
                        raise ValueError("Check the current Desktop receipt before changing the package.")
                    if desktop["status"] == "unverified":
                        raise ValueError("Review Desktop receipt recovery before installing or repairing the official package.")
                    repair = request.get("operation") == "repair"
                    try:
                        release = (versions.linux_desktop_repair_release(desktop["version"]) if repair
                                   else versions.linux_desktop_release())
                    except versions.DesktopSuperseded:
                        raise ValueError("No exact-version Desktop metadata is available. Use System status → Check again, then review the newer package separately.") from None
                    except (ValueError, OSError, HTTPException, RecursionError):
                        if repair:
                            raise ValueError("Repair requires a verified installed version and exact-version official metadata. "
                                             "Check your connection and retry the Linux release check.") from None
                        raise ValueError("The official Linux release metadata could not be verified. Check your connection and retry.") from None
                    comparison = versions.comparison("hermes", desktop["version"], release["version"])
                    operation = ("install" if desktop["status"] == "absent" else
                                 "update" if comparison == "Newer version available" else "repair")
                    if request.get("operation", operation) == "repair" and (
                            desktop["status"] not in {"installed", "damaged"} or desktop["version"] != release["version"]):
                        raise ValueError("Repair requires a verified installed version and exact-version official metadata. "
                                         "Check official Linux release; use Upgrade only if a newer package is offered.")
                    if request.get("operation", operation) != operation:
                        raise ValueError("This operation does not match the current versions. Use System status → Check again, then review the offered version.")
                    if selected:
                        from hcm.desktop_client import package_name
                        package_name(release)
                        if selected.name != release["url"].rsplit("/", 1)[1] or selected.size != release["size"]:
                            raise ValueError("The selected AppImage name or length does not match the official release.")
                        with selected.open() as package:
                            digest = hashlib.file_digest(package, "sha512").digest()
                        if not hmac.compare_digest(digest, base64.b64decode(release["sha512"], validate=True)):
                            raise ValueError("The selected AppImage bytes do not match the official release.")
                    effect = "Verify and install the packaged Desktop."
                    if operation == "repair":
                        effect = f"Repair the same Desktop version ({release['version']})."
                    plan = {"release": release, "source": source or None, "targetVersion": release["version"],
                            "operation": operation, "comparison": comparison, "installedPackage": desktop,
                            "installedReference": reviewed, "releaseReference": code_for(release),
                            "installedVersion": desktop["version"], "sha512": release["sha512"],
                            "url": release["url"], "settings": [f"{release['architecture']} · {release['size']:,} bytes"],
                            "packageReuse": desktop_package_expectation(state, release, source=source),
                            "effect": effect + " Keep the previous package and both Hermes environments."}
                    check_install_receipt(state, plan)
                    code = code_for(plan)
                    if selected:
                        selected.review = code
                    self.server.plans.clear()
                    self.server.plans["desktop"] = (code, plan, time.monotonic() + MANAGED_REVIEW_SECONDS)
                    self.reply(200, {"code": code, **plan})
                else:
                    approved = self.server.plans.get("desktop")
                    if not approved or request != {"code": approved[0]}:
                        raise ValueError("Review the exact Desktop package before installing.")
                    code, plan = self.server.plans.pop("desktop")[:2]
                    check_install_receipt(state, plan)
                    record = state / f"desktop-{code}.json"
                    selected = None
                    if self.server.desktop_tls is not None and plan.get("source"):
                        selected = self.server.reviewed_native_input(plan["source"], plan["operation"])
                        if selected.review != code:
                            raise ValueError("Review the exact AppImage selection before installing.")
                    write_record(record, {"status": "pending", "message": "Checking the official Desktop release."})
                    arguments = (state, plan, record)
                    if selected:
                        self.server.consume_native_input(plan["source"])
                        arguments += (selected,)
                    worker = threading.Thread(target=install_package, args=arguments)
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    self.reply(202, {"status": "pending"})
            elif self.path in ("/api/agents/create/plan", "/api/agents/create/apply",
                             "/api/agents/tooling/plan", "/api/agents/tooling/apply"):
                self.server.plans.pop("create", None)
                self.server.plans.pop("tooling", None)
                self.reply(410, {"error": "Create and initialise profiles in Hermes."})
            elif self.path in ("/api/hermes/plan", "/api/hermes/apply",
                               "/api/hermes-upgrade/plan", "/api/hermes-upgrade/apply"):
                self.server.plans.pop("hermes", None)
                self.server.plans.pop("hermes-upgrade", None)
                self.reply(410, {"error": "Prepare protected Hermes runtimes from Managed Hermes. Independent host installations are preserved."})
            elif self.path == "/api/legacy-gateway-migrate/plan" and request.get("remove") is not True:
                saved = self.server.plans.get("legacy-gateway-migrate")
                if saved and saved[1].get("removeOnly") is not True:
                    del self.server.plans["legacy-gateway-migrate"]
                self.reply(410, {"error": "Independent gateways are preserved. Only reviewed removal is supported."})
            elif self.path == "/api/prerequisite/plan" and request.get("kind") in ("group", "remove-group"):
                saved = self.server.plans.get("prerequisite")
                if saved and saved[1].get("kind") in ("group", "remove-group"):
                    del self.server.plans["prerequisite"]
                self.reply(410, {"error": "HCM does not change Docker group membership. Existing access is preserved."})
            elif self.path in ("/api/versions/check", "/api/models/detect"):
                self.check_version(request)
            elif self.path.startswith(("/api/workspace/", "/api/agents/")):
                slot = self.path.split("/")[3] if self.path.startswith("/api/agents/") else "workspace"
                if slot in ("access", "folders", "credentials", "delete", "modify", "dispatch", "workspace"):
                    self.server.plans.pop(slot, None)
                self.reply(410, {"error": "Host profile changes are retired. Use the protected stores in Managed Hermes."})
            elif self.path == "/api/maintenance/plan":
                if request.get("action") == "backups":
                    raise ValueError("Use Storage & Backups to review permanent deletion.")
                if request.get("action") in ("hermes-update", "hermes-replace", "image", "gateway-repair"):
                    raise ValueError("The selected action has no verified managed target. Independent host installations are preserved. Rescan Managed Hermes and select a protected environment.")
                plan = maintenance.preview(self.server.workspace.home, self.server.workspace.state, request)
                if set(request) != {"action", "server", "enable", "reference"}:
                    raise ValueError("Check startup before reviewing this change.")
                self.server.startup_deadline = time.monotonic() + 180
                code = secrets.token_hex(16)
                self.server.plans.clear()
                self.server.plans["maintenance"] = (code, plan)
                self.reply(200, {"code": code, **plan})
            elif self.path == "/api/maintenance/apply":
                approved = self.server.plans.get("maintenance")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Review the maintenance plan before confirming.")
                code, plan = approved
                if plan["action"] != "provider-startup":
                    self.server.plans.pop("maintenance")
                    raise ValueError("Use Storage & Backups to review permanent deletion.")
                del self.server.plans["maintenance"]
                if time.monotonic() >= self.server.startup_deadline:
                    raise ValueError("Startup review expired. Check startup settings again.")
                state = self.server.workspace.state
                pending = state / f"service-{code}.json"
                write_record(pending, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=maintenance.run,
                                          args=(self.server.workspace.home, state, plan, pending))
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/models/plan":
                if request.get("action") in ("configure-profile", "verify-profile"):
                    raise ValueError("The selected managed default agent has no verified model route. Configure and test the selected environment’s connection in Models.")
                raise ValueError("Source management has retired. Review LM Studio in Local Hermes.")
            elif self.path == "/api/managed/check-cloud":
                from hcm.desktop_client import open_gateway
                reference = request.get("reference")
                if set(request) != {"reference"} or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference):
                    raise ValueError("Rescan Cloud before checking connectivity.")
                connection, result = open_gateway("cloud", "check-cloud", managed_files.owner_token(self.server.workspace.state),
                                                  action={"actionReference": reference})
                connection.close()
                self.reply(200, result)
            elif self.path == "/api/models/default-test":
                reference = request.get("reference")
                if set(request) != {"reference"} or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference):
                    raise ValueError("Review the Local route and rescan before testing the default agent.")
                state = self.server.workspace.state
                pending = state / f"local-test-{secrets.token_hex(12)}.json"
                write_record(pending, {"status": "pending", "message": "Testing the default agent through the approved Local model."})

                from hcm.managed_desktop import LocalTestFailed

                def test_default():
                    try:
                        from hcm.desktop_client import open_gateway
                        connection, result = open_gateway("local", "test-local", managed_files.owner_token(state),
                                                          action={"actionReference": reference})
                        connection.close()
                        if result != {"status": "verified"}:
                            raise ValueError("Unverified Local test result.")
                    except LocalTestFailed as error:
                        write_record(pending, {"status": "failed", "message": str(error)})
                    except (OSError, ValueError):
                        write_record(pending, {"status": "failed",
                                               "message": "The Local default-agent test could not be verified. Check the approved model and effective settings in Inference."})
                    else:
                        write_record(pending, {"status": "verified",
                                               "message": "The Local default agent replied through the approved model route."})

                worker = threading.Thread(target=test_default)
                self.server.vendor_job = (worker, pending)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path == "/api/models/apply":
                raise ValueError("This plan has retired. Rescan Local providers.")
            elif self.path == "/api/service/plan":
                if request.get("kind") in ("engine", "desktop", "gateway-install", "gateway-start", "gateway-restart", "gateway-repair"):
                    raise ValueError("The selected action requires a verified managed runtime or engine service. Check Docker and complete protected setup in Managed Hermes.")
                plan = services.preview(self.server.workspace.home, request.get("kind"))
                planned = {**plan, "argv": [["/usr/bin/setpriv", "--no-new-privs", *argv] for argv in plan["actions"]]}
                code = code_for({**planned, "nonce": secrets.token_hex(16)})
                self.server.plans.clear()
                self.server.plans["service"] = (code, plan, time.monotonic() + MANAGED_REVIEW_SECONDS)
                self.reply(200, {"code": code, **planned})
            elif self.path == "/api/service/apply":
                approved = self.server.plans.get("service")
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Preview the user operation again before confirming.")
                code, plan = approved[:2]
                del self.server.plans["service"]
                record = self.server.workspace.state / f"service-{code}.json"
                write_record(record, {"status": "pending", "plan": plan})
                worker = threading.Thread(target=services.run, args=(self.server.workspace.home, plan, record))
                self.server.vendor_job = (worker, record)
                worker.start()
                self.reply(202, {"status": "pending"})
            elif self.path in ("/api/managed/plan", "/api/docker/plan", "/api/prerequisite/plan"):
                kind = self.path.split("/")[2]
                privileged_terminal(self.server)
                nonce = secrets.token_hex(16)
                if kind == "managed":
                    output_reference = request.get("outputReference")
                    if self.server.desktop_tls is not None and request.get("operation") in {"portable-export", COMBINED_BACKUP}:
                        if not isinstance(output_reference, str) or not re.fullmatch(r"[a-f0-9]{64}", output_reference):
                            raise ValueError("Choose a new portable ZIP destination in the native save dialog.")
                    elif output_reference is not None:
                        raise ValueError("Choose a supported native export operation.")
                    if request.get("operation") in {"inspect-storage", "inspect-cloud"} and set(request) != {"operation"}:
                        raise ValueError("Inspect without selecting a change.")
                    if request.get("operation") in {COMBINED_BACKUP, "portable-create"} and (
                            set(request) - {"operation", "reference", "outputReference"} or not isinstance(request.get("reference"), str)):
                        raise ValueError("Review the displayed installation. Choose a new ZIP path privately in the terminal.")
                    request = retention_request(request, self.server.popup)
                    update_recovery_request(request, self.server.popup)
                    if request.get("operation") in ("assign-servers", "windows-startup", "system-startup") and set(request) != {"operation", "reference", "assignments"}:
                        raise ValueError("Review only changed server assignments.")
                    vendor = request.get("modelVendor")
                    if vendor == "windows-lmstudio" and "WSL2" not in self.server.platform:
                        raise ValueError("Review Windows model pairing from the managed Ubuntu WSL2 distribution.")
                    if request.get("operation", "install") == "install":
                        if set(request) - {"operation"}:
                            raise ValueError("Review setup without supplying private evidence.")
                        plan = setup_plan(self.server, nonce, setup_decision(self.server, inventory.managed_installation()))
                    else:
                        source = request.get("source")
                        operation = request.get("operation")
                        selected = None
                        if self.server.desktop_tls is not None and source:
                            selected = self.server.reviewed_native_input(source, operation, "portable-zip")
                            if (self.server.desktop_tls is not None and operation in {"portable-inspect", "portable-restore"}
                                    and not source and not request.get("backup")):
                                raise ValueError("Choose the original portable ZIP with the native file picker.")
                        with ExitStack() as inputs:
                            stream = inputs.enter_context(selected.open()) if selected else None
                            plan = managed_plan(self.server.workspace.state, nonce, operation,
                                                request.get("reference"), request.get("environment"), request.get("profiles"),
                                                request.get("profile"), request.get("keys"), request.get("backup"),
                                                model=request.get("model"), generation=request.get("generation"),
                                                model_vendor=vendor, mode=request.get("removalMode"), choice=request.get("choice"),
                                                assignments=request.get("assignments"), agent=request.get("agent"), source=source,
                                                destination_reference=request.get("destinationReference"), selected_source=stream,
                                                output_reference=output_reference,
                                                native_backup=self.server.desktop_tls is not None and operation in {"portable-inspect", "portable-restore"})
                elif kind == "docker":
                    plan = {**docker_plan(), "nonce": nonce}
                else:
                    requested = request.get("kind")
                    if not isinstance(requested, str):
                        raise ValueError("Choose a prerequisite.")
                    plan = {**prerequisite_plan(requested), "nonce": nonce}
                code = code_for(plan)
                if plan.get("nativeSource"):
                    selected.review = code
                self.server.plans.clear()
                self.server.plans[kind] = (code, plan)
                self.server.managed_deadline = review_deadline(plan)
                self.reply(200, {"code": code, **plan, **(
                    {"nativeKeyRequired": not self.server.has_default_backup_key(plan)} if plan.get("nativeBackup") else {})})
            elif self.path in ("/api/managed/apply", "/api/docker/apply", "/api/prerequisite/apply"):
                kind = self.path.split("/")[2]
                approved = self.server.plans.get(kind)
                if approved is None or request.get("code") != approved[0]:
                    raise ValueError("Review this plan before confirming.")
                if kind == "managed" or self.server.desktop_tls is not None:
                    self.check_managed_review()
                code, plan = approved
                if kind == "managed" and plan.get("operation") in {"remove-managed", "resume-removal"} and plan.get("removalMode") != "keep":
                    self.server.plans.pop(kind)
                    raise ValueError("Uninstall keeps the managed data. Use Storage & Backups to review deletion separately.")
                if kind == "managed" and plan.get("operation") in {"backup", "cloud-add-openrouter"}:
                    self.server.plans.pop(kind)
                    raise ValueError("This action has retired. Use the current Managed Hermes and Storage & Backups controls.")
                if kind == "managed" and plan.get("approval", {}).get("authentication") == "disabled":
                    raise ValueError("This approval is retired. Rescan and review authenticated LM Studio access.")
                if kind == "managed" and plan.get("operation") in {"restore", "migrate-storage", "migrate-image"}:
                    self.server.plans.pop(kind)
                    raise ValueError("This maintenance operation has retired. Use Storage & Backups to review a portable restore.")
                del self.server.plans[kind]
                selected = None
                selected_key_reference = None
                selected_key = None
                if plan.get("nativeSource"):
                    selected = self.server.reviewed_native_input(plan["source"], plan["operation"], "portable-zip")
                    if selected.review != code:
                        raise ValueError("Choose and review the exact portable ZIP again.")
                if plan.get("nativeBackup"):
                    for reference, (_, item) in self.server.native_inputs.items():
                        if item.consumer == "backup-key" and item.review == code and item.expires > time.monotonic():
                            selected_key_reference, selected_key = reference, item
                            break
                    if not selected_key and not self.server.has_default_backup_key(plan):
                        raise ValueError("Choose the original backup key before confirming the reviewed ZIP.")

                def recheck():
                    if plan.get("setup"):
                        return setup_plan(self.server, plan["nonce"], setup_decision(self.server, inventory.managed_installation()))
                    if selected_key:
                        if selected_key.expires <= time.monotonic():
                            raise ValueError("The backup key selection expired. Choose it again.")
                        with selected_key.open() as key_file:
                            native_input.reviewed_key(key_file, plan["backupReview"]["summary"]["keyId"], selected_key.proof)
                    if selected:
                        if selected.expires <= time.monotonic():
                            raise ValueError("The portable ZIP review expired. Choose the backup again.")
                        with selected.open() as stream:
                            return current_plan(self.server.workspace.state, plan, stream)
                    return current_plan(self.server.workspace.state, plan)

                current = recheck()
                if current != plan:
                    raise ValueError(plan_change(plan, current))
                terminal = privileged_terminal(self.server)
                state = self.server.workspace.state
                record = state / f"privilege-{code}.json"
                exported = None
                if plan.get("outputReference"):
                    if self.server.native_export:
                        raise ValueError("Finish saving the pending portable ZIP before starting another export.")
                    exported = native_output.PortableExport.stage(plan["outputReference"], record, state, int(plan.get("outputSize", "0")))
                write_record(record, {"status": "pending", "plan": plan})
                if self.server.desktop_tls is not None:
                    reserved = reserve_native_terminal(self.server, plan, record, kind, 1, self.server.managed_deadline)
                    if selected:
                        self.server.consume_native_input(plan["source"])
                    if selected_key_reference:
                        self.server.consume_native_input(selected_key_reference)
                    if exported:
                        self.server.native_export = exported
                    worker = threading.Thread(target=dispatch_native_terminal,
                                              args=(self.server, reserved, record, plan, terminal, recheck, selected, selected_key, exported))
                    self.server.vendor_job = (worker, record)
                    worker.start()
                    managed_started = True
                    self.reply(202, {"status": "pending", "terminal": "window", "family": kind,
                                     "operation": plan.get("operation"), "needsOwner": True})
                    return
                try:
                    inspect = kind == "managed" and plan.get("operation") == "inspect-recovery"
                    self.server.open_recovery_details(record, code if inspect else None)
                    process = subprocess.Popen(lifecycle_command(self.server, state, code, terminal))
                except OSError:
                    self.server.open_recovery_details(None)
                    raise ValueError("Could not launch xterm. Test xterm from your Ubuntu desktop terminal. "
                                     "On WSL2 check WSLg, then review a new plan.") from None
                managed_started = kind == "managed"
                if managed_started and plan.get("operation") in {COMBINED_BACKUP, "portable-create"} and plan.get("retained"):
                    self.server.retained_backup_overview = (record, popup_overview(self.server))
                else:
                    self.server.retained_backup_overview = None
                self.server.popup = (process, record)
                display = {"terminal": "window",
                           "family": kind, "operation": plan.get("operation")}
                self.server.popup_display = (record, display)
                self.reply(202, {"status": "pending", **display})
            else:
                self.reply(404, {"error": "Unknown request. Rescan from the installed HCM window."})
        except (ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
            # A managed apply 409 guarantees no launch. Never convert a lost acknowledgement to refusal.
            if managed_started:
                raise
            message = operation_error(error)
            self.reply(409, {"error": message})
        finally:
            self.server.lock.release()


def offers_hcm(installed, release):
    current = installed.removesuffix("-dev")
    return (versions.comparison("hermes", current, release) == "Newer version available"
            or (installed.endswith("-dev") and current == release))


def platform(require_display=True):
    if os.getuid() == 0:
        raise ValueError("Launch as your regular user. Restart HCM without sudo.")
    release = dict(line.split("=", 1) for line in Path("/etc/os-release").read_text().splitlines() if "=" in line)
    version = tuple(int(x) for x in release["VERSION_ID"].strip('"').split("."))
    if release.get("ID", "").strip('"') != "ubuntu" or version < (24, 4):
        raise ValueError("Ubuntu 24.04 or later is required. Check your version with lsb_release -ds and use a supported Ubuntu installation.")
    kernel = os.uname().release.lower()
    if "microsoft" in kernel and "wsl2" not in kernel:
        raise ValueError("WSL2 is required. In Windows PowerShell, run wsl --list --verbose. Back up any WSL1 distribution before converting it with wsl --set-version <distribution> 2.")
    if require_display and not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise ValueError("A graphical session is required. Start HCM from your Ubuntu desktop terminal, not a text-only console.")
    if require_display and "wsl2" in kernel and not Path("/mnt/wslg").is_dir():
        raise ValueError("WSLg is required. Save all WSL work. In Windows PowerShell run wsl --update and then wsl --shutdown. Reopen Ubuntu.")
    return "WSL2 Ubuntu" if "wsl2" in kernel else "Native Ubuntu"


def stop_with_window(server):
    """On parent EOF, stop admission and let already-started native work settle."""
    def wait():
        try:
            while os.read(0, 4096):
                pass
        except OSError:
            pass
        if server.desktop_tls is not None:
            with server.native_admission:
                server.native_stopping = True
                server.native_admission.notify_all()
                server.terminal_attention.stop()
            while True:
                with server.native_admission:
                    active = server.native_connections
                with server.lock:
                    worker = server.vendor_job
                    popup = server.popup
                    busy = (worker and worker[0].is_alive()) or (popup and popup[0].poll() is None)
                if not active and not busy:
                    break
                time.sleep(0.1)
        server.shutdown()

    threading.Thread(target=wait, daemon=True).start()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", action="store_true", help="Write a sanitized diagnostic report under report/.")
    parser.add_argument("--desktop", choices=("cloud", "local"), help="Launch the selected contained Hermes Desktop client.")
    parser.add_argument("--desktop-app", type=Path, help="Local copy of the official Hermes Agent Desktop AppImage.")
    parser.add_argument("--desktop-action-reference", help="Reviewed action reference for an explicit Desktop launch.")
    parser.add_argument("--desktop-switch-reference", help="Confirmed reference for stopping the active role.")
    args = parser.parse_args()
    try:
        if not (args.report or args.desktop):
            raise ValueError("Open HCM from the installed desktop application menu.")
        label = platform(require_display=bool(args.desktop))
        home = Path.home()
        state = Path(os.environ.get("XDG_STATE_HOME") or home / ".local/state") / "hermes-config-manager"
        private_directory(state)
        if args.desktop:
            if args.report:
                raise ValueError("Choose Desktop or the diagnostic report.")
            from hcm.desktop_client import launch
            action = {key: value for key, value in (("actionReference", args.desktop_action_reference),
                                                    ("switchReference", args.desktop_switch_reference)) if value}
            return launch(state, args.desktop, args.desktop_app, action=action)
        if args.report:
            directory = Path(__file__).resolve().parent.parent / "report"
            private_directory(directory)
            target = directory / "diagnostics.json"
            write_record(target, diagnostic_report(state, label))
            print(target)
            return 0
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, KeyError) as error:
        print(error, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
