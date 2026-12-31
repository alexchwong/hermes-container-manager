"""Verify installed provider startup and preserve retired user units."""
import hashlib
import os
from pathlib import Path
import subprocess

from hcm import inventory, maintenance, models, provider_startup
from hcm.managed_service import server_key


def private_folder(folder):
    """Only for the disposable account. mkdir(exist_ok=True) retains an earlier umask."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    assert folder.resolve(strict=True) == folder and folder.stat().st_uid == os.getuid()
    folder.chmod(0o700)


def provider_units(home, systemd):
    """Exercise the installed user manager without running a real vendor."""
    folder = home / "provider-fixtures"
    folder.mkdir(mode=0o700)
    for source, name, port, options in (
            ("ollama", "ollama", 11434, ["serve"]),
            ("llama.cpp", "llama-server", 8080, ["-m", str(folder / "sample model.gguf")]),
            ("llama.cpp", "llama-server", 8081, ["--offline", "--models-dir", str(folder), "--port", "8081"])):
        executable = folder / name
        marker = folder / str(port)
        executable.write_text(f"#!/usr/bin/python3\nfrom pathlib import Path\nPath({str(marker)!r}).touch()\n")
        executable.chmod(0o700)
        digest = hashlib.sha256(executable.read_bytes()).hexdigest()
        key = server_key(os.getuid(), port, digest, source)
        target = provider_startup.user_target(home, key, source, port, digest, [str(executable), *options], {})
        target.install()
        systemd("daemon-reload")
        initial = target.observed()
        assert initial["state"] == "off"
        enabled = target.apply(True, initial)
        assert not marker.exists() and enabled["state"] == "on"
        # The installed manager must resolve this dependency through the link.
        assert "default.target" in subprocess.check_output(
            ["systemctl", "--user", "show", "--value", "-p", "WantedBy", target.unit.name], text=True).split()
        override = target.unit.parent / (target.unit.name + ".d") / "override.conf"
        override.parent.mkdir()
        override.write_text("[Service]\nEnvironment=LLAMA_ARG_PORT=8101\n")
        systemd("daemon-reload")
        try:
            target.apply(False, enabled)
        except ValueError:
            pass
        else:
            raise AssertionError("Startup accepted an effective override")
        assert target.link.is_symlink()
        override.unlink()
        override.parent.rmdir()
        systemd("daemon-reload")
        disabled = target.apply(False, target.observed())
        assert disabled["state"] == "off" and not marker.exists()
        target.unit.unlink()
        systemd("daemon-reload")
    print("PASS user provider links enabled and reversed, overrides refused, no provider started")


def main():
    os.umask(0o022)
    home = Path.home()
    assert os.getuid() and home == Path("/home/hcm-browser-owner")
    state = home / ".local/state/hermes-config-manager"
    folder = home / ".config/systemd/user"
    private_folder(folder)
    for target in ("default", "timers"):
        private_folder(folder / (target + ".target.wants"))

    def systemd(*args):
        subprocess.run(["systemctl", "--user", *args], check=True, timeout=30)

    independent = folder / "independent-model.service"
    independent.write_text("[Service]\nType=oneshot\nExecStart=/usr/bin/true\n")
    for legacy in (False, True):
        files = [independent]
        for name, raw in models.unit_files(state, legacy=legacy).items():
            path = folder / name
            path.write_text(raw)
            path.chmod(0o600)
            files.append(path)
        systemd("daemon-reload")
        systemd("enable", models.SERVICE, models.TIMER)
        links = [folder / group / name for group, name in
                 (("default.target.wants", models.SERVICE), ("timers.target.wants", models.TIMER))]
        content = [path.read_bytes() for path in files]
        targets = [path.readlink() for path in links]
        try:
            maintenance.preview(home, state, {"action": "retire-model-units"})
        except ValueError as error:
            assert "This maintenance action has retired." in str(error)
        else:
            raise AssertionError("Retired automation action still offered")
        scanned = inventory.scan(home, state, "Native Ubuntu")
        assert not scanned["parts"]["units"]["paths"]
        assert [path.read_bytes() for path in files] == content
        assert [path.readlink() for path in links] == targets
    provider_units(home, systemd)
    print("PASS retired user unit files and startup links preserved")


if __name__ == "__main__":
    main()
