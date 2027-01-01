"""Build a local candidate ZIP from the explicit approved source manifest."""
import argparse
from pathlib import Path
import stat
from zipfile import ZipFile, ZipInfo, ZIP_DEFLATED

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = (
    "README.md", "NEWS.md", "VERSION",
    "hcm/icons/hermes-cloud-blue-48.png", "hcm/icons/hermes-cloud-blue-256.png",
    "hcm/icons/hermes-local-red-48.png", "hcm/icons/hermes-local-red-256.png",
    "hermes-config-manager", "hermes-config-manager-windows.ps1",
    "hcm/agents.py", "hcm/agent_release.py", "hcm/application_update.py", "hcm/cloud_boundary.py", "hcm/confinement.py",
    "hcm/discovery.py", "hcm/hermes_assets.py",
    "hcm/inventory.py", "hcm/maintenance.py", "hcm/managed_files.py", "hcm/managed_runtime.py",
    "hcm/managed_service.py", "hcm/managed_desktop.py", "hcm/desktop_client.py", "hcm/managed_guard.py", "hcm/managed_backup.py", "hcm/backup_envelope.py", "hcm/managed_profiles.py", "hcm/managed_inference.py", "hcm/model_channel.py", "hcm/models.py", "hcm/managed_tools_cli.py",
    "hcm/protected_engine.py", "hcm/providers.py", "hcm/provider_startup.py",
    "hcm/publication.py", "hcm/store_files.py", "hcm/managed_folders.py",
    "hcm/privilege.py", "hcm/server.py", "hcm/services.py",
    "hcm/manager.html", "hcm/manager.js", "hcm/manager.css", "hcm/manager_base.css", "hcm/manager_assignments.js",
    "hcm/native_input.py", "hcm/native_output.py", "hcm/terminal_attention.py", "hcm/vendor.py", "hcm/vendor_model.py", "hcm/versions.py", "hcm/windows_desktop.py", "hcm/workspace.py",
) + tuple(name for name in ("hcm/index.html", "hcm/app.js", "hcm/style.css", "hcm/assignments.js", "LICENSE")
          if (ROOT / name).exists())


def build(output):
    with ZipFile(output, mode="x", compression=ZIP_DEFLATED) as archive:
        for relative in MANIFEST:
            item = ROOT / relative
            info = item.lstat()
            if not stat.S_ISREG(info.st_mode) or ROOT not in item.resolve().parents:
                raise ValueError(f"Unexpected manifest entry {relative}")
            member = ZipInfo(relative)
            member.create_system = 3
            member.compress_type = ZIP_DEFLATED
            mode = 0o755 if relative == "hermes-config-manager" else 0o644
            member.external_attr = (stat.S_IFREG | mode) << 16
            archive.writestr(member, item.read_bytes())


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    arguments = parser.parse_args()
    build(arguments.output)
