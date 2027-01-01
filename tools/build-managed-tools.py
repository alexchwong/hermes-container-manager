"""Build the exact independent Linux tools and their release checksum manifest."""
import argparse
import base64
import os
import subprocess
import tempfile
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


def provision(backend, *, disposable=False):
    packaging = backend / "packaging"
    proof = packaging / "managed-tools-sha256.json"
    inventory = build(backend / "managed-tools", proof)
    if disposable:
        # Never used by the candidate or release workflows.
        with tempfile.TemporaryDirectory() as tmp:
            private = Path(tmp) / "key"
            subprocess.run(["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048",
                            "-out", str(private)], check=True, stderr=subprocess.DEVNULL)
            pem = subprocess.check_output(["openssl", "pkey", "-in", str(private), "-pubout"]).decode().replace("\r\n", "\n")
            signature = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", str(private), str(proof)])
        key = hashlib.sha256(pem.encode()).hexdigest()
        keys = {key: pem}
    else:
        keys = json.loads((ROOT / "packaging/release-keys.json").read_text())
        key = os.environ.get("HCM_SIGNER")
        if not key or key not in keys or hashlib.sha256(keys[key].encode()).hexdigest() != key:
            raise ValueError("Provision a trusted release pin and the signature for this exact revision.")
        signature = base64.b64decode(os.environ["HCM_SIGNATURE"], validate=True)
        with tempfile.TemporaryDirectory() as tmp:
            public, sig = Path(tmp) / "public", Path(tmp) / "signature"
            public.write_bytes(keys[key].encode())
            sig.write_bytes(signature)
            subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(public),
                            "-signature", str(sig), str(proof)], check=True)
    envelope = {"inventory": inventory, "key": key, "signature": base64.b64encode(signature).decode()}
    proof.write_bytes(json.dumps(envelope, sort_keys=True, separators=(",", ":")).encode())
    (packaging / "hcm-managed-tools").write_bytes(render_bootstrap(keys, envelope))


def render_bootstrap(keys, envelope):
    source = (ROOT / "packaging/hcm-managed-tools").read_text()
    source = source.replace("TRUSTED_KEYS = {}", "TRUSTED_KEYS = " + repr(keys))
    source = source.replace("CANDIDATE = None", "CANDIDATE = " + repr(envelope))
    return source.encode()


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
        keys = json.loads((ROOT / "packaging/release-keys.json").read_text())
        if verify(raw, keys, expected["version"], expected["revision"]) != expected:
            raise ValueError("The signed inventory differs from the accepted source.")
        if arguments.bootstrap and arguments.bootstrap.read_bytes() != render_bootstrap(keys, json.loads(raw)):
            raise ValueError("The accepted verifier differs from the merged release.")
