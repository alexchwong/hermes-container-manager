"""User-scope operations for the qualified host tools."""
from pathlib import Path
import re
import os
import stat
import subprocess

from hcm.privilege import write_record
from hcm.vendor import run_bounded

HOST_TOOLS = "/usr/bin:/usr/sbin:/bin:/sbin"
GATEWAY_UNIT = "hermes-gateway.service"
USER_SYSTEMCTL = ["/usr/bin/systemctl", "--user"]
ENGINE = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]


def read_state(arguments):
    result = subprocess.run(arguments, capture_output=True, timeout=8, check=False,
                            text=True)
    return result.stdout.strip() if result.returncode == 0 else None


def preview(home, kind):
    if kind == "gateway-stop":
        fragment = read_state(USER_SYSTEMCTL + ["show", "-p", "FragmentPath", "--value", GATEWAY_UNIT])
        expected = home / ".config/systemd/user" / GATEWAY_UNIT
        if fragment != str(expected) or expected.resolve() != expected or expected.owner() != home.owner():
            raise ValueError("The default user gateway unit is outside the supported layout. Inspect the gateway with systemctl cat hermes-gateway.service and check for competing user units.")
        return {"kind": kind, "actions": [USER_SYSTEMCTL + ["disable", "--now", GATEWAY_UNIT]],
                "effect": "Stop the default user gateway and disable automatic startup."}
    raise ValueError("Unknown user-scope operation. Refresh HCM and select an available service action.")


def managed_desktop_environment(directory, role, port, token, display):
    """Prepare a fresh remote-only Desktop session for a reviewed gateway."""
    if role not in ("cloud", "local") or type(port) is not int or not 0 < port < 65536:
        raise ValueError("Choose one verified managed gateway.")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{24,128}", token):
        raise ValueError("A separate Desktop gateway credential is required. Configure a dedicated Desktop credential instead of reusing another token.")
    directory = Path(directory)
    found = directory.lstat()
    if (not directory.is_absolute() or directory.resolve(strict=True) != directory
            or os.getuid() == 0 or found.st_uid != os.getuid()
            or not stat.S_ISDIR(found.st_mode) or stat.S_IMODE(found.st_mode) != 0o700):
        raise PermissionError("The Desktop session must be private to the ordinary login. Start Desktop from a private session under your normal Ubuntu account.")
    # A new directory prevents old per-profile gateway choices taking precedence
    # over the environment's reviewed connection.
    if any(directory.iterdir()):
        raise ValueError("Use fresh Desktop client state to avoid stale gateway choices.")
    home = directory / "home"
    user_data = directory / role
    for path in (home, user_data):
        path.mkdir(mode=0o700)
    allowed = {"DISPLAY", "WAYLAND_DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
               "LANG", "LC_ALL"}
    url = f"http://127.0.0.1:{port}"
    # The native roster also reads the connection registry. The environment
    # override alone can leave profile-level requests assigned to This Device.
    write_record(user_data / "connection.json",
                 {"mode": "remote", "remote": {"url": url, "token": token, "authMode": "token"}, "profiles": {}})
    return {**{key: value for key, value in display.items() if key in allowed},
            "HOME": str(home), "PATH": HOST_TOOLS,
            "HERMES_DESKTOP_USER_DATA_DIR": str(user_data),
            "HERMES_DESKTOP_REMOTE_URL": url,
            "HERMES_DESKTOP_REMOTE_TOKEN": token}


def run(home, plan, record):
    result = {"status": "failed", "message": "Operation interrupted or failed. Review completed steps and service status before retrying.", "completed": []}
    try:
        kind = plan["kind"]
        if preview(home, kind) != plan:
            raise ValueError("The target changed after preview. Refresh service status and review a new preview.")
        env = {"HOME": str(home), "USER": home.owner(), "LOGNAME": home.owner(),
               "PATH": f"{home}/.local/bin:{HOST_TOOLS}", "LC_ALL": "C.UTF-8"}
        for name in ("DISPLAY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY"):
            if os.environ.get(name):
                env[name] = os.environ[name]
        for arguments in plan["actions"]:
            argv = ["/usr/bin/setpriv", "--no-new-privs", *arguments]
            status, _ = run_bounded(argv, home=home, env=env, timeout=480)
            if status:
                raise ValueError(f"{Path(arguments[0]).name} exited with status {status}. Check detected state before retrying.")
            result["completed"].append(arguments)
            write_record(record, {**result, "status": "pending"})
        if kind == "gateway-stop":
            if read_state(USER_SYSTEMCTL + ["show", "-p", "ActiveState", "--value", GATEWAY_UNIT]) != "inactive":
                raise ValueError("The gateway did not verify as stopped. Check systemctl --user status hermes-gateway.service before repeating changes.")
        result.update(status="verified", message="The selected operation and its checks completed.")
    except ValueError as error:
        result["message"] = str(error)
    except (OSError, subprocess.SubprocessError):
        pass
    finally:
        write_record(record, result)
