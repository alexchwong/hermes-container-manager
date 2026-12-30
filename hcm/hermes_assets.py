"""Read-only discovery of independent Hermes installations."""
import os
from pathlib import Path
import shlex
import shutil

from hcm import confinement
from hcm.discovery import query

OFFICIAL_ORIGINS = {
    "https://github.com/nousresearch/hermes-agent",
    "https://github.com/nousresearch/hermes-agent.git",
    "git@github.com:nousresearch/hermes-agent.git",
}


def launcher_target(launcher, home):
    if launcher.parent.resolve() != launcher.parent or launcher.lstat().st_uid != os.getuid():
        raise ValueError("The Hermes launcher path is outside the owner layout. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    if launcher.is_symlink():
        target = launcher.resolve(strict=True)
    else:
        raw = confinement.private_text(launcher, 4096)
        try:
            command = shlex.split(raw.splitlines()[1])
        except (IndexError, ValueError):
            command = []
        if (not raw.startswith("#!/bin/sh\n") or len(raw.splitlines()) != 2 or len(command) != 3
                or command[0] != "exec" or command[2] != "$@"):
            raise ValueError("The Hermes launcher does not match the vendor's forwarding script. Check command -v hermes and verify the original checkout before migrating or replacing it.")
        target = Path(command[1]).resolve(strict=True)
    if not target.is_file() or home not in target.parents or target.stat().st_uid != os.getuid():
        raise ValueError("The Hermes launcher target is outside the owner installation. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    return target


def checkout_for(launcher, home):
    """Identify source layouts from exact vendor launchers and local Git metadata."""
    target = launcher_target(launcher, home)
    checkout = None
    for directory in target.parents:
        if directory == home or directory == home / ".hermes":
            break
        if (directory / ".git").is_dir():
            checkout = directory
            break
    if checkout is None or (checkout / ".git").is_symlink() or checkout.stat().st_uid != os.getuid():
        raise ValueError("The launcher does not identify a supported owner-owned Git checkout. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    candidates = {checkout / ".hermes/bin/hermes", checkout / ".venv/bin/hermes", checkout / "venv/bin/hermes"}
    if target not in candidates:
        raise ValueError("The launcher resolves to an unrecognized file inside the checkout. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    url = query(["/usr/bin/git", "-C", str(checkout), "config", "--local", "--get", "remote.origin.url"])
    if not url or url.lower() not in OFFICIAL_ORIGINS:
        raise ValueError("The checkout's configured origin could not identify Hermes Agent. Check command -v hermes and verify the original checkout before migrating or replacing it.")
    for nested in ("profiles", "sessions", "memories", "models"):
        if (checkout / ".hermes" / nested).exists():
            raise ValueError("The code directory contains a nested data home that needs separate inspection. Back up configuration and user data separately before changing the code directory.")
    return checkout


def discovered_launchers(home):
    canonical = home / ".local/bin/hermes"
    active = shutil.which("hermes")
    search = [canonical, home / "bin/hermes"]
    if active:
        search.insert(0, Path(active))
    for directory in os.get_exec_path():
        path = Path(directory)
        if path.is_absolute() and home in path.parents:
            search.append(path / "hermes")
    launchers = {}
    for path in list(dict.fromkeys(search))[:32]:
        if not path.is_absolute() or not os.path.lexists(path):
            continue
        try:
            source = checkout_for(path, home)
        except (ValueError, OSError):
            source = None
        launchers[str(path)] = str(source) if source else None
    return launchers
