"""Compare the actual four package payloads before accepting their checksums."""
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile


def compare(archive, expected, prefix=""):
    seen = set()
    for member in archive:
        name = member.name.removeprefix("./")
        if not name.startswith(prefix) or member.isdir():
            continue
        name = name[len(prefix):]
        if name not in expected and not name.startswith("managed-tools/"):
            continue
        if name in seen or not member.isfile() or name not in expected or member.size != len(expected[name]):
            raise ValueError(f"Unexpected managed payload entry {name}")
        if archive.extractfile(member).read() != expected[name]:
            raise ValueError(f"Managed payload differs for {name}")
        seen.add(name)
    if missing := expected.keys() - seen:
        raise ValueError(f"Missing managed payload entries {sorted(missing)}")


def check(packages, work):
    with tempfile.TemporaryDirectory(dir=work) as folder:
        source = Path(folder)
        (source / "packaging").mkdir()
        # Revalidate the public signature against the frozen checkout and pins.
        runpy.run_path("tools/build-managed-tools.py")["provision"](source)
        expected = {p.relative_to(source).as_posix(): p.read_bytes() for p in source.rglob("*") if p.is_file()}
        proof = "managed-tools-sha256.json"
        if (packages / proof).read_bytes() != expected["packaging/" + proof]:
            raise ValueError("Acceptance proof differs from the signed source inventory")
        for arch in ("x64", "arm64"):
            with tarfile.open(work / f"backend-{arch}.tar") as archive:
                compare(archive, expected)
        for arch in ("amd64", "arm64"):
            deb = packages / f"hermes-container-manager-ubuntu-{arch}.deb"
            with tempfile.TemporaryFile(dir=work) as stream:
                subprocess.run(["dpkg-deb", "--fsys-tarfile", deb], stdout=stream, check=True)
                stream.seek(0)
                with tarfile.open(fileobj=stream) as archive:
                    compare(archive, expected, "usr/lib/hermes-container-manager/backend/")


if __name__ == "__main__":
    check(Path("native"), Path(sys.argv[1]))
