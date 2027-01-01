import base64
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from zipfile import ZipFile

from hcm import backup_envelope
from hcm.desktop_client import HERMES_ASSETS
from hcm.desktop_session import session_tls
from hcm.native_input import (
    file_identity, input_length, local_input, reviewed_key, send_input, streamed_input,
    terminal_input, transfer_listener,
)
from hcm.server import LocalServer


class NativeInputTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state = self.root / "state"
        self.state.mkdir(mode=0o700)

    def test_length_parser_and_owner_only_descriptor(self):
        self.assertEqual(input_length(str(2**63 - 1), "portable-zip"), 2**63 - 1)
        self.assertEqual(input_length(str(2 * 1024**3), "appimage"), 2 * 1024**3)
        for raw, consumer in (("0", "appimage"), ("+8", "backup-key"), ("01", "backup-key"),
                              ("1025", "backup-key"), (str(2**63), "portable-zip"), ("1", "unknown")):
            with self.subTest(raw=raw, consumer=consumer), self.assertRaises(ValueError):
                input_length(raw, consumer)
        key = self.root / "fixture.key"
        key.write_bytes(b"fixture")
        key.chmod(0o600)
        entry = local_input("backup-key", key.name, "7", str(key), file_identity(key.stat()))
        with entry.open() as stream:
            self.assertEqual(stream.read(), b"fixture")
        key.chmod(0o644)
        with self.assertRaises(ValueError):
            local_input("backup-key", key.name, "7", str(key), file_identity(key.stat()))
        with self.assertRaises(ValueError), entry.open():
            self.fail("The prior selection must be refused after a mode change.")
        linked = self.state / "linked"
        linked.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(OSError):
            local_input("backup-key", key.name, "7", str(linked / key.name), file_identity(key.stat()))

    def test_windows_stream_reserves_room_for_staging_and_scratch_before_reading(self):
        data = b"exact bytes"
        proof = hashlib.sha256(data).hexdigest().encode("ascii") + b"\n"
        body = io.BytesIO(data + proof)
        scratch = len(data) + 64 * 1024**2
        space = SimpleNamespace(f_bavail=len(data) + scratch - 1, f_frsize=1)
        with patch("hcm.native_input.os.fstatvfs", return_value=space):
            with self.assertRaisesRegex(ValueError, "available space"):
                streamed_input("portable-zip", "fixture.zip", str(len(data)), body, self.state, lambda: body.read(1),
                               required_space=scratch)
            self.assertEqual(body.tell(), 0)
            self.assertEqual(list(self.state.iterdir()), [])
            space.f_bavail += 1
            selected = streamed_input("portable-zip", "fixture.zip", str(len(data)), body, self.state, lambda: body.read(1),
                                      required_space=scratch)
            self.addCleanup(selected.close)
            with selected.open() as staged:
                self.assertEqual(staged.read(), data)
            self.assertEqual(list(self.state.iterdir()), [])

    def test_terminal_receives_a_read_only_descriptor_for_the_selected_zip(self):
        path = self.root / "external.zip"
        path.write_bytes(b"private fixture")
        selected = local_input("portable-zip", path.name, str(path.stat().st_size), str(path),
                               file_identity(path.stat()))
        code = "e" * 64
        with transfer_listener(code) as listener, selected.open() as source:
            thread = threading.Thread(target=send_input, args=(listener, source))
            thread.start()
            try:
                with terminal_input(code) as (reviewed, key, proof):
                    self.assertIsNone(key)
                    self.assertIsNone(proof)
                    self.assertEqual(reviewed.read(), b"private fixture")
                    with self.assertRaises(OSError):
                        os.write(reviewed.fileno(), b"x")
            finally:
                thread.join(3)
            self.assertFalse(thread.is_alive())

    def test_terminal_backup_key_is_separate_and_bound_to_reviewed_bytes(self):
        archive = self.root / "external.zip"
        archive.write_bytes(b"archive")
        key_file = self.root / "key.json"
        key_id = "a" * 32
        key_file.write_text(json.dumps({"format": 1, "id": key_id, "key": "b" * 64}))
        key_file.chmod(0o600)
        code = "f" * 64
        with transfer_listener(code) as listener, archive.open("rb") as source, key_file.open("rb") as key:
            raw, proof = reviewed_key(key, key_id)
            thread = threading.Thread(target=send_input, args=(listener, source, key, proof))
            thread.start()
            try:
                with terminal_input(code) as (received_archive, received_key, received_proof):
                    self.assertEqual(received_archive.read(), b"archive")
                    self.assertEqual(reviewed_key(received_key, key_id, received_proof), (raw, proof))
                    with self.assertRaises(ValueError):
                        reviewed_key(received_key, key_id, "d" * 64)
            finally:
                thread.join(3)
            self.assertFalse(thread.is_alive())

    @unittest.skipUnless(shutil.which("node"), "Node is required for the pinned transfer transport")
    def test_backup_key_import_requires_the_matching_live_zip_review(self):
        key_id = "a" * 32
        summary = {"format": backup_envelope.FORMAT, "id": "b" * 32, "created": 0, "owner": "fixture",
                   "versions": {"hcm": "0.1.0-dev", "agent": "1.0.0", "desktop": None},
                   "profiles": {"cloud": [], "local": []}, "areas": dict.fromkeys(backup_envelope.AREAS, 0),
                   "excluded": 0, "dropped": 0, "returns": backup_envelope.RETURN_CHANGES,
                   "signIns": [], "keyId": key_id}
        archive = self.root / "fixture.zip"
        with ZipFile(archive, "w") as zip_file:
            zip_file.writestr("about.json", json.dumps(summary))
            zip_file.writestr("data.zip.gpg", b"fixture only")
        context, pin = session_tls()
        server = self.enterContext(LocalServer(self.root, self.state, "Ubuntu WSL2", desktop_tls=context))
        self.enterContext(patch("hcm.server.privileged_terminal", return_value="/usr/bin/xterm"))
        listener = threading.Thread(target=server.serve_forever)
        listener.start()
        self.addCleanup(listener.join, 3)
        self.addCleanup(server.shutdown)
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const {importBackupKey, importPortableZip, sessionRequest} = require('./desktop/session-request.cjs');
const {session, path, keyId} = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
const post = (route, body) => sessionRequest(session, '/api/' + route, body);
const operation = 'portable-inspect';
const archive = 'a'.repeat(64);
async function upload(reference, review, id) {
    const bytes = Buffer.from(JSON.stringify({format: 1, id, key: 'c'.repeat(64)}));
    try {
        return await importBackupKey(session, reference.repeat(64), operation, 'fixture.json',
            {bytes, size: bytes.length, review});
    } finally {
        bytes.fill(0);
    }
}
async function main() {
    const handle = await fs.open(path, 'r');
    try {
        assert.equal((await importPortableZip(session, archive, operation, 'fixture.zip',
            {handle, size: (await handle.stat()).size, unchanged: async () => true})).status, 201);
    } finally {
        await handle.close();
    }
    const result = await post('managed/plan', {operation, source: archive});
    assert.equal(result.status, 200, JSON.stringify(result));
    const plan = result.payload;
    assert.equal(plan.nativeKeyRequired, true);
    assert.equal((await upload('b', 'f'.repeat(64), keyId)).status, 409);
    assert.equal((await upload('c', plan.code, 'd'.repeat(32))).status, 409);
    assert.deepEqual(await upload('d', plan.code, keyId), {status: 201, payload: {status: 'selected'}});
    assert.equal((await post('transfers/discard', {reference: archive})).status, 200);
    assert.equal((await upload('e', plan.code, keyId)).status, 409);
}
main().catch((error) => { process.stderr.write(error.stack); process.exitCode = 1; });
"""
        result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=15,
                                input=json.dumps({"session": {"port": server.server_port, "token": server.token,
                                                             "certificateSha256": pin},
                                                  "path": str(archive), "keyId": key_id}))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(server.native_inputs, {})

    @unittest.skipUnless(shutil.which("node"), "Node is required for the pinned transfer transport")
    def test_appimage_transfer_is_bound_to_review_and_single_use(self):
        data = b"exact official fixture bytes"
        architecture = "arm64" if os.uname().machine == "aarch64" else "x86_64"
        name = f"HermesBundled-1.10.0-linux-{architecture}.AppImage"
        file = self.root / name
        file.write_bytes(data)
        release = {"version": "1.10.0", "architecture": architecture, "size": len(data),
                   "sha512": base64.b64encode(hashlib.sha512(data).digest()).decode(),
                   "url": f"https://{HERMES_ASSETS}/releases/tag/v1.10.0/{name}"}
        self.enterContext(patch("hcm.server.versions.linux_desktop_release", return_value=release))
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const { importAppImage, sessionRequest } = require('./desktop/session-request.cjs');
const { session, name, path, size, identity, streaming } = JSON.parse(require('node:fs').readFileSync(0, 'utf8'));
async function main() {
    const handle = streaming ? await fs.open(path, 'r') : undefined;
    const selection = {path, size, identity, handle, unchanged: async () => true};
    const reference = 'a'.repeat(64);
    const post = (route, body) => sessionRequest(session, '/api/' + route, body);
    try {
        const selected = await importAppImage(session, reference, 'install', name, selection);
        assert.deepEqual(selected, {status: 201, payload: {status: 'selected'}});
        assert.equal((await post('desktop/plan', {operation: 'update', source: reference})).status, 409);
        assert.equal((await post('desktop/plan', {operation: 'install', source: path})).status, 409);
        const plan = await post('desktop/plan', {operation: 'install', source: reference});
        assert.equal(plan.status, 200, JSON.stringify(plan));
        assert.equal(plan.payload.source, reference);
        assert.ok(!JSON.stringify(plan).includes(path));
        assert.equal((await post('transfers/discard', {reference})).status, 200);
        assert.equal((await post('desktop/apply', {code: plan.payload.code})).status, 409);
        const replay = await importAppImage(session, reference, 'install', name, selection)
            .catch((error) => {
                assert.ok(['EPIPE', 'ECONNRESET'].includes(error.code), error.message);
                return {status: 409};
            });
        assert.equal(replay.status, 409);
        if (!streaming) {
            const stale = 'b'.repeat(64);
            assert.equal((await importAppImage(session, stale, 'install', name, selection)).status, 201);
            await fs.writeFile(path, Buffer.alloc(size));
            assert.equal((await post('desktop/plan', {operation: 'install', source: stale})).status, 409);
        }
    } finally {
        await handle?.close();
    }
}
main().catch((error) => { process.stderr.write(error.stack); process.exitCode = 1; });
"""
        for streaming, platform in ((True, "Ubuntu WSL2"), (False, "Native Ubuntu")):
            with self.subTest(platform=platform):
                context, pin = session_tls()
                server = self.enterContext(LocalServer(self.root, self.state, platform, desktop_tls=context))
                listener = threading.Thread(target=server.serve_forever)
                listener.start()
                self.addCleanup(listener.join, 3)
                self.addCleanup(server.shutdown)
                result = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=15,
                                        input=json.dumps({"session": {"port": server.server_port, "token": server.token,
                                                                     "certificateSha256": pin},
                                                          "name": name, "path": str(file), "size": len(data),
                                                          "identity": file_identity(file.stat()), "streaming": streaming}))
                self.assertEqual(result.returncode, 0, result.stderr)
