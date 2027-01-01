"""Build the Ubuntu package using a checksum-pinned Electron distribution."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import runpy
import shutil
import stat
import subprocess
import tempfile
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
RELEASE = json.loads((ROOT / "desktop/electron-release.json").read_text())
ARCH = {"amd64": "x64", "arm64": "arm64"}
APPLICATION = Path("usr/lib/hermes-container-manager")
EXECUTABLES = {"hcm-package-guard", "hcm-desktop-role", "hcm-managed-tools", "hcm-managed-remove"}


def copy(source, destination, mode=0o644):
    if not source.is_file() or source.is_symlink():
        raise ValueError(f"Invalid packaged source {source}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)
    destination.chmod(mode)


def stage_runtime(distribution, root, arch):
    asset = f'electron-v{RELEASE["version"]}-linux-{ARCH[arch]}.zip'
    with distribution.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != RELEASE["sha256"][asset]:
            raise ValueError("Electron distribution failed the pinned SHA-256 check.")
    with ZipFile(distribution) as archive:
        for info in archive.infolist():
            path = Path(info.filename)
            if path.is_absolute() or ".." in path.parts or "\\" in info.filename or stat.S_ISLNK(info.external_attr >> 16):
                raise ValueError("Unsupported path in the pinned Electron distribution.")
            destination = root / path
            if info.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
                continue
            destination.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(info) as source, destination.open("xb") as file:
                shutil.copyfileobj(source, file)
            destination.chmod(0o755 if info.external_attr >> 16 & 0o111 else 0o644)


def stage_backend(root, *, disposable=False):
    backend = root / "backend"
    for name in runpy.run_path(str(ROOT / "tools/build-zip.py"))["MANIFEST"]:
        if name.startswith("hcm/") or name in {"VERSION", "hermes-config-manager-windows.ps1"}:
            copy(ROOT / name, backend / name)
    for name in ("desktop_session.py",):
        copy(ROOT / "hcm" / name, backend / "hcm" / name)
    for name in EXECUTABLES:
        copy(ROOT / "packaging" / name, backend / "packaging" / name, 0o755)
    runpy.run_path(str(ROOT / "tools/build-managed-tools.py"))["provision"](backend, disposable=disposable)
    for source in (ROOT / "desktop").iterdir():
        if source.suffix in {".cjs", ".json"}:
            copy(source, root / "desktop" / source.name)
    for name in ("manager.html", "manager.js", "manager.css", "manager_base.css", "manager_assignments.js"):
        copy(ROOT / "hcm" / name, root / "hcm" / name)
    copy(ROOT / "VERSION", root / "VERSION")


def stage_package(root, arch, distribution, *, disposable=False):
    application = root / APPLICATION
    application.mkdir(parents=True)
    stage_runtime(distribution, application, arch)
    stage_backend(application, disposable=disposable)
    copy(ROOT / "packaging/hcm-desktop", root / "usr/bin/hermes-container-manager", 0o755)
    copy(ROOT / "packaging/hcm-electron.apparmor", root / "etc/apparmor.d/hcm-electron")
    docs = root / "usr/share/doc/hermes-container-manager"
    for name in ("README.md", "NEWS.md", "LICENSE"):
        if (ROOT / name).is_file():
            copy(ROOT / name, docs / name)
    icon = root / "usr/share/icons/hicolor/256x256/apps/hermes-container-manager.png"
    copy(ROOT / "hcm/icons/hermes-local-red-256.png", icon)
    menu = root / "usr/share/applications/hermes-container-manager.desktop"
    menu.parent.mkdir(parents=True, exist_ok=True)
    menu.write_text("[Desktop Entry]\nType=Application\nName=Hermes Container Manager\n"
                    "Exec=/usr/bin/hermes-container-manager\nTerminal=false\n"
                    "Icon=hermes-container-manager\nCategories=Utility;\n")
    menu.chmod(0o644)
    for directory in root.rglob("*"):
        if directory.is_dir():
            directory.chmod(0o755)

    inventory = {}
    for file in sorted(root.rglob("*")):
        if file.is_file():
            with file.open("rb") as stream:
                inventory[file.relative_to(root).as_posix()] = {"sha256": hashlib.file_digest(stream, "sha256").hexdigest(),
                                                                "mode": stat.S_IMODE(file.stat().st_mode)}
    payload = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode("utf-8")
    (application / "package-files.json").write_bytes(payload)
    (application / "package-files.json").chmod(0o644)
    version = (ROOT / "VERSION").read_text().strip()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-dev)?", version):
        raise ValueError("Use the approved HCM version format.")
    package_version = version.replace("-dev", "~dev")
    control = root / "DEBIAN"
    control.mkdir()
    control.chmod(0o755)
    (control / "control").write_text(
        f"Package: hermes-container-manager\nVersion: {package_version}\nArchitecture: {arch}\n"
        "Maintainer: Hermes Container Manager maintainers\nSection: utils\nPriority: optional\n"
        "Depends: python3 (>= 3.12), python3-yaml, openssl, apparmor, libgtk-3-0t64, libnss3, libasound2t64, libgbm1, xterm\n"
        "Description: Manage independent Local and Cloud Hermes environments\n"
        " Removing this application leaves Managed Hermes and its retained data.\n"
        " Use ~/.local/bin/hermes-managed-remove as the original Ubuntu owner.\n")
    (control / "control").chmod(0o644)
    guard = (ROOT / "packaging/hcm-package-guard").read_text().split("\ndef main():", 1)[0]
    transaction = (ROOT / "packaging/hcm-deb-transaction.py").read_text()
    metadata = f"\nPACKAGE_VERSION = {package_version!r}\nPAYLOAD_SHA256 = {hashlib.sha256(payload).hexdigest()!r}\n"
    code = guard + "\n" + transaction + metadata + "\nsys.exit(maintainer())\n"
    for name in ("preinst", "prerm", "postinst", "postrm"):
        entry = control / name
        entry.write_text(code)
        entry.chmod(0o755)


def build(distribution, output, arch, *, disposable=False):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix="hcm-deb-") as staged:
        root = Path(staged)
        root.chmod(0o755)
        stage_package(root, arch, distribution, disposable=disposable)
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zzstd", "-z3", "--build", str(root), str(output)], check=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--disposable-test", action="store_true")
    parser.add_argument("--architecture", choices=ARCH, default="amd64")
    parser.add_argument("--electron", type=Path, required=True)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.electron, args.output, args.architecture, disposable=args.disposable_test)
