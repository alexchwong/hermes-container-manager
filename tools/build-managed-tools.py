"""Build the exact independent Linux tools and their release checksum manifest."""
import argparse
import subprocess
import hashlib
import json
from pathlib import Path
import runpy
import shutil


ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = runpy.run_path(str(ROOT / "tools/build-zip.py"))["MANIFEST"]


def build(directory, manifest, *, revision=None):
    directory.mkdir()
    files = {}
    for name in PAYLOAD:
        if name != "VERSION" and not (name.startswith("hcm/") and (name.endswith(".py") or name.endswith(".png"))):
            continue
        source = ROOT / name
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"Invalid managed tools source file {name}")
        destination = directory / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        files[name] = hashlib.sha256(destination.read_bytes()).hexdigest()
    version = (directory / "VERSION").read_text().strip()
    inventory = {"project": "alexchwong/hermes-container-manager", "version": version,
                 "revision": revision or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
                 "service": files["hcm/managed_service.py"], "files": files}
    raw = json.dumps(inventory, sort_keys=True, separators=(",", ":")).encode()
    manifest.write_bytes(raw)
    return inventory


def provision(backend):
    packaging = backend / "packaging"
    inventory = build(backend / "managed-tools", packaging / "managed-tools-sha256.json")
    (packaging / "hcm-managed-tools").write_bytes(render_bootstrap(inventory))


def render_bootstrap(inventory):
    source = (ROOT / "packaging/hcm-managed-tools").read_text()
    return source.replace("CANDIDATE = None", "CANDIDATE = " + repr(inventory)).encode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--revision")
    parser.add_argument("--bootstrap", type=Path)
    parser.add_argument("--check", type=Path)
    parser.add_argument("directory", type=Path)
    parser.add_argument("manifest", type=Path)
    arguments = parser.parse_args()
    expected = build(arguments.directory, arguments.manifest, revision=arguments.revision)
    if arguments.check:
        raw = arguments.check.read_bytes()
        verify = runpy.run_path(str(ROOT / "packaging/hcm-managed-tools"))["authenticate"]
        if verify(raw, expected["version"], expected["revision"]) != expected:
            raise ValueError("The packaged inventory differs from the accepted source.")
        if arguments.bootstrap and arguments.bootstrap.read_bytes() != render_bootstrap(expected):
            raise ValueError("The accepted verifier differs from the merged release.")
