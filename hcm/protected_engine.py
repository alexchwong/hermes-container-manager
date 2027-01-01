"""Preflight checks for a Linux service controlling a rootful Docker socket."""
import errno
import os
from pathlib import Path
import socket
import stat
import struct

from hcm import agent_release


DOCKER_SOCKET = Path("/run/docker.sock")

# Fixed outcomes for the interactive provider picker. Its output may contain secrets.
PROVIDER_UNCHANGED = 40
PROVIDER_CANCELLED = 41
PROVIDER_INVALID = 42
PROVIDER_FAILED = 43
PROVIDER_SIGNIN = 44
PROVIDER_RESULTS = {
    PROVIDER_SIGNIN: ("review required", "Codex sign-in could not be confirmed. Retry online and complete the device code steps."),
    PROVIDER_UNCHANGED: ("unchanged", "No Cloud provider changes were detected. Existing settings are unchanged."),
    PROVIDER_CANCELLED: ("cancelled", "Cloud provider setup was cancelled. Review the current settings before retrying."),
    PROVIDER_INVALID: ("failed", "Cloud settings are missing, unreadable or prohibited. Review the provider selection."),
    PROVIDER_FAILED: ("failed", "Hermes provider setup failed. Rescan Cloud providers and retry the reviewed setup."),
}

# The private review inherits the terminal. Only its exit status reaches the popup runner.
ASSIGNMENT_EXITS = {
    "assignment-cancelled": 50, "assignment-stale": 51, "assignment-history": 52,
    "assignment-workers": 53, "assignment-recovery": 54, "assignment-restart": 55,
    "setup-busy": 56, "storage-full": 57, "docker-operation": 58, "protected-service": 59,
    "docker-socket": 60, "docker-policy": 61, "docker-tcp": 62, "cloud-boundary": 63,
    "assignment-docker-operation": 64, "assignment-storage-full": 65,
    "assignment-cloud-boundary": 66, "assignment-saved": 67,
    "assignment-docker-socket": 68, "assignment-docker-policy": 69,
    "assignment-docker-tcp": 70, "assignment-ollama": 71,
}
ASSIGNMENT_FAILURES = {status: code for code, status in ASSIGNMENT_EXITS.items()}

# The combined backup stream stays empty when its protected review is refused before work.
BACKUP_UNSTARTED_EXIT = 72


def assignment_failure(status):
    from hcm.vendor_model import TOKEN_REFUSED_EXIT

    return "model-token" if status == TOKEN_REFUSED_EXIT else ASSIGNMENT_FAILURES.get(status)


# Only these fixed descriptions may travel from the protected process to Activity.
RECOVERY_FIRST = "Keep both environments stopped. Open Storage & Backups and choose Review recovery before retrying. "
INSTALLATION_FORMAT = 1
OLDER_INSTALLATION = "Remove the older managed installation with the HCM version that made it, then set up again."
FAILURES = {
    "installation-format": OLDER_INSTALLATION,
    "assignment-docker-operation": RECOVERY_FIRST + "Docker could not complete the operation. Check Docker and available space.",
    "assignment-storage-full": RECOVERY_FIRST + "Storage is full. Check available space in Ubuntu.",
    "assignment-cloud-boundary": RECOVERY_FIRST + "Cloud network protection could not be verified. Check nftables.",
    "assignment-docker-socket": RECOVERY_FIRST + "Cannot verify the Docker socket. Check Docker and socket permissions.",
    "assignment-docker-policy": RECOVERY_FIRST + "Check that Docker is rootful with seccomp and without live restore.",
    "assignment-docker-tcp": RECOVERY_FIRST + "Docker has a TCP listener. Ask your administrator to disable Docker TCP access.",
    "assignment-ollama": ("Assignment changes were saved. Windows Ollama access remains closed pending review. "
                          "HCM could not confirm that Ollama cloud was disabled. Check the Windows setting and "
                          "helper pairing, restart Ollama if needed, then rescan and review again."),
    "assignment-saved": ("Assignment changes were saved. Service startup could not be confirmed. "
                         "Check service recovery in Managed Hermes, then rescan assignments before another review."),
    "assignment-cancelled": "Cancelled. No server assignments changed.",
    "assignment-stale": "The session, workers or server selection changed. Open Local Hermes → Configure model servers → Rescan servers, then review again.",
    "assignment-history": ("Windows worker history is incomplete. Withdraw any pending move and stop both environments. "
                           "Pair the updated helper and recheck on this PC before and after choosing Restart in Windows."),
    "assignment-workers": "Worker evidence changed. Complete recovery and review the grant again.",
    "assignment-recovery": "Server access needs recovery. Keep both environments stopped. Open Storage & Backups and choose Review recovery.",
    "assignment-restart": "Prior workers may retain context. Stop the old server and its workers, restart it and rescan.",
    "setup-busy": "Another protected operation is running. Wait for it to finish, then rescan Managed Hermes.",
    "setup-maintenance": "Maintenance was interrupted. In Storage & Backups, open Review recovery and review interrupted maintenance before resuming setup.",
    "setup-missing": "Setup files exist without an owner record. Preserve them and ask your administrator to review the installation.",
    "setup-invalid": "Setup records or files could not be verified. Preserve them and ask your administrator to check ownership and permissions.",
    "setup-conflict": "Managed Docker resources conflict with this setup. Preserve the data and ask your administrator to review Docker ownership.",
    "setup-unavailable": "Docker could not verify the setup resources. Check Docker access and service status before checking the previous installation again.",
    "setup-owner": "A different account owns this installation. Sign in to Ubuntu as the original owner and rescan Managed Hermes.",
    "wsl-mode": "This WSL networking mode is not supported. Return WSL to its default NAT networking, then rescan.",
    "helper-closed": "The Windows helper is not connected. Choose Open Windows helper in Managed Hermes, then pair it.",
    "helper-changed": "The Windows helper changed. Check its current status before pairing or disconnecting.",
    "helper-code": "That pairing code was not accepted. Copy the whole code from the open helper window and pair again.",
    "helper-timeout": "The Windows helper did not connect. Keep its window open and pair again. If it names a WSL setting to change, change that first.",
    "helper-port": "Another program in Ubuntu uses port 12431, which the Windows helper needs. Find it with ss -ltnp, stop it, then pair again.",
    "helper-server": "The Windows helper has no confirmed server of that kind on 127.0.0.1. Start the server, confirm it in the helper window, then try again.",
    "cloud-boundary": "Cloud's network protection could not be verified, so nothing was started. Check that nftables is installed, then rescan Managed Hermes.",
    "private-server-own": "Cloud cannot use this Ubuntu address. Assign the model server from Configure model servers or enter a private server on another computer in Hermes.",
    "docker-socket": "Cannot verify the Docker socket. Check systemctl status docker and socket ownership and permissions in Ubuntu.",
    "docker-policy": "Docker must be rootful with seccomp and without live restore. Review the engine configuration before setup.",
    "docker-tcp": "Docker has a TCP listener. Ask your administrator to disable Docker TCP access before protected setup.",
    "agent-unavailable": agent_release.UNAVAILABLE,
    "agent-changed": agent_release.CHANGED,
    "agent-missing": "The recorded Agent image is missing. Restore that exact image in Docker and rescan before retrying.",
    "restore-preparation": "Use Restore from ZIP to approve downloading the official Agent for verification. Replacing data needs separate approval.",
    "restore-running": "Close Cloud and Local Hermes with Stop on the main page, then review the restore again.",
    "repair-running": "Use Stop on the main page for both environments before retrying repair. If status is unavailable, close Hermes Desktop, restart the PC and try repair again.",
    "restore-files-changed": "Files changed during the restore. Keep Hermes closed and open Review recovery before continuing.",
    "profile-removal-changed": "The profile, its dispatch assignment or the environment runs could not be verified. Stop the affected environment and review the profile again.",
    "backup-key": "Use the original backup key file. If it is missing or its ID differs, review the backup and select the matching key file.",
    "portable-creation": "The portable backup could not be verified. Check storage and existing backups before trying again.",
    "docker-operation": "Docker could not complete the operation. Check systemctl status docker and available disk space, then rescan Managed Hermes.",
    "docker-pull": "The approved Hermes image could not be pulled. Check registry connectivity and Docker storage, then rescan Managed Hermes.",
    "storage-full": "Storage is full. Check df -h in Ubuntu and free space before rescanning.",
    "backup-missing": "Required backup data is missing. Keep the snapshot and select another verified backup.",
    "backup-changed": "Backup contents differ from the verified snapshot. Choose another backup.",
    "backup-rejected": "The selected backup could not be verified. Keep it for inspection and review another backup.",
    "backup-unstarted": "Nothing was stopped or created. Review the current installation and start the backup again.",
    "archive-rejected": "The selected ZIP could not be verified. Nothing was restored from it. Keep it for inspection, then choose another backup or start fresh.",
    "archive-destination": "A new Hermes home already contains data. Nothing was overwritten. Check the managed volumes before retrying the reinstall.",
    "removal-changed": "The installation changed after review. Nothing was removed. Rescan and review the uninstall again.",
    "removal-blocked": "Finish or recover the other pending operation or security incident before uninstalling. Nothing was removed.",
    "removal-holder": "Another container uses a managed volume. Nothing was removed. Remove that container yourself, then review the uninstall again.",
    "removal-unstarted": "The uninstall stopped before removing any data. The protected service is stopped. Check free space, other containers and open files, then open Storage & Backups → Review recovery. Use Repair Managed Hermes when offered to restart it.",
    "client-retirement": "Both environments were removed, but the managed Desktop package was not retired. Close managed Desktop, then resume the uninstall. Only that step will run.",
    "removal-incomplete": "The uninstall is incomplete. Hermes stays blocked. Open Storage & Backups and choose Review recovery to see the remaining work.",
    "removal-leftover": "Docker left data from a managed volume. Hermes stays blocked. Have your administrator check Docker storage, then check the recovery records again.",
    "recovery-changed": "The recovery records changed after review. Check them again before continuing.",
    "reinstall-choice": "An earlier reinstall already restored a different choice. Finish that reinstall first, using the choice shown in the recovery records.",
    "update-interrupted": "The service update did not finish. Both environments are stopped and recovery data is kept. Check the recovery records to restore the previous version and data.",
    "update-storage-full": "The service update or recovery ran out of disk space. Check df -h in Ubuntu, free space, then check the recovery records in Managed Hermes and retry.",
    "update-drift": "Files or stored data changed outside the update. Nothing further was switched. Keep the recovery data and have your administrator review the installation.",
    "update-cleanup": "The service and data are verified, but temporary recovery data remains. Check the recovery records to retry cleanup only.",
    "model-token": "The Local model API rejected the token before generation. Review Local access and enter a valid dedicated token in the private terminal.",
    "protected-service": "Protected service verification failed. Check Docker and review service setup and recovery in Managed Hermes before retrying.",
    "administrator-step": "An administrator command failed. Review completed steps and rescan before repeating any changes.",
}


class EngineRefused(RuntimeError):
    """The service must leave runtime setup and execution blocked."""

    def __init__(self, message, code="docker-socket"):
        super().__init__(message)
        self.code = code


def refuse(code):
    """Stop with one of the fixed public outcomes."""
    raise EngineRefused(FAILURES[code], code)


def socket_snapshot(path):
    try:
        info = path.lstat()
        try:
            os.getxattr(path, "system.posix_acl_access", follow_symlinks=False)
        except OSError as exc:
            if exc.errno not in {errno.ENODATA, errno.ENOTSUP}:
                raise
        else:
            raise EngineRefused("The Docker socket has an extended access list. Have your administrator restore the restricted system Docker socket.")
    except OSError as exc:
        raise EngineRefused("The service could not verify the Docker socket. Check systemctl status docker and verify the Ubuntu engine is running.") from exc
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o007:
        raise EngineRefused("The Docker socket must be a restricted root-owned socket. Have your administrator restore the restricted system Docker socket.")
    return info.st_dev, info.st_ino, info.st_gid, info.st_mode


def connect(owner):
    """Connect to the system socket after checking the selected ordinary login.

    This is a socket preflight. A deployment also needs to verify Docker daemon
    configuration, alternate transports and effective access on each platform.
    """
    if os.geteuid() != 0 or type(owner) is not int or owner <= 0:
        raise EngineRefused("Docker access requires the protected root service and an ordinary owner login. Launch HCM without sudo and complete protected service setup in Managed Hermes.")
    path = DOCKER_SOCKET
    before = socket_snapshot(path)
    connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        connection.settimeout(4)
        connection.connect(str(path))
        credentials = connection.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
        _, uid, _ = struct.unpack("3i", credentials)
        if uid != 0 or before != socket_snapshot(path):
            raise EngineRefused("The Docker socket identity changed or its peer is outside the root service. Have your administrator restore the restricted system Docker socket.")
    except BaseException:
        connection.close()
        raise
    return connection
