"""Build the per-user Windows installer with a matching Ubuntu WSL backend."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import tarfile
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED


ROOT = Path(__file__).resolve().parents[1]
RELEASE = json.loads((ROOT / "desktop/electron-release.json").read_text())


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def compiler(output, sources, references, resource=None):
    framework = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    args = [str(framework), "/nologo", "/target:winexe", "/langversion:5", "/optimize+", f"/out:{output}"]
    args.extend(f"/reference:{name}.dll" for name in references)
    if resource:
        args.append(f"/resource:{resource},hcm-installer-payload")
    args.extend(str(ROOT / "packaging" / name) for name in sources)
    subprocess.run(args, check=True)


def stage_windows(runtime, stage, architecture, *, disposable=False):
    asset = f'electron-v{RELEASE["version"]}-win32-{architecture}.zip'
    if digest(runtime) != RELEASE["sha256"][asset]:
        raise ValueError("Electron distribution failed the pinned SHA-256 check.")
    host = stage / "host"
    host.mkdir()
    with ZipFile(runtime) as archive:
        for item in archive.infolist():
            relative = Path(item.filename)
            if (relative.is_absolute() or ".." in relative.parts or "\\" in item.filename or ":" in item.filename
                    or stat.S_ISLNK(item.external_attr >> 16)):
                raise ValueError("Unsupported entry in the pinned Windows distribution.")
            # Electron's version note collides with HCM's VERSION on NTFS.
            if relative.parts == ("version",):
                continue
            archive.extract(item, host)
    linux_builder = runpy.run_path(str(ROOT / "tools/build-deb.py"))
    linux_builder["stage_backend"](stage / "linux", disposable=disposable)
    for name in ("desktop", "hcm"):
        shutil.copytree(stage / "linux" / name, host / name)
    for name in ("VERSION", "hermes-config-manager-windows.ps1", "README.md", "NEWS.md", "LICENSE"):
        if (ROOT / name).is_file():
            shutil.copyfile(ROOT / name, host / name)

    compiler(host / "hcm-desktop.exe", ["WindowsPackageGuard.cs", "WindowsNativeOutput.cs", "WindowsDesktopEntry.cs"], [])
    guard = (ROOT / "packaging/hcm-package-guard").read_text().split("\ndef main():", 1)[0]
    transaction = (ROOT / "packaging/hcm-wsl-transaction.py").read_text()
    worker = guard + "\n" + transaction
    (host / "desktop/wsl-worker.py").write_bytes(worker.encode())
    manifest = host / "host-files.json"
    inventory = {file.relative_to(host).as_posix(): digest(file) for file in sorted(host.rglob("*")) if file.is_file()}
    manifest.write_text(json.dumps(inventory, sort_keys=True), encoding="utf-8")

    backend = stage / "linux/backend"
    backend_manifest = backend / "backend-files.json"
    inventory = {file.relative_to(backend).as_posix(): digest(file) for file in sorted(backend.rglob("*")) if file.is_file()}
    backend_manifest.write_text(json.dumps(inventory, sort_keys=True), encoding="utf-8")
    tar = stage / "backend.tar"
    with tarfile.open(tar, "w", format=tarfile.USTAR_FORMAT) as archive:
        for file in sorted(backend.rglob("*")):
            if file.is_file():
                relative = file.relative_to(backend)
                member = archive.gettarinfo(str(file), relative.as_posix())
                member.uid = member.gid = member.mtime = 0
                member.uname = member.gname = ""
                member.mode = 0o755 if relative.name in linux_builder["EXECUTABLES"] else 0o644
                with file.open("rb") as source:
                    archive.addfile(member, source)
    (stage / "pair.json").write_text(json.dumps({
        "host": digest(manifest),
        "linux": {"version": (ROOT / "VERSION").read_text().strip(), "manifest": digest(backend_manifest)},
        "archive": digest(tar),
    }, sort_keys=True), encoding="utf-8")
    (stage / "wsl-worker.py").write_bytes(worker.encode())
    controller = stage / "controller"
    controller.mkdir()
    (controller / "package.json").write_text('{"name":"hermes-container-manager-setup","main":"windows-installer.cjs"}\n')
    for name in ("windows-installer.cjs", "windows-install-selection.cjs"):
        shutil.copyfile(ROOT / "packaging" / name, controller / name)
    (stage / "desktop").mkdir()
    shutil.copyfile(ROOT / "desktop/wsl-registration.cjs", stage / "desktop/wsl-registration.cjs")
    # The registered entry contains only the controller, pair identity and a
    # list of runtime files to copy and verify under the exclusive host guard.
    removal = stage.parent / "remove.zip"
    with ZipFile(removal, "x", compression=ZIP_DEFLATED) as archive:
        for item in ("pair.json", "wsl-worker.py", "desktop/wsl-registration.cjs",
                     "controller/package.json", "controller/windows-installer.cjs",
                     "controller/windows-install-selection.cjs"):
            archive.write(stage / item, item)
        runtime_files = [f"{digest(file)} {file.relative_to(host).as_posix()}\n"
                         for file in sorted(host.rglob("*")) if file.is_file()
                         and file.relative_to(host).parts[0] not in {"desktop", "hcm", "host-files.json"}]
        archive.writestr("remove-runtime.txt", "".join(runtime_files))
    compiler(stage / "uninstall.exe", ["WindowsPackageGuard.cs", "WindowsInstallerEntry.cs"],
             ["System.Windows.Forms", "System.IO.Compression"], resource=removal)
    shutil.rmtree(stage / "linux")


def build(runtime, output, architecture, *, disposable=False):
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with tempfile.TemporaryDirectory(prefix="hcm-exe-") as note:
        staging = Path(note)
        stage = staging / "payload"
        stage.mkdir()
        stage_windows(runtime, stage, architecture, disposable=disposable)
        payload = staging / "install.zip"
        with ZipFile(payload, "x", compression=ZIP_DEFLATED, compresslevel=3) as archive:
            for file in sorted(stage.rglob("*")):
                if file.is_file():
                    archive.write(file, file.relative_to(stage))
        compiler(output, ["WindowsPackageGuard.cs", "WindowsInstallerEntry.cs"],
                 ["System.Windows.Forms", "System.IO.Compression"], resource=payload)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--disposable-test", action="store_true")
    parser.add_argument("--architecture", choices=("x64", "arm64"), default="x64")
    parser.add_argument("--electron", type=Path, required=True)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    build(args.electron, args.output, args.architecture, disposable=args.disposable_test)
