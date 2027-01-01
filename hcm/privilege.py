"""Closed privileged action list and terminal-only execution."""
import argparse
import fcntl
from contextlib import ExitStack, contextmanager
import hashlib
import hmac
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import select
import signal
import shutil
import socket
import stat
import struct
import subprocess
import sys
import tempfile
import time

from hcm import backup_envelope, native_input, protected_engine
from hcm.workspace import private_directory

UPDATE_CLEANUP_EXIT = 45
SUDO = "/usr/bin/sudo"
STARTUP_NOTICE = ("Provider startup entries and Ollama cloud settings stay in place. Servers may run while HCM is closed. "
                  "To turn startup off first, open Local Hermes → Configure model servers → Provider startup.")
UNINSTALL_OPERATIONS = {"remove-managed", "resume-removal"}
DESKTOP_RETIREMENT_WARNING = "Preserve the unverified Desktop receipt and cached AppImages in the private package directory."
UNCHANGED_REMOVALS = {"removal-unstarted", "removal-changed", "removal-blocked", "removal-holder", "storage-full", "setup-busy"}
PROVIDER_OPERATIONS = {"cloud-provider", "cloud-provider-online",
                       "cloud-select-default", "cloud-settings-recover", "cloud-approve-servers", "cloud-withdraw-servers"}
INSTALLED_MUTATIONS = (PROVIDER_OPERATIONS - {"cloud-settings-recover"}) | {
    "credentials", "dispatch", "helper-pair", "helper-unpair", "recheck", "recover-writer",
    "remove-managed", "remove-profile",
}
COMBINED_BACKUP = "portable-create-export"
APT = "/usr/bin/apt-get"
DPKG = "/usr/bin/dpkg-query"
DOCKER_REMOVAL_RETIRED = "HCM no longer removes or replaces Docker. Reload HCM and rescan Docker in Components."
DEFAULTS = (
    "env_reset, mail_badpass, secure_path=/usr/local/sbin\\:/usr/local/bin"
    "\\:/usr/sbin\\:/usr/bin\\:/sbin\\:/bin\\:/snap/bin, use_pty"
)
ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"}
CLASSIC_PASSWORD_REQUIRED = "sudo: a password is required"
RUST_0213_PASSWORD_REQUIRED = "sudo: interactive authentication is required"
UNATTENDED_TERMINALS = {"portable-recover", "repair-service", "recover-transaction"}


class PasswordlessPolicy(ValueError):
    """A sudo invocation succeeded immediately after clearing the ticket."""


def sync_record_directory(path):
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def write_record(path, value, *, durable=False):
    staged = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as output:
            staged = Path(output.name)
            json.dump(value, output, sort_keys=True)
            output.flush()
            os.fsync(output.fileno())
        os.replace(staged, path)
        staged = None
        if durable:
            sync_record_directory(path.parent)
    finally:
        if staged is not None:
            staged.unlink(missing_ok=True)


def progress(record, message, done=None, total=None):
    if record is None:
        return
    value = {"status": "pending", "message": message}
    if done is not None:
        value.update(bytesDone=done, bytesTotal=total)
    try:
        write_record(record, value)
    except OSError:
        # Telemetry must never interfere with installation or rollback.
        pass


def transfer_progress(record, message, total=None):
    next_update = 0

    def report(done):
        nonlocal next_update
        now = time.monotonic()
        if now >= next_update or done == total:
            progress(record, message, done, total)
            next_update = now + 1

    report(0)
    return report


def code_for(plan):
    return hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()


def recovery_details_address(code):
    return "\0hcm-restore-" + code


def send_recovery_names(recovery, code):
    # The private terminal record can outlive the page. Send names only to the live session.
    names = [issue.pop("file", None) for issue in recovery.get("restoreIssues", [])]
    if any(names):
        with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
            client.settimeout(1)
            try:
                client.connect(recovery_details_address(code))
                _, owner, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                if owner == os.getuid():
                    client.send(json.dumps(names).encode())
            except OSError:
                pass  # The page can still display counts if it closed during inspection.


def with_sudo(actions, effect):
    policy = [[SUDO, "--version"], [SUDO, "-k"], [SUDO, "-n", "true"]]
    policy.extend([[SUDO, "-n", "-l", "--", *action] for action in actions])
    policy.extend([[SUDO, "-v"], [SUDO, "-n", "-ll"]])
    return {"actions": actions, "diagnostics": policy,
            "argv": [[SUDO, "-n", "--", *action] for action in actions] + [[SUDO, "-k"]], "effect": effect}


def docker_plan():
    from hcm.discovery import docker_absence, docker_evidence

    evidence = docker_evidence()
    if docker_absence(evidence) != "absent":
        raise ValueError("Clean Docker absence could not be verified. Check Docker package, Snap and integration status in Components, then rescan.")
    result = with_sudo([[APT, "install", "-y", "--no-remove", "docker.io"]],
                       "Install Ubuntu’s docker.io package. Group membership and engine checks are separate.")
    return {**result, "kind": "docker"}


PREREQUISITES = {"bubblewrap": "bubblewrap", "xephyr": "xserver-xephyr", "nftables": "nftables"}


def prerequisite_plan(kind):
    if kind not in PREREQUISITES:
        raise ValueError("Choose a supported managed prerequisite.")
    name = PREREQUISITES[kind]
    result = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", name], capture=True)
    if result.returncode == 0 and result.stdout == "installed":
        raise ValueError(f"{name} is already installed. Rescan prerequisites instead of reinstalling it.")
    return {**with_sudo([[APT, "install", "-y", "--no-remove", name]], f"Install the {name} package."),
            "kind": kind, "target": name}


def plan_change(plan, current):
    return "Target state changed. Review a new plan."


def current_plan(state, plan, selected_source=None):
    if plan.get("kind") == "managed":
        if plan.get("nativeSource") and selected_source is None:
            raise ValueError("Choose and review the portable ZIP in the active desktop session.")
        current = managed_plan(state, plan.get("nonce"), plan.get("operation", "install"), plan.get("reference"),
                            plan.get("environment"), plan.get("profiles"), plan.get("profile"), plan.get("keys"),
                            plan.get("backup"), model=plan.get("model"), generation=plan.get("generation"),
                            model_vendor=plan.get("modelVendor"), mode=plan.get("removalMode"), choice=plan.get("choice"),
                            assignments=plan.get("assignments"), review_until=plan.get("reviewUntil"),
                            setup=plan.get("setup"), agent=plan.get("agent"), source=plan.get("source"),
                            destination_reference=plan.get("destinationReference"), selected_source=selected_source,
                            output_reference=plan.get("outputReference"), native_backup=plan.get("nativeBackup", False))
        return current
    if plan.get("kind") == "docker":
        return {**docker_plan(), "nonce": plan.get("nonce")}
    if plan.get("kind") in PREREQUISITES:
        return {**prerequisite_plan(plan["kind"]), "nonce": plan.get("nonce")}

    raise ValueError("Unknown privileged operation. Refresh HCM and request a new preview.")


def system_startup_status(state, name):
    import secrets
    from hcm.managed_files import FileClient
    from hcm.managed_service import SYSTEM_PROVIDERS, service_version

    if name not in SYSTEM_PROVIDERS or service_version() != "current":
        raise ValueError("Review this service with the current installed manager.")
    with FileClient(state).request("GET", "/provider-startup?store=safe&path=" + name, secrets.token_urlsafe(32)) as response:
        row = json.load(response) if response.status == 200 else {}
    if (row.get("unit") != name or type(row.get("enabled")) is not bool
            or not re.fullmatch(r"hcm-[a-f0-9]{16}", str(row.get("server")))
            or not re.fullmatch(r"[a-f0-9]{64}", str(row.get("reference")))
            or row.get("mode") not in ("serve", "router", "single")
            or row.get("product") not in ("Ollama", "llama.cpp")
            or type(row.get("port")) is not int or not 0 < row["port"] < 65536
            or not re.fullmatch("/usr/(local/)?bin/" + re.escape(name.removesuffix(".service")), str(row.get("program")))):
        raise ValueError("Check the installed provider service and its startup dependencies.")
    return row


def owned_windows_startups(state):
    import secrets
    from hcm.managed_files import FileClient
    from hcm.managed_service import service_version

    if service_version() != "current":
        raise ValueError("Update the installed service before inspecting sign-in.")
    with FileClient(state).request("GET", "/provider-startup?store=safe&path=", secrets.token_urlsafe(32)) as response:
        rows = json.load(response)["owned"] if response.status == 200 else []
    return {item["key"] for item in rows if re.fullmatch("hcm-[a-f0-9]{16}", item["key"])}


def windows_startup_status(state, key):
    import secrets
    from hcm.managed_files import FileClient
    from hcm.managed_service import service_version

    if not isinstance(key, str) or not re.fullmatch("hcm-[0-9a-f]{16}", key) or service_version() != "current":
        raise ValueError("Review the selected Windows server with the current installed service.")
    with FileClient(state).request("GET", "/provider-startup?store=safe&path=" + key, secrets.token_urlsafe(32)) as response:
        row = json.load(response) if response.status == 200 else {}
    if (row.get("server") != key or type(row.get("enabled")) is not bool
            or row.get("product") not in ("Ollama", "llama.cpp") or row.get("mode") not in ("serve", "single", "router")
            or type(row.get("port")) is not int or not 0 < row["port"] < 65536
            or not isinstance(row.get("reference"), str) or not re.fullmatch("[0-9a-f]{64}", row["reference"])):
        raise ValueError("Check the paired window, installed program and Windows startup settings.")
    return row


def provider_startup_plan(state, nonce, reference, changes, deadline, operation):
    from hcm.managed_service import CODE

    if not isinstance(changes, dict) or len(changes) != 1:
        raise ValueError("Choose one server for startup.")
    key, enable = next(iter(changes.items()))
    system = operation == "system-startup"
    row = system_startup_status(state, key) if system else windows_startup_status(state, key)
    if deadline is None:
        deadline = int(time.monotonic()) + 180
    if (type(enable) is not bool or enable == row["enabled"] or reference != row["reference"]
            or type(deadline) is not int or not time.monotonic() < deadline <= time.monotonic()+180):
        raise ValueError("Review the current provider startup setting.")
    action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference,
              "--assignments", json.dumps(changes, separators=(",", ":")), "--review-until", str(deadline)]
    if system:
        target = f"Ubuntu {row['product']} on port {row['port']}"
        event = " at Ubuntu boot or WSL distribution start."
    else:
        target = f"Windows {row['product']} on port {row['port']}"
        event = " at sign-in. Confirm in the paired Windows window."
    effect = ("Enable " if enable else "Disable ") + target + event
    warnings = ["Running servers and assignments stay unchanged. Enabled servers can run while HCM is closed."]
    if enable and row["mode"] == "single":
        warnings.append("This model normally loads at startup and occupies memory until the server stops.")
    return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
            "nonce": nonce, "reference": reference, "assignments": changes, "reviewUntil": deadline,
            "target": target, "settings": [effect], "warnings": warnings}


def server_assignment_plan(state, nonce, reference, changes, deadline):
    from hcm.managed_files import FileClient
    from hcm.managed_service import CODE, service_version
    import secrets

    if (not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
            or not isinstance(changes, dict) or not changes
            or any(not isinstance(key, str) or not re.fullmatch("hcm-[0-9a-f]{16}", key)
                   or role not in ("local", "cloud", "neither") for key, role in changes.items())
            or service_version() != "current"):
        raise ValueError("Rescan with the current service and choose Local or Neither for LM Studio.")
    if deadline is None:
        deadline = int(time.monotonic()) + 600
    if type(deadline) is not int or not time.monotonic() < deadline <= time.monotonic() + 600:
        raise ValueError("The server review expired. Rescan and choose the assignments again.")
    with FileClient(state).request("GET", "/status?store=safe&path=", secrets.token_urlsafe(32)) as response:
        status = json.load(response) if response.status == 200 else {}
    roles = status.get("environments", [])
    stop = status.get("serverStop")
    active = [row["environment"] for row in roles if row["running"] is True]
    if (reference != status.get("serverReview") or status.get("incident") or len(roles) != 2
            or {row["environment"] for row in roles} != {"local", "cloud"}
            or any(type(row["running"]) is not bool or row.get("paused") for row in roles)
            or (stop is None and active) or stop is not None and (
                not isinstance(stop, dict) or active != [stop.get("role")]
                or type(stop.get("workers")) is not int or stop["workers"] < 0)):
        raise ValueError("Refresh the server list and review the current sessions before changing access.")
    rows = {row["id"]: row for row in status["localServers"]}
    settings, waiting = [], []
    for key, role in sorted(changes.items()):
        row = rows.get(key)
        if (not row or (row["role"] == role and not row.get("restarted"))
                or role != "neither" and not row["listening"]):
            raise ValueError("A server is unavailable or already assigned. Rescan and review changed rows only.")
        product = row.get("product", "LM Studio")
        if product not in ("LM Studio", "Ollama", "llama.cpp") or product == "LM Studio" and role == "cloud":
            raise ValueError("LM Studio is available only to Local Hermes.")
        previous = "Pending restart" if row.get("pending") else row["role"].title()
        host = "Windows" if row.get("windows") else "Ubuntu"
        settings.append(f"{product} on {host} · http://127.0.0.1:{row['port']}/v1 · {previous} → {role.title()}")
        if product != "LM Studio" and role != "neither" and not (row.get("restarted") and row["role"] == role):
            waiting.append(key)
            if product == "Ollama" and role == "local":
                settings.append("If cloud is enabled, approving Local disables it for all clients of this account. The setting stays after withdrawal.")
    ports = [row["port"] for key, row in rows.items() if changes.get(key, row["role"]) != "neither"]
    if len(ports) != len(set(ports)):
        raise ValueError("Two servers would share a port. Choose different ports in the servers and rescan.")
    if waiting:
        if any(key not in waiting and role != "neither" for key, role in changes.items()):
            raise ValueError("Review restarts separately from new access.")
        settings.append("Access stays closed. Restart the listed servers and workers, then rescan to finish the review.")
    action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "assign-servers", reference,
              "--assignments", json.dumps(changes, sort_keys=True, separators=(",", ":")), "--review-until", str(deadline)]
    if stop:
        settings.append(f"Stop {stop['role'].title()} Hermes, its sessions and {stop['workers']} active Kanban tasks.")
    return {**with_sudo([action], "Change access to the selected servers. Both gateways will be stopped."),
            "kind": "managed", "operation": "assign-servers", "nonce": nonce, "reference": reference,
            "assignments": changes, "reviewUntil": deadline, "awaitRestart": bool(waiting), "target": "Local Hermes", "settings": settings,
            "warnings": ["File access pauses while the protected service restarts. Review affected choices in Hermes.",
                         "Approval covers all eligible models, including later additions. Enter credentials only in the terminal."]}


def backup_version_args(state):
    from hcm import desktop_client

    args = ["--hcm-version", (Path(__file__).resolve().parents[1] / "VERSION").read_text().strip()]
    desktop = desktop_client.installed_version(state)
    return [*args, "--desktop-version", desktop] if desktop else args


def backup_creation_plan(state, nonce, operation, reference, deadline):
    import secrets
    from hcm.inventory import managed_installation
    from hcm.managed_files import FileClient
    from hcm.managed_service import UNIT_PATH, service_version

    if deadline is None:
        deadline = int(time.monotonic()) + 600
    if type(deadline) is not int or not time.monotonic() < deadline <= time.monotonic() + 600:
        raise ValueError("The backup review expired. Check the current installation and start again.")
    if not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference):
        raise ValueError("Review the current installation or kept data before backing up.")
    entry = Path(__file__).resolve().with_name("managed_service.py")
    action = ["/usr/bin/python3", "-I", str(entry), operation, "--reference", reference,
              "--review-until", str(deadline), *backup_version_args(state)]
    backup = "Create and export an encrypted backup" if operation == COMBINED_BACKUP else "Create an encrypted backup"
    roles = []
    retained = retained_status(state) == "retained"
    if retained:
        if os.path.lexists(UNIT_PATH) or managed_installation() not in {"Missing", "Incomplete"}:
            raise ValueError("Review recovery, then review the backup for the current installation.")
        effect = backup + " from retained data."
    else:
        refusal = "Use Check again in System status and review current Cloud and Local sessions before backing up."
        if managed_installation() != "Installed" or service_version() != "current":
            raise ValueError(refusal)
        with FileClient(state).request("GET", "/status?store=safe&path=", secrets.token_urlsafe(32)) as response:
            status = json.load(response) if response.status == 200 else {}
        impact = status.get("backupStop") or {}
        binding = impact.get("binding")
        if (status.get("incident") or reference != (status.get("uninstall") or {}).get("reference")
                or not isinstance(binding, str) or not re.fullmatch(r"[0-9a-f]{64}", binding)):
            raise ValueError(refusal)
        roles = impact["roles"]
        action += ["--stop-binding", binding]
        effect = backup + " after stopping managed sessions and Library copying. Both gateways stay stopped."
    warning = ("An encrypted copy goes to a new file you choose in the terminal." if operation == COMBINED_BACKUP else
               "Encrypted backup. Keep the backup key file separate from your backups.")
    return {**with_sudo([action], effect), "kind": "managed", "operation": operation, "nonce": nonce, "retained": retained,
            "reference": reference, "reviewUntil": deadline, "target": "Portable backup", "stopImpact": roles,
            "settings": ["Back up both homes, Library and Safe. The protected backup stays."],
            "warnings": [warning]}


def open_external_backup(source):
    path = Path(source)
    if not path.is_absolute() or path.suffix.lower() != ".zip":
        raise ValueError("Choose an ordinary ZIP backup from an absolute path.")
    stream = os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb")
    if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
        stream.close()
        raise ValueError("Choose an ordinary ZIP backup.")
    return stream


def managed_plan(state, nonce, operation="install", reference=None, environment=None, profiles=None,
                 profile=None, keys=None, backup=None, *, model=None, generation=None, model_vendor=None, mode=None, choice=None,
                 assignments=None, review_until=None, setup=None, agent=None, source=None, destination_reference=None,
                 selected_source=None, output_reference=None, native_backup=False):
    if source is not None and (operation not in {"portable-inspect", "portable-restore"} or backup is not None
                               or not isinstance(source, str) or not 0 < len(source) <= 4096):
        raise ValueError("Choose a single external ZIP backup.")
    if selected_source is not None and (not isinstance(source, str) or not re.fullmatch(r"[a-f0-9]{64}", source)):
        raise ValueError("Choose a portable ZIP in the native desktop picker.")
    if output_reference is not None and (operation not in {"portable-export", COMBINED_BACKUP} or
                                         not isinstance(output_reference, str) or not re.fullmatch(r"[a-f0-9]{64}", output_reference)):
        raise ValueError("Choose the private output destination in HCM.")
    if destination_reference is not None and (operation != "portable-restore" or reference is not None
            or not isinstance(destination_reference, str) or not re.fullmatch(r"(?:backups-only:)?[a-f0-9]{64}", destination_reference)):
        raise ValueError("Review the destination again before restoring.")
    from hcm.managed_service import AGENT_OPERATIONS, CODE, MODULES, service_version

    if operation in INSTALLED_MUTATIONS and os.path.lexists(CODE) and service_version() != "current":
        from hcm.managed_files import FileClient, FileServiceUnavailable, OlderFileService

        try:
            with FileClient(state).request("GET", "/format?store=safe&path=", secrets.token_urlsafe(32)):
                pass
        except OlderFileService as error:
            raise ValueError(str(error)) from None
        except FileServiceUnavailable:
            pass
        raise ValueError("Review the protected service update before using this command.")

    if operation in AGENT_OPERATIONS or operation == "agent-recover":
        from hcm import agent_release, versions
        from hcm.managed_files import FileClient

        if (not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{64}", reference)
                or any(item is not None for item in (environment, profiles, profile, keys, backup,
                                                     model, generation, model_vendor, mode, choice, assignments, setup))
                or agent is not None and operation != "agent-upgrade"):
            raise ValueError("Review the exact Agent version or interrupted operation in Managed Hermes.")
        entry = (Path(__file__).resolve().with_name("managed_service.py") if operation == "agent-recover"
                 else CODE / "hcm/managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, "--reference", reference]
        if operation == "agent-recover":
            return {**with_sudo([action], "Verify the completed switch or return to the recorded prior Agent."),
                    "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                    "target": "Agent recovery", "settings": ["Both gateways stay stopped."], "warnings": []}
        if service_version() != "current":
            raise ValueError("Update the protected service and rescan Managed Hermes before changing the runtime.")
        if review_until is None:
            review_until = int(time.monotonic()) + 600
        if type(review_until) is not int or not time.monotonic() < review_until <= time.monotonic() + 600:
            raise ValueError("The Agent review expired. Rescan Managed Hermes and review again.")
        with FileClient(state).request("GET", "/status?store=safe&path=", secrets.token_urlsafe(32)) as response:
            evidence = json.load(response) if response.status == 200 else {}
        switch = evidence.get("agentSwitch") or {}
        if reference != switch.get("reference") or evidence.get("incident"):
            raise ValueError("The protected Agent state changed. Check System status and review again.")
        if operation == "agent-upgrade":
            agent = agent_release.identity(agent)
            target = agent["version"]
            if versions.comparison("hermes", switch.get("version"), target) != "Newer version available":
                raise ValueError("Check the current Agent release and review a verified newer version.")
            action.extend(("--agent", json.dumps(agent, sort_keys=True)))
        else:
            target = switch.get("previousVersion")
            if not target:
                raise ValueError("A verified predecessor is unavailable. Check Agent versions in Managed Hermes and review protected backups in Storage & Backups.")
        action.extend(("--review-until", str(review_until)))
        return {**with_sudo([action], "Stop both gateways and Library publication. Switch Agent versions and keep your current data."),
                "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                "target": "Agent " + target, "agent": agent, "reviewUntil": review_until,
                "settings": ["Installed Agent " + switch["version"], "Reviewed Agent " + target, "Cloud and Local stay stopped."],
                "warnings": ["The selected Agent may be unable to open newer work. Save a backup before changing versions."]}

    clean_restore = operation == "portable-restore" and reference is None and destination_reference is None
    if agent is not None and not clean_restore:
        raise ValueError("A reviewed release applies to an Agent upgrade.")

    if generation is not None or operation == "local-generation":
        raise ValueError("Choose generation settings in Hermes. HCM no longer writes Local overrides.")

    if operation in {COMBINED_BACKUP, "portable-create"}:
        if any(x is not None for x in (environment, profiles, profile, keys, backup, model, model_vendor, mode, choice,
                                       assignments, setup)):
            raise ValueError("Review the current installation. Choose the destination privately in the terminal.")
        plan = backup_creation_plan(state, nonce, operation, reference, review_until)
        if output_reference:
            plan.update(outputReference=output_reference,
                        warnings=["An encrypted copy goes to the new destination selected in HCM."])
        return plan

    if operation in {"assign-servers", "windows-startup", "system-startup"}:
        if any(x is not None for x in (environment, profiles, profile, keys, backup, model, generation, model_vendor, mode, choice)):
            raise ValueError("Review only server assignments in this operation.")
        if operation != "assign-servers":
            return provider_startup_plan(state, nonce, reference, assignments, review_until, operation)
        return server_assignment_plan(state, nonce, reference, assignments, review_until)
    if assignments is not None or review_until is not None:
        raise ValueError("Use the server assignment review.")
    if operation in {"model-bind", "model-reconnect", "model-connect"} or model_vendor is not None or model is not None:
        raise ValueError("Review supported Local server assignments. Single-model approvals are retired.")

    from hcm.managed_service import DELETE_TARGETS, PURGES
    if operation == "install-after-purge":
        if any(x is not None for x in (mode, reference, choice, environment, profiles, keys, profile, backup, model, model_vendor, setup)):
            raise ValueError("Review fresh setup without supplying recovery evidence.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation, str(state)]
        return {**with_sudo([args], "Verify prior deletion, then install with empty homes and stores. Existing backups stay."),
                "kind": "managed", "operation": operation, "nonce": nonce, "target": "Managed Hermes",
                "warnings": ["Setup stops if protected records do not verify completed deletion."], "settings": []}
    if operation in DELETE_TARGETS:
        from hcm.desktop_client import desktop_removal_target
        if (any(x is not None for x in (mode, choice, environment, profiles, keys, profile))
                or not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference)
                or (operation == "delete-backup") != (backup is not None)
                or backup is not None and (not isinstance(backup, str) or not re.fullmatch("[0-9a-f]{32}", backup))):
            raise ValueError("Open Check storage or Review recovery and select the exact deletion to approve.")
        if operation in PURGES and (desktop_removal_target(state) or retained_status(state) == "removing"):
            raise ValueError("Complete managed Desktop removal first.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation, "--reference", reference]
        if backup:
            args.extend(["--backup", backup])
        target = DELETE_TARGETS[operation]
        scope = {"delete-backup": "the selected backup", "delete-all": "all managed data and protected backups"}
        return {**with_sudo([args], f"Permanently delete {scope.get(operation, target.lower())}."),
                "kind": "managed", "operation": operation, "backup": backup, "nonce": nonce, "reference": reference,
                "target": target, "settings": [],
                "warnings": ["Permanent deletion. No backup is made. External copies remain."]}

    if operation in {"portable-inspect", "portable-restore", "portable-recover"}:
        if native_backup and (operation == "portable-recover" or not backup and selected_source is None):
            raise ValueError("Choose a saved backup or the original ZIP in HCM.")
        if operation == "portable-restore" and not any((reference, destination_reference, agent)):
            raise ValueError("Review the restore destination before requesting administrator access.")
        if (any(x is not None for x in (mode, environment, profiles, keys, profile))
                or choice is not None and (operation != "portable-recover" or choice != "keep")
                or reference is not None and (operation == "portable-inspect" or not isinstance(reference, str)
                                              or not re.fullmatch(r"[a-f0-9]{64}", reference))
                or operation == "portable-recover" and reference is None
                or backup is not None and (operation == "portable-recover" or not isinstance(backup, str)
                                           or not re.fullmatch("[a-f0-9]{32}", backup))):
            raise ValueError("Choose a saved backup or select an external ZIP.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation, str(state)]
        if reference:
            args.extend(["--reference", reference])
        if destination_reference:
            args.extend(["--destination-reference", destination_reference])
        if agent is not None:
            from hcm import agent_release

            agent = agent_release.identity(agent)
            args.extend(["--agent", json.dumps(agent, sort_keys=True)])
        if choice:
            args.extend(["--choice", choice])
        review = None
        if backup:
            args.extend(["--backup", backup])
            review = backup_envelope.summary_record(state, backup)
        elif selected_source is not None:
            review = native_input.portable_review(selected_source)
        elif source:
            with open_external_backup(source) as stream:
                review = native_input.portable_review(stream)
        elif operation == "portable-restore":
            raise ValueError("Choose the ZIP and review its summary before restoring.")
        if review:
            from hcm.managed_guard import reference as summary_reference

            args.extend(["--archive-digest", review["digest"], "--summary-reference", summary_reference(review["summary"]),
                         "--key-selection", nonce])
        installing = agent is not None or (destination_reference or "").startswith("backups-only:")
        effect = {"portable-inspect": "Check the selected portable ZIP without replacing any data.",
                  "portable-restore": ("Continue the interrupted restore using the same ZIP." if reference else
                                       "Install managed Hermes and restore the selected backup." if installing else
                                       "Replace both homes and stores with the selected backup."),
                  "portable-recover": ("Keep the restored files as shown and finish cleanup." if choice == "keep" else
                                       "Recover the reviewed interrupted restore.")}[operation]
        runtime = {
            "portable-inspect": "Check contents with the destination Agent before restoring.",
            "portable-restore": "Use the reviewed Agent release." if agent is not None else "Use the recorded Agent for this restore.",
            "portable-recover": "Resume with the Agent recorded for this restore.",
        }[operation]
        return {**with_sudo([args], effect), "kind": "managed", "operation": operation,
                "nonce": nonce, "target": "Portable restore", "backup": backup, "reference": reference, "choice": choice,
                **({"source": source} if source else {}), **({"backupReview": review} if review else {}),
                **({"nativeSource": True} if selected_source is not None else {}),
                **({"nativeBackup": True} if native_backup else {}),
                **({"destinationReference": destination_reference} if destination_reference else {}),
                **({"agent": agent} if agent is not None else {}),
                "settings": [runtime],
                "warnings": ["Encrypted backup. Review replacements and sign-in requirements."]}

    if operation == "portable-export":
        if (not isinstance(backup, str) or not re.fullmatch("[0-9a-f]{32}", backup)
                or not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{64}", reference)
                or any(x is not None for x in (mode, choice))):
            raise ValueError("Choose an exact verified portable ZIP from Check storage before exporting.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        args = ["/usr/bin/python3", "-I", str(entry), operation, "--backup", backup, "--reference", reference]
        effect = ("Copy the reviewed ZIP to the new owner file selected in HCM." if output_reference else
                  "Copy the reviewed ZIP to a new owner file selected privately in the terminal.")
        output = {}
        if output_reference:
            receipt = backup_envelope.summary_record(state, backup)
            size = receipt.get("size")
            if type(size) is not int or not 0 < size < 2**63 or receipt["digest"] != reference:
                raise ValueError("Refresh Check storage before exporting the reviewed backup.")
            output = {"outputReference": output_reference, "outputSize": str(size)}
        return {**with_sudo([args], effect),
                "kind": "managed", "operation": operation, "backup": backup, "reference": reference,
                **output,
                "nonce": nonce, "target": "Portable backup", "settings": ["Verify the portable backup with the recorded Agent."],
                "warnings": ["Encrypted backup. Keep the backup key file separate from your backups."]}

    if (mode is not None or choice is not None or operation in UNINSTALL_OPERATIONS |
            {"inspect-cloud", "inspect-storage", "inspect-recovery", "recover-update", "reinstall"}):
        return lifecycle_plan(state, nonce, operation, reference, mode, choice)
    if operation == "recover-transaction":
        if not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference):
            raise ValueError("Open Review recovery before continuing.")
        entry = Path(__file__).resolve().with_name("managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, "--reference", reference]
        return {**with_sudo([action], "Recover the interrupted server assignment with Local approval closed."),
                "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                "target": "Managed Hermes", "settings": [], "warnings": ["Approve the servers again after recovery."]}
    if operation in {"helper-pair", "helper-unpair"}:
        pair = operation == "helper-pair"
        if (not pair or reference is not None) and (not isinstance(reference, str) or not re.fullmatch(r"[0-9a-f]{64}", reference)):
            raise ValueError("Check the current Windows helper status before pairing or disconnecting.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation]
        if reference:
            action.extend(["--reference", reference])
        return {**with_sudo([action], "Pair the open Windows helper window with HCM." if pair else "Disconnect the Windows helper."),
                "kind": "managed", "operation": operation, "reference": reference, "nonce": nonce, "target": "Windows helper",
                "settings": ["Paste the code from the helper window in the private terminal. It works only while that window is open.",
                             "Pairing gives no environment access. Assign each server separately.",
                             "HCM checks prior use of Windows ports when both environments are stopped."] if pair else
                            ["Windows model servers become unavailable. Your server approvals stay."], "warnings": []}
    if operation in PROVIDER_OPERATIONS:
        if environment != "cloud" or not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference):
            raise ValueError("Rescan and review the Cloud provider configuration in Managed Hermes.")
        entry = (Path(__file__).resolve().with_name("managed_service.py") if operation == "cloud-settings-recover"
                 else CODE / "hcm/managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, reference]
        if operation in {"cloud-select-default", "cloud-settings-recover"}:
            if operation != "cloud-settings-recover":
                profile = profile or "default"
                if not isinstance(profile, str) or not re.fullmatch("[a-z][a-z0-9-]{0,63}", profile):
                    raise ValueError("Review the exact Cloud profile.")
                action.extend(["--profile", profile])
            effect = {"cloud-select-default": "Change between registered custom providers in the offline Hermes picker.",
                      "cloud-settings-recover": "Recover the interrupted settings change."}[operation]
            return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                    "nonce": nonce, "reference": reference, "environment": environment, "profile": profile,
                    "target": "Cloud Hermes", "warnings": ["Managed sessions will stop. Launch separately. "
                    "On cancellation, review whether any new remote grants need revocation."]}
        if operation in {"cloud-approve-servers", "cloud-withdraw-servers"}:
            approve = operation == "cloud-approve-servers"
            return {**with_sudo([action], "Approve the reviewed private server for Cloud." if approve
                                else "Withdraw the reviewed private server from Cloud."),
                    "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                    "environment": environment, "target": "Cloud Hermes",
                    "settings": [],
                    "warnings": ["Managed sessions will stop. Launch separately."]}
        return {**with_sudo([action], "Open Cloud network access to sign in to a Hermes provider."
                            if operation == "cloud-provider-online" else "Open Hermes provider settings without network access."),
                "kind": "managed", "operation": operation, "nonce": nonce, "reference": reference,
                "environment": environment, "target": "Cloud Hermes", "settings": [],
                "warnings": ["The active managed environment will stop. Launch it explicitly after setup.",
                             "The setup terminal will have Cloud network access for provider sign-in."
                             if operation == "cloud-provider-online" else "The setup process has no network access."]}

    if operation == "recover-writer":
        if (not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
                or environment not in ("cloud", "local")):
            raise ValueError("Rescan and choose the managed environment.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference,
                  "--environment", environment]
        effect = f"Stop the reviewed paused writer for {environment.title()} Hermes."
        next_step = ("Review Local model access again before starting Hermes." if environment == "local"
                     else "Review the configured Cloud provider before starting Hermes.")
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation, "nonce": nonce,
                "reference": reference, "environment": environment, "target": environment.title() + " Hermes",
                "settings": ["Keep the files and completed transfers.", next_step],
                "warnings": ["Active sessions in the affected environment will end."]}
    if operation in {"restore", "migrate-storage", "migrate-image"}:
        raise ValueError("This maintenance operation has retired. Use Storage & Backups to review a portable restore.")
    if operation == "repair-service":
        from hcm.managed_guard import reference as package_reference
        from hcm.managed_service import digests, payload

        files = digests(payload())
        digest = package_reference(files)
        entry = Path(__file__).resolve().with_name("managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, "--digest", digest]
        return {**with_sudo([action], "Verify and repair the protected service using the reviewed package."),
                "kind": "managed", "operation": operation, "nonce": nonce, "target": str(CODE), "sourceDigests": files,
                "settings": ["Package " + digest, "Preserve all homes, stores and backups."],
                "warnings": ["Stop both environments before repair."]}
    if operation == "update":
        from hcm.managed_service import service_version
        if service_version() == "incompatible":
            raise ValueError("The installed service is newer or incompatible. Open System status and use a matching HCM package.")
        from hcm.managed_guard import reference as package_reference
        from hcm.managed_service import digests, payload
        if not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{64}", reference):
            raise ValueError("Rescan the installation before an update.")
        files = digests(payload())
        digest = package_reference(files)
        entry = Path(__file__).resolve().with_name("managed_service.py")
        action = ["/usr/bin/python3", "-I", str(entry), operation, reference, "--digest", digest]
        effect = "Stop both environments, replace the protected service, then restore both homes automatically on the new version."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": str(CODE), "sourceDigests": files,
                "settings": ["Package " + digest, "Preserve the installed image, dispatch and five volumes",
                             "Apply folder guidance for each role, taking precedence over personal environment hints."],
                "warnings": ["This replaces the installed service with this ZIP’s code. Confirm you have the intended build.",
                             "HCM saves a temporary private ZIP of both homes, including credentials. It is deleted after the update verifies.",
                             "Allow free space of about three times the combined size of both homes for the backup, update and rollback. HCM checks before stopping work."]}
    if operation == "recheck":
        if not isinstance(reference, str) or not re.fullmatch("[0-9a-f]{64}", reference):
            raise ValueError("Review the protected incident before rechecking.")
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), operation, reference]
        effect = "Recheck both stopped environments and archive this incident only if the original boundary is restored."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": "Both environments",
                "settings": ["Restore file access and copying. Agent execution stays blocked."],
                "warnings": ["Confirm only after reviewing exposed authorisations for both environments. Recovery cannot recall disclosures."]}
    if operation == "remove-profile":
        if (environment not in ("cloud", "local") or not isinstance(profile, str) or profile == "default"
                or not re.fullmatch("[a-z][a-z0-9-]{0,63}", profile)
                or not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)):
            raise ValueError("Choose the exact non-default profile.")
        target = environment.title() + " Hermes / " + profile
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "remove-profile", reference,
                  "--environment", environment, "--profile", profile]
        effect = f"Deleting the profile {target} and its private sessions is permanent. Make a backup first and save any keys separately."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": target, "profile": profile,
                "environment": environment, "settings": ["Both environments stop. Shared folders, stores and containers stay."],
                "warnings": ["The profile's configuration and private sessions will be removed from the runtime."]}
    if operation == "credentials":
        if (environment not in ("cloud", "local") or not isinstance(profile, str)
                or not re.fullmatch("[a-z][a-z0-9-]{0,63}", profile)
                or not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
                or not isinstance(keys, list) or not 0 < len(keys) <= 128
                or any(not isinstance(key, str) or not re.fullmatch("[a-zA-Z_][a-zA-Z_0-9]{0,127}", key) for key in keys)
                or len(set(keys)) != len(keys)):
            raise ValueError("Review the exact environment, profile and credential names.")
        target = environment.title() + " Hermes / " + profile
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "credentials", reference,
                  "--environment", environment, "--profile", profile, "--keys", json.dumps(keys)]
        effect = f"Deleting the selected saved keys from {target} is permanent. Back up the keys separately first because HCM backups exclude them."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": target, "profile": profile,
                "keys": keys, "environment": environment, "settings": keys,
                "warnings": ["Both environments stop. Removing saved keys cannot revoke shared logins or previously exported secrets."]}
    if operation == "dispatch":
        from hcm.managed_inference import policy
        if (not isinstance(reference, str) or not re.fullmatch("[a-f0-9]{64}", reference)
                or not isinstance(profiles, list) or not all(isinstance(name, str) for name in profiles)
                or len(profiles) > 500):
            raise ValueError("Rescan profiles before reviewing dispatch.")
        policy(environment, profiles, profiles)
        action = ["/usr/bin/python3", "-I", str(CODE / "hcm/managed_service.py"), "dispatch", reference,
                  "--environment", environment, "--profiles", json.dumps(profiles)]
        effect = f"Set the {environment.title()} Kanban dispatch list."
        return {**with_sudo([action], effect), "kind": "managed", "operation": operation,
                "reference": reference, "nonce": nonce, "target": environment.title() + " Hermes",
                "profiles": profiles, "environment": environment,
                "settings": profiles or ["Disable all dispatch in this environment"],
                "warnings": ["File access and Library publication pause. This does not start any agent."]}
    if operation != "install" or reference is not None:
        raise ValueError("Unknown managed operation. Refresh HCM and request a new preview.")
    source = Path(__file__).resolve().parent
    fingerprints = {name: hashlib.sha256((source / (name + ".py")).read_bytes()).hexdigest() for name in MODULES}
    action = ["/usr/bin/python3", "-I", str(source / "managed_service.py"), "install", str(state)]
    image_settings = []
    reuse = None
    if setup:
        action.extend(["--choice", setup["mode"]])
        if setup.get("deadline"):
            if time.monotonic() >= setup["deadline"]:
                raise ValueError("Setup verification expired. Check the previous installation again.")
            action.extend(["--review-until", str(setup["deadline"])])
        if setup["mode"] == "resume":
            action.extend(["--reference", setup["reference"]])
        if setup["mode"] == "fresh":
            from hcm import agent_release
            from hcm.managed_runtime import ManagedDocker
            from hcm.managed_service import agent_image_expectation

            candidate = agent_release.identity(setup.get("agent"))
            action.extend(["--agent", json.dumps(candidate, sort_keys=True, separators=(",", ":"))])
            image_settings = ["Hermes Agent " + candidate["version"]]
            reuse = agent_image_expectation(ManagedDocker(os.getuid(), "0" * 32, identity=candidate))
    effect = "Prepare the protected Cloud and Local containers, persistent stores and owner file service."
    return {
        **with_sudo([action], effect), **({"setup": setup} if setup else {}),
        **({"packageReuse": reuse} if reuse else {}),
        "kind": "managed", "nonce": nonce, "sourceDigests": fingerprints, "target": str(CODE),
        "settings": [*image_settings, "Use separate homes for Cloud and Local, with Cloud Library and Local Safe.",
                     "Apply folder guidance for each role, taking precedence over personal environment hints."],
        "warnings": ["Both runtimes remain stopped until their model and client routes are verified.",
                     "Existing Hermes installations are preserved."],
    }


def lifecycle_plan(state, nonce, operation, reference, mode, choice):
    """Plan uninstall, reinstall and update recovery. No field has a destructive default."""
    from hcm.desktop_client import desktop_removal_target, malformed_desktop_target
    from hcm.managed_service import CODE

    package = Path(__file__).resolve().with_name("managed_service.py")
    if operation not in {"inspect-cloud", "inspect-storage", "inspect-recovery"} and (not isinstance(reference, str) or not re.fullmatch(r"[a-f0-9]{64}", reference)):
        raise ValueError("Rescan or check the recovery records before reviewing this change.")
    deleting = operation in UNINSTALL_OPERATIONS
    if (operation not in UNINSTALL_OPERATIONS | {"inspect-cloud", "inspect-storage", "inspect-recovery", "recover-update", "reinstall"}
            or deleting and mode != "keep"
            or not deleting and mode is not None or (choice is None and operation == "reinstall")
            or (choice is not None and operation not in {"reinstall", "recover-update"})):
        raise ValueError("Review the current installation and choose the change again.")
    settings, warnings, target = [], [], None
    if operation == "inspect-cloud":
        if reference is not None:
            raise ValueError("Inspect Cloud without a change reference.")
        arguments = [str(package), operation]
        effect = "Read selected Cloud providers and local sign-in evidence. No network or changes."
    elif operation == "inspect-storage":
        if reference is not None:
            raise ValueError("Inspect storage without a change reference.")
        arguments = [str(package), operation]
        effect = "Measure managed storage and verify backup contents. Running services stay active."
    elif operation == "inspect-recovery":
        arguments = [str(package), operation, str(state)]
        effect = "Read the protected recovery records. This changes nothing."
    elif operation == "recover-update":
        arguments = [str(package), operation, reference]
        effects = {"cleanup": "Remove the temporary update copies.", "restart": "Restart the previous service with its current data.",
                   "rollback": "Restore the previous service and replace both homes with the saved copies."}
        if choice is not None and (not isinstance(choice, str) or choice not in effects):
            raise ValueError("Review the current update recovery before continuing.")
        if choice is not None:
            arguments.extend(["--choice", choice])
        effect = effects[choice] if choice is not None else "Restore the previous service version and both homes, or finish cleanup if the update already verified."
        if choice != "cleanup":
            warnings = ["Both environments stay stopped until the restored service verifies."]
    elif operation == "reinstall" and choice == "reuse":
        if retained_status(state) == "removing":
            raise ValueError("Finish managed Desktop removal and check recovery before reusing data.")
        arguments = [str(package), operation, str(state), "--choice", choice, "--reference", reference]
        effect = "Reinstall the protected service using the retained homes, stores and assignments."
        settings = ["Use the recorded Agent version.", "Gateways stay stopped. Review new Local access before launch."]
        warnings = ["Ubuntu contacts the approved registry only if the recorded image needs downloading."]
    elif operation == "reinstall":
        if choice != "fresh":
            raise ValueError("Choose fresh setup or verified reuse on the main page.")
        arguments = [str(package), operation, str(state), "--choice", choice, "--reference", reference]
        effect = "Reinstall Hermes with two new, empty homes."
        settings = ["Use the recorded Agent version.", "Existing Library and Safe stay unchanged. Backups-only setup creates empty stores."]
        warnings = ["Ubuntu contacts the approved registry only if the recorded image needs downloading."]
    else:
        # Ordinary removal must run in the installed service that produced the review.
        entry = CODE / "hcm/managed_service.py" if operation == "remove-managed" else package
        arguments = [str(entry), operation, reference, "--mode", mode]
        target = desktop_removal_target(state)
        effect = "Stop managed work and remove managed runtimes, service and Desktop. Keep all five volumes."
        settings = ["Preserve assignments, private folder archives and existing backups. No new backup."]
        warnings = ["Managed sessions will close. Local approval and dispatch will be reset."]
        warnings.append(STARTUP_NOTICE)
        if malformed_desktop_target(target):
            warnings.append(DESKTOP_RETIREMENT_WARNING)
    return {**with_sudo([["/usr/bin/python3", "-I", *arguments]], effect), "kind": "managed", "operation": operation,
            "reference": reference, "nonce": nonce, "target": "Managed Hermes", "removalMode": mode, "choice": choice,
            "desktopTarget": target, "settings": settings, "warnings": warnings}


def recovery_hints(state, recovery=None, *, removal=None, updating=None):
    """Keep per-user hints for the interface. Protected records remain authoritative."""
    if recovery is not None:
        status = {"removed": "retained", "legacy-removed": "retained", "removing": "removing",
                  "legacy-removing": "removing"}.get(recovery.get("state"))
        removal = (status, recovery.get("mode")) if status else False
        updating = recovery.get("state") in {"update", "cleanup"}
    for name, value in (("managed-retained.json", removal and {"status": removal[0], **({"mode": removal[1]} if removal[1] else {})}
                         if removal is not None else None),
                        ("managed-update.json", updating and {"status": "pending"} if updating is not None else None)):
        if value:
            write_record(state / name, value)
        elif value is False:
            (state / name).unlink(missing_ok=True)


def export_portable(command, destination):
    """Only the unprivileged owner selects and opens the new output path."""
    from hcm.publication import atomic_rename, descriptor
    from hcm.store_files import DIRECTORY
    import secrets

    if (not destination.is_absolute() or destination.suffix.lower() != ".zip"
            or destination.parent.resolve(strict=True) != destination.parent):
        raise ValueError("Select a new absolute ZIP path in an existing directory without links.")
    with descriptor(destination.parent, DIRECTORY) as directory:
        if os.path.lexists(destination):
            raise FileExistsError("Choose a new ZIP name. Existing files are preserved.")
        temp = ".partial-" + secrets.token_hex(16)
        fd = os.open(temp, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600, dir_fd=directory)
        created = os.fstat(fd)
        try:
            with os.fdopen(fd, "w+b") as output, subprocess.Popen(command, env=ENV, stdout=subprocess.PIPE) as child:
                header = child.stdout.read(65)
                if not re.fullmatch(b"[0-9a-f]{64}\n", header):
                    child.kill()
                    raise ValueError("Export was cancelled or refused. Recheck the selected backup.")
                shutil.copyfileobj(child.stdout, output, 1024 * 1024)
                if child.wait(timeout=60):
                    raise ValueError("The transfer failed. Recheck the selected backup.")
                output.flush()
                os.fsync(output.fileno())
                output.seek(0)
                if (hashlib.file_digest(output, "sha256").hexdigest().encode() != header[:64]
                        or not os.path.samestat(os.fstat(output.fileno()), os.stat(temp, dir_fd=directory, follow_symlinks=False))):
                    raise ValueError("The exported file changed. Verify destination storage and retry.")
                atomic_rename(temp, destination.name, directory, directory, 1)
                os.fsync(directory)
                return subprocess.CompletedProcess(command, 0, json.dumps({
                    "size": os.fstat(output.fileno()).st_size, "digest": header[:64].decode()}), "")
        finally:
            try:
                if os.path.samestat(created, os.stat(temp, dir_fd=directory, follow_symlinks=False)):
                    os.unlink(temp, dir_fd=directory)
            except FileNotFoundError:
                pass


def publish_owner_zip(fd, name, directory):
    # The owner may link an O_TMPFILE through procfs without CAP_DAC_READ_SEARCH.
    os.link(f"/proc/self/fd/{fd}", name, dst_dir_fd=directory, follow_symlinks=True)


@contextmanager
def owner_zip_stage(directory):
    fd = os.open(".", os.O_TMPFILE | os.O_RDWR | os.O_CLOEXEC, 0o600, dir_fd=directory)
    with os.fdopen(fd, "w+b") as output:
        os.fchmod(fd, 0o600)
        if stat.S_IMODE(os.fstat(fd).st_mode) != 0o600:
            raise OSError("The destination did not preserve private file permissions.")
        yield output


def check_zip_destination(directory, name):
    import secrets

    if len(os.fsencode(name)) > os.fpathconf(directory, "PC_NAME_MAX"):
        raise ValueError("The ZIP name is too long. Choose a shorter new ZIP name.")
    try:
        os.stat(name, dir_fd=directory, follow_symlinks=False)
    except FileNotFoundError:
        pass
    else:
        raise ValueError("Choose a new ZIP name. Existing files are preserved.")
    probe = ".hcm-" + secrets.token_hex(16)
    with owner_zip_stage(directory) as output:
        fd = output.fileno()
        publish_owner_zip(fd, probe, directory)
        if not os.path.samestat(os.fstat(fd), os.stat(probe, dir_fd=directory, follow_symlinks=False)):
            raise OSError("The probe entry changed during publication.")
        os.unlink(probe, dir_fd=directory)


def backup_receipt(line):
    from hcm.managed_backup import ARCHIVE_NAME

    if not line.endswith(b"\n"):
        raise ValueError("The protected backup receipt was incomplete.")
    receipt = json.loads(line, object_pairs_hook=backup_envelope.unique_fields)
    if not isinstance(receipt, dict) or set(receipt) != {"id", "name", "size", "digest", "summary"}:
        raise ValueError("The protected backup receipt was not recognised.")
    name = ARCHIVE_NAME.fullmatch(receipt["name"]) if isinstance(receipt["name"], str) else None
    if (not name or name.groups() != ("portable", receipt["id"])
            or type(receipt["size"]) is not int or not 0 < receipt["size"] < 2**63
            or not isinstance(receipt["digest"], str) or not re.fullmatch(r"[a-f0-9]{64}", receipt["digest"])):
        raise ValueError("The protected backup receipt was not recognised.")
    if receipt["id"] != backup_envelope.validate_summary(receipt["summary"])["id"]:
        raise ValueError("The protected backup summary did not match its receipt.")
    return receipt


def remember_backup(state, receipt):
    directory = state / "backup-summaries"
    private_directory(directory)
    write_record(directory / (receipt["id"] + ".json"), {key: receipt[key] for key in ("digest", "summary", "size") if key in receipt})


def read_backup_bytes(child, size, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0 or not select.select([child.stdout], [], [], remaining)[0]:
        raise subprocess.TimeoutExpired(child.args, 7200)
    return child.stdout.read(size)


def read_backup_line(child, limit, deadline):
    line = bytearray()
    while len(line) < limit:
        value = read_backup_bytes(child, 1, deadline)
        line.extend(value)
        if value in (b"", b"\n"):
            break
    return bytes(line)


def run_saved_backup(command, state, outcome):
    with tempfile.TemporaryFile(dir=state) as errors, subprocess.Popen(
            command, env=ENV, stdout=subprocess.PIPE, stderr=errors, bufsize=0) as child:
        deadline = time.monotonic() + 7200
        try:
            line = read_backup_line(child, backup_envelope.SUMMARY_LIMIT + 1024, deadline)
            if line:
                receipt = backup_receipt(line)
                outcome["portable"] = {**receipt, "exported": False}
                remember_backup(state, receipt)
            status = child.wait(timeout=max(1, deadline - time.monotonic()))
            if status == 0 and "portable" not in outcome:
                raise ValueError("The backup result could not be read. Review recovery and use Check storage before retrying.")
            errors.seek(0)
            return subprocess.CompletedProcess(command, status, "", errors.read(65536).decode(errors="replace"))
        finally:
            if child.poll() is None:
                child.kill()


def receive_combined_backup(command, output, outcome, state=None, capacity_check=None):
    # The child writes two bounded headers followed by exactly the approved bytes.
    with subprocess.Popen(command, env=ENV, stdout=subprocess.PIPE, bufsize=0) as child:
        deadline = time.monotonic() + 7200

        try:
            line = read_backup_line(child, backup_envelope.SUMMARY_LIMIT + 1024, deadline)
            if not line and child.wait(timeout=60) == protected_engine.BACKUP_UNSTARTED_EXIT:
                outcome["status"] = "refused"
                raise ValueError(protected_engine.FAILURES["backup-unstarted"])
            receipt = backup_receipt(line)
            outcome["receipt"] = receipt
            if state is not None:
                remember_backup(state, receipt)
            if capacity_check:
                capacity_check(receipt["size"])
            if read_backup_line(child, 65, deadline) != (receipt["digest"] + "\n").encode():
                raise ValueError("The backup digest did not match the protected receipt.")
            remaining = receipt["size"]
            deadline = time.monotonic() + 7200
            while remaining:
                data = read_backup_bytes(child, min(remaining, 1024 * 1024), deadline)
                if not data:
                    raise ValueError("The private ZIP transfer ended before all bytes arrived.")
                output.write(data)
                remaining -= len(data)
            if read_backup_bytes(child, 1, deadline) or child.wait(timeout=60):
                raise ValueError("The private ZIP transfer did not finish cleanly.")
            output.flush()
            output.seek(0)
            if hashlib.file_digest(output, "sha256").hexdigest() != receipt["digest"]:
                raise ValueError("The private ZIP bytes did not match the protected receipt.")
        finally:
            if child.poll() is None:
                child.kill()


def stage_native_backup(command, output, plan, outcome, state):
    def space_required(length):
        volume = os.fstatvfs(output.fileno())
        if volume.f_bavail * volume.f_frsize < length + 64 * 1024**2:
            raise ValueError("Free space for the private ZIP transfer, then export the managed backup again.")

    if plan["operation"] == COMBINED_BACKUP:
        space_required(0)
        backup_envelope.require_gpg()
        backup_envelope.ensure_key(Path(pwd.getpwuid(os.getuid()).pw_dir))
        outcome["started"] = True
        receive_combined_backup(command, output, outcome, state, capacity_check=space_required)
        os.fsync(output.fileno())
        return subprocess.CompletedProcess(command, 0)
    size = native_input.input_length(plan["outputSize"], "portable-zip")
    space_required(size)
    digest = plan["reference"]
    with subprocess.Popen(command, env=ENV, stdout=subprocess.PIPE, bufsize=0) as child:
        deadline = time.monotonic() + 7200
        remaining = size
        checksum = hashlib.sha256()
        try:
            if read_backup_line(child, 65, deadline) != digest.encode("ascii") + b"\n":
                raise ValueError("The protected backup no longer matches the reviewed export.")
            while remaining:
                block = read_backup_bytes(child, min(remaining, 1024 * 1024), deadline)
                if not block:
                    raise ValueError("The private export ended before its reviewed length.")
                checksum.update(block)
                output.write(block)
                remaining -= len(block)
            if (read_backup_bytes(child, 1, deadline) or child.wait(timeout=60) or
                    not hmac.compare_digest(checksum.hexdigest(), digest)):
                raise ValueError("The private export did not match the complete reviewed backup.")
            output.flush()
            os.fsync(output.fileno())
        finally:
            if child.poll() is None:
                child.kill()
    return subprocess.CompletedProcess(command, 0, json.dumps({"size": size, "digest": digest}), "")


def create_export_portable(command, destination, outcome, state=None):
    from hcm.publication import descriptor
    from hcm.store_files import DIRECTORY

    try:
        if (not destination.is_absolute() or destination.suffix.lower() != ".zip"
                or destination.parent.resolve(strict=True) != destination.parent):
            raise ValueError("Choose a new absolute ZIP path in an existing folder without links.")
        with descriptor(destination.parent, DIRECTORY) as directory:
            check_zip_destination(directory, destination.name)
            with owner_zip_stage(directory) as output:
                if state is not None:
                    try:
                        backup_envelope.require_gpg()
                        backup_envelope.ensure_key(Path(pwd.getpwuid(os.getuid()).pw_dir))
                    except ValueError:
                        outcome["status"] = "refused"
                        raise
                    except OSError:
                        outcome["status"] = "refused"
                        raise ValueError("The backup key could not be saved. Check free space and permissions in your private HCM configuration folder.") from None
                outcome["started"] = True
                receive_combined_backup(command, output, outcome, state)
                fd = output.fileno()
                os.fsync(fd)
                if (destination.parent.resolve(strict=True) != destination.parent
                        or not os.path.samestat(os.fstat(directory), destination.parent.lstat())):
                    raise ValueError("The selected folder changed during the backup.")
                publish_owner_zip(fd, destination.name, directory)
                outcome["published"] = True
                os.fsync(directory)
                outcome["synced"] = True
    except InterruptedError:
        raise
    except (FileNotFoundError, NotADirectoryError) as error:
        if outcome.get("started"):
            raise
        raise ValueError("The folder does not exist or a parent is not a directory. Choose a ZIP in an existing folder.") from error
    except (OSError, RuntimeError) as error:
        if outcome.get("started"):
            raise
        raise ValueError("The selected folder could not create and exclusively publish a private file. "
                         "Choose a new ZIP path in a folder on a Linux filesystem that passes this check. "
                         "If needed, copy the completed encrypted ZIP afterward.") from error
    print("Saved encrypted ZIP: " + ascii(str(destination)), flush=True)
    return subprocess.CompletedProcess(command, 0)


def combined_backup_failure(outcome):
    receipt = outcome.get("receipt")
    if not receipt:
        return ("This attempt did not publish a copy. A protected backup may have been saved. "
                "Review recovery and use Check storage, then use Export a copy from the protected backup if needed.")
    message = "Protected backup " + receipt["name"] + " was saved. "
    if outcome.get("synced"):
        message += "The encrypted copy was verified at the selected destination. "
    elif outcome.get("published"):
        message += "A complete encrypted copy may be at the selected destination. Check that it was saved. "
    else:
        message += "This attempt did not publish a copy. "
    return (message + "Check the destination privately, then review recovery and use Check storage. "
            "If a copy is still needed, use Export a copy with a usable destination. Reuse the existing backup.")


def invoke(args, capture=False, timeout=15, *, stream_stdout=False):
    return subprocess.run(args, env=ENV, text=True, timeout=timeout,
                          stdout=subprocess.PIPE if capture and not stream_stdout else None,
                          stderr=subprocess.PIPE if capture else None)


def supported_listing(stdout, owner, rust=False):
    """Allow one password-required rule with the qualified ticket scope."""
    header = rf"User {re.escape(owner)} may run the following commands on [^:\n]+:\n\n"
    if rust:
        # The qualified sudo-rs listing omits the defaults and source path.
        source = r"Sudoers entry:\n"
    else:
        header = (rf"Matching Defaults entries for {re.escape(owner)} on [^:\n]+:\n"
                  rf"    {re.escape(DEFAULTS)}\n\n") + header
        source = r"Sudoers entry: /etc/sudoers\n"
    expression = (
        header + source +
        r"    RunAsUsers: ALL\n    RunAsGroups: ALL\n    Commands:\n\tALL\n"
    )
    return re.fullmatch(expression, stdout) is not None


def policy_adapter(version):
    """Match the version stream and exact non-interactive diagnostic as a pair."""
    if version.returncode == 0:
        if not version.stderr.strip() and re.fullmatch(
                r"sudo-rs 0\.2\.13(?:-0ubuntu[0-9]+(?:\.[0-9]+)*)?", version.stdout.strip()):
            return True, RUST_0213_PASSWORD_REQUIRED
        if re.match(r"^Sudo version 1\.9\.", version.stdout):
            return False, CLASSIC_PASSWORD_REQUIRED
    raise ValueError("This sudo version is unsupported. Switch /usr/bin/sudo back to Ubuntu's standard sudo, "
                     "then review the action again. No administrator steps ran.")


def verify_policy(plan):
    rust, password_required = policy_adapter(invoke([SUDO, "--version"], capture=True))
    if invoke([SUDO, "-k"], capture=True).returncode:
        raise ValueError("Could not invalidate sudo authentication. Run sudo -k in Ubuntu. Check the operation result separately before retrying.")
    probe = invoke([SUDO, "-n", "true"], capture=True)
    if probe.returncode == 0:
        raise PasswordlessPolicy("Passwordless or unknown sudo policy. Review sudo -l with your administrator. HCM requires a password for administrator changes.")
    if probe.stderr.strip() != password_required:
        raise ValueError("Passwordless or unknown sudo policy. Review sudo -l with your administrator. HCM requires a password for administrator changes.")
    approved = plan["actions"] + plan.get("cleanup", [])
    for action in approved:
        listing = invoke([SUDO, "-n", "-l", "--", *action], capture=True)
        if listing.returncode == 0 or listing.stderr.strip() != password_required:
            raise ValueError("Passwordless, denied or unknown sudo policy for a planned command. Review sudo -l with your administrator. HCM requires a password for administrator changes.")
    effect = plan["effect"].replace("%", "%%")
    prompt = effect if rust else effect + "\n[sudo] password for %p: "
    if invoke([SUDO, "-p", prompt, "-v"], timeout=120).returncode:
        raise ValueError("Sudo authentication failed. Use your Ubuntu account password. Test it with sudo -v in Ubuntu before retrying.")
    listing = invoke([SUDO, "-n", "-ll"], capture=True)
    owner = pwd.getpwuid(os.getuid()).pw_name
    if listing.returncode or not supported_listing(listing.stdout, owner, rust):
        raise ValueError("Effective sudo policy is outside the supported password-required policy. Review sudo -l with your administrator. HCM requires a password for administrator changes.")


def stop_for_signal(*_):
    raise InterruptedError("Terminal closed. Review completed steps and keep the terminal open during authentication.")


def retained_status(state):
    from hcm.confinement import private_text
    try:
        return json.loads(private_text(state / "managed-retained.json", 128)).get("status")
    except (OSError, AttributeError, ValueError):
        return None


class ProviderOutcome(Exception):
    """The private picker returned a fixed non-success outcome."""


def read_privilege_review(record):
    limit = 512 * 1024
    descriptor = os.open(record, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_size > limit):
            raise ValueError("The private review record could not be verified.")
        raw = stream.read(limit + 1)
    saved = json.loads(raw)
    if not isinstance(saved, dict) or len(raw) > limit:
        raise ValueError("The private review record could not be verified.")
    return info, saved


@contextmanager
def writer_gate(state, *, reconcile=False):
    # Covers the gap between reading a review and claiming it, including a
    # runner delayed until after the terminal has disappeared.
    fd = os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if reconcile else fcntl.LOCK_SH) | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(state, code, *, verify_source=None):
    with writer_gate(state):
        return run_claimed(state, code, verify_source=verify_source)


def run_claimed(state, code, *, verify_source=None):
    if os.getuid() == 0 or not sys.stdin.isatty() or not sys.stdout.isatty():
        return 1
    private_directory(state)
    with open("/dev/tty", "w", encoding="utf-8"):
        pass
    record = state / f"privilege-{code}.json"
    try:
        identity, saved = read_privilege_review(record)
    except (OSError, ValueError):
        return 1
    reviewed = saved.get("plan", {})
    if (not isinstance(reviewed, dict) or saved != {"status": "pending", "plan": reviewed}
            or code_for(reviewed) != code):
        return 1
    if reviewed.get("kind") == "docker-remove":
        print(DOCKER_REMOVAL_RETIRED, flush=True)
        return 1
    # Persist the claim before revalidating. A rejected plan cannot be replayed,
    # and only this runner can record that the reviewed action never started.
    try:
        descriptor = os.open(state / f"claim-{code}", os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        return 1
    try:
        os.write(descriptor, Path("/proc/sys/kernel/random/boot_id").read_bytes())
        os.fsync(descriptor)
    finally:
        os.close(descriptor)
    sync_record_directory(state)

    def matches_review():
        current_identity, current_saved = read_privilege_review(record)
        return os.path.samestat(identity, current_identity) and current_saved == saved

    if not matches_review():
        return 1
    transfers = ExitStack()
    try:
        if verify_source:
            from hcm.desktop_client import locked_packages
            if reviewed.get("operation") not in {"inspect-recovery", "remove-managed", "resume-removal"}:
                raise ValueError("The independent command only inspects recovery and removes Managed Hermes in keep mode.")
            verify_source()
            transfers.enter_context(locked_packages(state))
        selected_source, selected_key, key_proof = (transfers.enter_context(native_input.terminal_input(code))
            if reviewed.get("nativeBackup") or reviewed.get("nativeSource") else (None, None, None))
        native_output = transfers.enter_context(native_input.terminal_output(code)) if reviewed.get("outputReference") else None
        plan = current_plan(state, reviewed, selected_source) if selected_source else current_plan(state, reviewed)
        if plan != reviewed:
            raise ValueError(plan_change(reviewed, plan))
    except (ValueError, OSError) as error:
        transfers.close()
        if matches_review():
            write_record(record, {"status": "refused", "plan": reviewed, "completed": [],
                                  "message": str(error) if isinstance(error, ValueError) else
                                  "The reviewed terminal input could not be received. Choose the backup again."}, durable=True)
        return 1
    if not matches_review():
        transfers.close()
        return 1
    result = {"status": "failed", "completed": [], "remaining": list(plan["actions"]),
              "commands": plan["diagnostics"] + plan["argv"],
              "message": "Administrator operation interrupted. Review Activity and rescan the affected component before repeating any step."}
    if plan.get("kind") == "managed" and plan.get("operation", "install") in ("install", "inspect-recovery"):
        result["operation"] = plan.get("operation", "install")
    if plan.get("operation") == "assign-servers":
        result["plan"] = {"kind": "managed", "operation": "assign-servers"}
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, stop_for_signal)
    backup_key_selection = None
    operation = plan.get("operation")
    combined_outcome = {}
    handled_failure = False
    try:
        print("Checking administrator permissions for the reviewed action.", flush=True)
        if plan.get("backupReview"):
            owner = os.getuid()
            home = Path(pwd.getpwuid(owner).pw_dir)
            key_id = plan["backupReview"]["summary"]["keyId"]
            try:
                key = backup_envelope.read_key(backup_envelope.key_path(home), owner)
            except (FileNotFoundError, backup_envelope.BackupKeyError):
                key = None
            if selected_key:
                key_bytes, _ = native_input.reviewed_key(selected_key, key_id, key_proof)
                directory = Path(transfers.enter_context(tempfile.TemporaryDirectory(prefix=".hcm-key-", dir=state)))
                selected = directory / "key.json"
                descriptor = os.open(selected, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with os.fdopen(descriptor, "wb") as destination:
                    destination.write(key_bytes)
                    destination.flush()
                    os.fsync(destination.fileno())
                backup_key_selection = state / f"backup-key-{plan['nonce']}.json"
                write_record(backup_key_selection, str(selected))
            elif key is None or key["id"] != key_id:
                if plan.get("nativeBackup") or selected_source:
                    raise ValueError("The original backup key is missing. Restore it to the original owner's private backup key location before reviewing the ZIP again.")
                answer = input(f"Absolute path to backup key {key_id} (Enter cancels): ")
                if not answer:
                    result["status"] = "cancelled"
                    raise ValueError("Backup key selection cancelled. No administrator steps ran.")
                selected = Path(answer)
                if not selected.is_absolute() or backup_envelope.read_key(selected, owner)["id"] != key_id:
                    raise ValueError("Choose the original key file for this backup, then review the backup again.")
                backup_key_selection = state / f"backup-key-{plan['nonce']}.json"
                write_record(backup_key_selection, str(selected))
        if verify_source:
            verify_source()
        verify_policy(plan)
        current = current_plan(state, plan, selected_source) if selected_source else current_plan(state, plan)
        if current != plan:
            raise ValueError(plan_change(plan, current))
        if operation in UNATTENDED_TERMINALS and plan.get("choice") != "keep":
            result.update(operation=operation, needsOwner=False)
            write_record(record, {**result, "status": "pending", "message": "The reviewed administrator operation is running."})
        if plan["kind"] == "managed" and operation not in {"inspect-recovery", "inspect-storage", "inspect-cloud", "portable-inspect", "portable-export", COMBINED_BACKUP}:
            (state / "managed-post-purge.json").unlink(missing_ok=True)
        if plan["kind"] == "managed" and operation in UNINSTALL_OPERATIONS:
            (state / "managed-reuse.json").unlink(missing_ok=True)
            recovery_hints(state, removal=("removing", plan.get("removalMode")))
        if operation == "reinstall":
            (state / "managed-reuse.json").unlink(missing_ok=True)
        if operation in {"update", "repair-service", "recover-update"}:
            recovery_hints(state, updating=True)
        for index, action in enumerate(plan["actions"]):
            timeout = 3600 if operation in {"reinstall", "install-after-purge", "update",
                                            "repair-service", "recover-update", *UNINSTALL_OPERATIONS} else 900
            if operation in {"portable-create", "portable-restore", "portable-recover", "delete-backup",
                             "delete-backups", "delete-retained", "delete-all"}:
                timeout = 7200
            reviewed_lifecycle = plan.get("removalMode") is not None or plan.get("choice") is not None
            print(f"Administrator step {index + 1} of {len(plan['actions'])}: {Path(action[0]).name}", flush=True)
            stream_install = action[:2] == [APT, "install"]
            stream_managed = plan["kind"] == "managed" and (plan.get("operation", "install") in {"install", "update", "recover-update"}
                                                               or reviewed_lifecycle)
            interactive = not reviewed_lifecycle and (operation in PROVIDER_OPERATIONS or operation in {
                "windows-startup", "system-startup", "assign-servers", "helper-pair", "helper-unpair"})
            # Recovery reviews use terminal input and stdout. Keep stderr for fixed refusal codes.
            stream_review = not reviewed_lifecycle and operation in {
                "portable-recover", "repair-service", "recover-transaction", "reinstall", "resume-removal"}
            if stream_install or stream_managed:
                print("Installation output follows. Closing this window can interrupt the installation.", flush=True)
            if operation in {"portable-inspect", "portable-restore"} and not plan.get("backup"):
                with ExitStack() as opened:
                    source = selected_source
                    if source is None:
                        path = plan.get("source") or input("Absolute path to the trusted portable ZIP: ")
                        source = opened.enter_context(open_external_backup(path))
                    process = subprocess.run([SUDO, "-n", "--", *action], env=ENV, stdin=source,
                                             stderr=subprocess.PIPE, text=True, timeout=7200)
            elif native_output is not None and operation in {"portable-export", COMBINED_BACKUP}:
                process = stage_native_backup([SUDO, "-n", "--", *action], native_output, plan, combined_outcome, state)
            elif operation == "portable-export":
                path = Path(input("New private ZIP destination (absolute path): "))
                process = export_portable([SUDO, "-n", "--", *action], path)
            elif operation == COMBINED_BACKUP:
                while True:
                    selected = input("New private ZIP destination (absolute path, Enter cancels): ")
                    if not selected:
                        combined_outcome["status"] = "cancelled"
                        raise ValueError("Backup destination selection cancelled. Nothing was stopped or created.")
                    if time.monotonic() >= plan["reviewUntil"]:
                        combined_outcome["status"] = "refused"
                        raise ValueError("The backup review expired. Nothing was stopped or created. Start the backup again.")
                    try:
                        process = create_export_portable([SUDO, "-n", "--", *action], Path(selected), combined_outcome, state)
                    except ValueError as error:
                        if combined_outcome.get("started") or combined_outcome.get("status") == "refused":
                            raise
                        print(str(error), flush=True)
                    else:
                        break
            elif operation == "portable-create":
                backup_envelope.require_gpg()
                backup_envelope.ensure_key(Path(pwd.getpwuid(os.getuid()).pw_dir))
                process = run_saved_backup([SUDO, "-n", "--", *action], state, result)
            else:
                process = invoke([SUDO, "-n", "--", *action],
                                 capture=not stream_install and not interactive,
                                 stream_stdout=stream_review or (stream_managed and plan.get("removalMode") != "keep"),
                                 timeout=timeout)
            if operation in PROVIDER_OPERATIONS and process.returncode in protected_engine.PROVIDER_RESULTS:
                raise ProviderOutcome(process.returncode)
            outstanding = operation in {"update", "recover-update", "repair-service"} and process.returncode == UPDATE_CLEANUP_EXIT
            if process.returncode and not outstanding:
                failure = "administrator-step"
                if plan["kind"] == "managed":
                    if operation == "assign-servers":
                        failure = protected_engine.assignment_failure(process.returncode) or failure
                    for line in (process.stderr or "").splitlines():
                        marker, _, code_name = line.partition(":")
                        if marker == "HCM-FAILURE" and code_name in protected_engine.FAILURES:
                            failure = code_name
                            break
                    if operation == "resume-removal" and failure == "removal-unstarted" or operation == "remove-managed" and (failure in UNCHANGED_REMOVALS or process.returncode == 2):
                        recovery_hints(state, removal=False)
                    if operation == "update" and not failure.startswith("update-"):
                        recovery_hints(state, updating=False)
                result["failure"] = failure
                result["exitCode"] = process.returncode
                if operation == "assign-servers":
                    if failure == "assignment-cancelled":
                        result["status"] = "cancelled"
                    elif failure in ("assignment-stale", "assignment-history", "assignment-restart"):
                        result["status"] = "refused"
                    raise ValueError(protected_engine.FAILURES[failure])
                if stream_install and action[-1] in ("docker.io", *PREREQUISITES.values()):
                    raise ValueError(f"{action[-1]} installation failed during apt install (exit status {process.returncode}). "
                                     "Check package availability in Ubuntu and rescan prerequisites before retrying.")
                raise ValueError(f"{protected_engine.FAILURES[failure]} Administrator step {index + 1} "
                                 f"of {len(plan['actions'])} failed (exit code {process.returncode}).")
            result["completed"].append(action)
            result["remaining"].pop(0)
            write_record(record, {**result, "status": "pending", "message":
                                  "Continuing in the terminal." if result["remaining"] else "Verifying installation state."})
        if plan["kind"] == "managed":
            message = ("Private backup verified. Earlier copies are preserved." if plan.get("operation") == "backup"
                       else "Protected stores and file service are prepared. Agent execution still requires verification.")
            if operation == "update":
                message = "Service updated and both homes restored. Both agents remain stopped."
            if operation == "recover-update":
                message = "The service and both homes are verified. Both agents remain stopped."
            if operation in {"update", "recover-update", "repair-service"}:
                recovery_hints(state, updating=outstanding)
            if plan.get("operation") == "recheck":
                message = "Original boundary verified and incident archived. Previous disclosure remains possible."
            if plan.get("operation") in {"restore", "migrate-storage", "migrate-image"}:
                message = "Both environments and their stores verified. The private rollback backup was preserved."
            if plan.get("operation") == "remove-profile":
                message = "Profile removal verified for " + plan["target"] + ". Shared files were preserved."
            if plan.get("operation") == "credentials":
                message = "Credential removal verified for " + plan["target"] + "."
            if plan.get("operation") == "dispatch":
                message = "Protected dispatch policy saved for " + plan["target"] + "."
            if operation in {"delete-backup", "delete-backups", "delete-retained", "delete-all"}:
                message = "The reviewed deletion finished. Rescan protected storage to check survivors."
                if operation == "delete-backup":
                    (state / "backup-summaries" / (plan["backup"] + ".json")).unlink(missing_ok=True)
                elif operation != "delete-retained":
                    for summary in backup_envelope.saved_summaries(state):
                        (state / "backup-summaries" / (summary["id"] + ".json")).unlink(missing_ok=True)
                if operation in {"delete-retained", "delete-all"}:
                    recovery_hints(state, {"state": "review-required"})
                    try:
                        receipt = json.loads(process.stdout)
                        reference = receipt["reference"]
                        if receipt["state"] != "backups-only" or not re.fullmatch(r"[a-f0-9]{64}", reference):
                            raise ValueError
                    except (KeyError, TypeError, ValueError):
                        raise ValueError("Deletion finished, but setup could not be verified. Check the protected recovery records before installing.") from None
                    write_record(state / "managed-post-purge.json", {"reference": reference})
                    message = "Deletion and setup readiness verified. You can install Managed Hermes with empty homes and stores."
            if operation == "portable-inspect":
                message = "Portable ZIP inspected. No data was replaced."
            if operation in {"portable-restore", "portable-recover"}:
                message = "Portable operation finished. Check recovery and sign in again after restore."
            if operation == "portable-export":
                result["portable"] = {"id": plan["backup"], "exported": native_output is None, **json.loads(process.stdout)}
            if operation == COMBINED_BACKUP:
                result["portable"] = {**combined_outcome["receipt"], "exported": native_output is None}
                message = "Protected backup saved and the private ZIP copy verified."
            if operation in {"portable-create", "portable-export"}:
                message = ("Portable ZIP verified. Inspect storage to review it." if operation == "portable-create"
                           else "The private ZIP copy was verified. The managed original remains available.")
            if native_output is not None:
                result["nativeExport"] = plan["outputReference"]
                message = "The protected ZIP is ready to save to the selected destination."
            if operation == "inspect-cloud":
                result["providers"] = json.loads(process.stdout)
                message = ("Saved credentials do not prove live acceptance. Use Hermes Desktop in an approved "
                           "Cloud session for additional providers and defaults.")
            if operation == "inspect-storage":
                storage = json.loads(process.stdout)
                if not isinstance(storage, dict) or type(storage.get("logicalBytes")) is not int:
                    raise ValueError("Storage inspection failed. Review recovery and rescan.")
                for item in storage.get("backups", []):
                    if item.get("kind") == "portable" and "summary" in item:
                        remember_backup(state, item)
                result["storage"] = storage
                message = "Online estimate only. Review incomplete categories before relying on totals."
            if operation == "inspect-recovery":
                recovery = json.loads(process.stdout)
                if not isinstance(recovery, dict) or not isinstance(recovery.get("state"), str):
                    raise ValueError("The protected recovery records could not be read. Check Activity before retrying.")
                send_recovery_names(recovery, code)
                result.update(inspection=plan["nonce"], inspectedAt=time.monotonic(), setupTarget=str(state),
                              setupReference=recovery.pop("setupReference", None), footprint=recovery.pop("footprint", None))
                result["detailState"] = recovery.get("detailState", recovery["state"])
                if recovery["state"] in {"removed", "removing", "legacy-removed", "legacy-removing",
                                         "unstarted", "update", "cleanup", "maintenance", "incident",
                                         "installed", "absent"}:
                    result["recovery"] = recovery
                elif result["detailState"] == "backups-only":
                    result["backupSetup"] = recovery
                elif result["detailState"] != "incomplete":
                    raise ValueError("Recovery requires review. Use a compatible package and check the records again.")
                retiring = (recovery["state"] == "removed" or recovery.get("mode") == "keep"
                            and recovery["state"] == "legacy-removed") and retained_status(state) == "removing"
                if retiring:
                    recovery["clientPending"] = True
                    if recovery.get("mode") == "keep":
                        recovery["state"] = "legacy-removing"
                        recovery["remaining"].append("Desktop cleanup")
                else:
                    recovery_hints(state, recovery)
                message = ("Setup is incomplete. Rescan and review protected setup to verify the remaining steps."
                           if result["detailState"] == "incomplete" else "Recovery records checked. Nothing was changed.")
            if operation in UNINSTALL_OPERATIONS:
                from hcm.desktop_client import retire_desktop
                try:
                    if verify_source:
                        retire_desktop(state, plan["desktopTarget"], role_locks_held=True)
                    else:
                        retire_desktop(state, plan["desktopTarget"])
                except (OSError, ValueError):
                    result["failure"] = "client-retirement"
                    raise ValueError("Both environments were removed, but Desktop cleanup is incomplete. Close managed Desktop, "
                                     "then review the remaining receipt and resume the uninstall.") from None
                if plan.get("removalMode") == "keep":
                    receipt = re.search(r"(?:^|\n)HCM-KEPT:([a-f0-9]{64})\n?\Z", process.stdout or "")
                    if receipt:
                        write_record(state / "managed-reuse.json", {"reference": receipt[1]})
                recovery_hints(state, removal=("retained", plan.get("removalMode")), updating=False)
                result["detailState"] = "removed" if plan.get("removalMode") else "legacy-removed"
                result["removalMode"] = plan.get("removalMode")
                message = {
                    "backup": "Both environments removed. Their homes are saved in a new private ZIP. Library, Safe, models and earlier backups were kept.",
                    "delete": "Both environments and their data were removed. Library, Safe, models and permanent backups were kept.",
                    "keep": "Managed software removed. All five volumes, assignments and private archives were kept.",
                }.get(plan.get("removalMode"), "Managed software removed. Both homes, all stores and private backups are retained.")
            if operation == "reinstall":
                (state / "managed-retained.json").unlink(missing_ok=True)
                (state / "managed-reuse.json").unlink(missing_ok=True)
                message = "Retained data verified and the protected service reinstalled. Review Desktop and model setup before launching."
            if operation == "recover-transaction":
                message = "The interrupted operation returned to the saved state. Review service status before reopening either environment."
            if operation == "reinstall" and plan.get("choice") not in (None, "reuse"):
                message = ("Hermes reinstalled with new homes. " if plan["choice"] == "fresh" else
                           "Hermes reinstalled and both homes restored. The ZIP was kept. ") + "Dispatch is off. Review Desktop and model setup before launching."
            if operation == "install-after-purge":
                message = "Managed Hermes installed with empty homes and stores. Existing backups were preserved. Review Desktop and model setup before launching."
            if operation == "repair-service":
                message = "The protected service and stored data are verified. Launch each gateway from Managed Hermes when needed."
            if operation == "system-startup":
                message = "Ubuntu startup setting verified. Running servers and assignments are unchanged."
            if operation == "windows-startup":
                message = "Windows sign-in setting verified. Running servers and assignments are unchanged."
            if operation == "assign-servers":
                message = ("Access is closed. Restart the reviewed servers and workers, then rescan and finish the review."
                           if plan["awaitRestart"] else
                           "Server assignments verified. Choose a server and model in Hermes. Both gateways remain stopped.")
            if operation in {"helper-pair", "helper-unpair"}:
                message = "Windows helper connected." if operation == "helper-pair" else "Windows helper disconnected."
            if operation in PROVIDER_OPERATIONS:
                message = ("Private server approvals updated. Launch Cloud separately." if operation.endswith("-servers") else
                           "Cloud provider settings updated. Authentication and inference remain unverified.")
            if outstanding:
                message += " Temporary recovery data remains. Check the recovery records to retry cleanup."
            result.update(status="verified", message=message)
        elif plan["kind"] == "docker":
            verification = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", "docker.io"], capture=True)
            if verification.returncode or verification.stdout != "installed":
                raise ValueError("Docker package installation could not be verified. Check dpkg -s docker.io and systemctl status docker in Ubuntu, then rescan.")
            result.update(status="verified", message="Docker package installation verified.")
        else:
            name = plan["target"]
            response = invoke([DPKG, "--show", "--showformat=${db:Status-Status}", name], capture=True)
            if response.returncode or response.stdout.strip() != "installed":
                raise ValueError("The prerequisite package could not be verified. Check the selected package with dpkg -s <package> and rescan prerequisites.")
            result.update(status="verified", message=f"{name} installation verified.")
    except ProviderOutcome as outcome:
        exit_code = outcome.args[0]
        status, message = protected_engine.PROVIDER_RESULTS[exit_code]
        result.update(status=status, message=message, exitCode=exit_code)
    except (ValueError, OSError, subprocess.SubprocessError, EOFError) as error:
        handled_failure = True
        if isinstance(error, PasswordlessPolicy):
            result.update(message=str(error), sudoPolicy="passwordless")
        elif isinstance(error, ValueError):
            result["message"] = str(error)
        elif (operation == COMBINED_BACKUP and not combined_outcome.get("started")
              and isinstance(error, (InterruptedError, EOFError))):
            result["message"] = "Backup interrupted. Start Create and export backup again when ready."
        elif isinstance(error, InterruptedError):
            if operation != COMBINED_BACKUP:
                result["status"] = "interrupted"
            result["message"] = "Administrator operation interrupted. Review Activity and rescan the affected component before repeating any step."
        elif isinstance(error, subprocess.TimeoutExpired):
            result["message"] = "Administrator operation timed out. Check Activity and rescan before repeating any steps."
    finally:
        try:
            cleared = invoke([SUDO, "-k"], capture=True).returncode == 0
        except (OSError, subprocess.SubprocessError):
            cleared = False
        if combined_outcome.get("status"):
            result["status"] = combined_outcome["status"]
        elif combined_outcome.get("started") and (result["status"] != "verified" or not cleared):
            result["message"] = combined_backup_failure(combined_outcome)
        elif cleared and operation == COMBINED_BACKUP and handled_failure and not combined_outcome.get("started"):
            result["status"] = "refused"
            result["message"] += " Nothing was stopped or created."
        if not cleared:
            result["status"] = "failed"
            result["message"] += " Could not invalidate the sudo ticket. Run sudo -k in Ubuntu before retrying."
        if combined_outcome.get("receipt") and "portable" not in result:
            result["portable"] = {**combined_outcome["receipt"], "exported": combined_outcome.get("synced", False)}
        if operation == "portable-create" and "portable" in result and result["status"] != "verified":
            result["message"] = "The encrypted backup was saved. " + result["message"]
        if backup_key_selection is not None:
            backup_key_selection.unlink(missing_ok=True)
        transfers.close()
        if plan.get("operation") in PROVIDER_OPERATIONS:
            result["providerFinished"] = True
        try:
            write_record(record, result, durable=True)
        except OSError:
            result.update(status="uncertain", message="The result could not be saved durably. Check Activity and rescan before retrying.")
            try:
                write_record(record, result)
            except OSError:
                print(result["message"], flush=True)
                raise
    print(result["message"], flush=True)
    return 0 if result["status"] in ("verified", "restart required") else 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("state", type=Path)
    parser.add_argument("code")
    args = parser.parse_args()
    if not re.fullmatch("[a-f0-9]{64}", args.code):
        return 1
    try:
        return run(args.state, args.code)
    except (OSError, ValueError, subprocess.SubprocessError):
        return 1


if __name__ == "__main__":
    sys.exit(main())
