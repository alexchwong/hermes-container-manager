"""Build the exact independent Linux tools and their release checksum manifest."""
import argparse
import hashlib
import json
from pathlib import Path
import runpy
import shutil


ROOT = Path(__file__).resolve().parents[1]
PAYLOAD = runpy.run_path(str(ROOT / "tools/build-zip.py"))["MANIFEST"]


def build(directory, manifest):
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
    with manifest.open("x", encoding="utf-8", newline="\n") as output:
        json.dump({"files": files, "version": version}, output, sort_keys=True, separators=(",", ":"))
        output.write("\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("directory", type=Path)
    parser.add_argument("manifest", type=Path)
    arguments = parser.parse_args()
    build(arguments.directory, arguments.manifest)
