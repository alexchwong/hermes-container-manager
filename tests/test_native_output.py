import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from hcm.desktop_session import session_tls
from hcm.native_output import CommittedInput, PortableExport, PublicationUncertain, publish
from hcm.privilege import write_record
from hcm.server import Handler, LocalServer


class NativeOutputTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.parent = self.root / "selected"
        self.parent.mkdir(mode=0o700)
        self.path = self.parent / "fixture.txt"
        info = self.parent.stat()
        self.identity = [str(info.st_dev), str(info.st_ino)]

    def test_publishes_exact_private_bytes_and_preserves_occupied_targets(self):
        data = b"fixture"
        digest = hashlib.sha256(data).hexdigest()
        self.assertEqual(publish(self.path, io.BytesIO(data), len(data), self.identity, digest), digest)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        with self.assertRaises(FileExistsError):
            publish(self.path, io.BytesIO(b"new"), 3, self.identity)
        self.assertEqual(self.path.read_bytes(), data)
        self.assertEqual(list(self.parent.iterdir()), [self.path])

    def test_full_volume_refuses_before_consuming_or_creating_output(self):
        data = io.BytesIO(b"fixture")
        full = SimpleNamespace(f_bavail=0, f_frsize=4096)
        with patch("hcm.native_output.os.fstatvfs", return_value=full):
            with self.assertRaisesRegex(ValueError, "enough free space"):
                publish(self.path, data, len(data.getvalue()), self.identity)
            with self.assertRaisesRegex(ValueError, "private ZIP staging"):
                PortableExport.stage("a" * 64, self.parent / "receipt", self.parent, 1)
        self.assertEqual(data.tell(), 0)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_refuses_unsafe_parent_mismatched_bytes_or_digest(self):
        link = self.root / "parent-link"
        link.symlink_to(self.parent, target_is_directory=True)
        with self.assertRaises(OSError):
            publish(link / self.path.name, io.BytesIO(b"a"), 1, self.identity)
        for data, size, digest in ((b"a", 2, None), (b"ab", 1, None), (b"a", 1, "0" * 64)):
            with self.subTest(data=data, size=size, digest=digest), self.assertRaises(ValueError):
                publish(self.path, io.BytesIO(data), size, self.identity, digest)
        self.assertEqual(list(self.parent.iterdir()), [])

    def test_rechecks_parent_and_refuses_a_target_created_during_transfer(self):
        path = self.path

        class Occupied(io.BytesIO):
            def read(self, size):
                path.write_bytes(b"other file")
                return super().read(size)

        with self.assertRaises(FileExistsError):
            publish(path, Occupied(b"a"), 1, self.identity)
        self.assertEqual(path.read_bytes(), b"other file")
        path.unlink()
        old = self.root / "original"
        parent = self.parent

        class Replaced(io.BytesIO):
            def read(self, size):
                if not old.exists():
                    parent.rename(old)
                    parent.mkdir(mode=0o700)
                return super().read(size)

        with self.assertRaises(ValueError):
            publish(path, Replaced(b"a"), 1, self.identity)
        self.assertEqual(list(parent.iterdir()), [])
        self.assertEqual(list(old.iterdir()), [])

    def test_if_directory_sync_fails_preserve_the_newly_published_file(self):
        parent = self.parent.stat()
        original = os.fsync

        def sync(descriptor):
            if os.path.samestat(parent, os.fstat(descriptor)):
                raise OSError("simulated directory sync failure")
            original(descriptor)

        with patch("hcm.native_output.os.fsync", side_effect=sync), self.assertRaises(PublicationUncertain):
            publish(self.path, io.BytesIO(b"a"), 1, self.identity)
        self.assertEqual(self.path.read_bytes(), b"a")

    def test_private_stream_requires_completion_even_after_all_bytes_arrive(self):
        data = b"fixture"
        digest = hashlib.sha256(data).hexdigest()
        for trailer in (b"", b"0" * 64 + b"\n", digest.encode() + b"\ntrailing"):
            with self.subTest(trailer=trailer), self.assertRaises(ValueError):
                publish(self.path, CommittedInput(io.BytesIO(data + trailer), len(data)), len(data), self.identity)
        self.assertFalse(self.path.exists())
        source = CommittedInput(io.BytesIO(data + digest.encode() + b"\n"), len(data))
        self.assertEqual(publish(self.path, source, len(data), self.identity), digest)
        self.assertEqual(self.path.read_bytes(), data)

    def test_owner_publisher_uses_private_framed_input(self):
        data = b"fixture from the private stream"
        digest = hashlib.sha256(data).hexdigest()
        header = json.dumps({"path": str(self.path), "length": str(len(data)),
                             "parent": self.identity, "digest": None}).encode() + b"\n"
        run = subprocess.run([sys.executable, "-m", "hcm.native_output"],
                             input=header + data + digest.encode() + b"\n", capture_output=True, timeout=5)
        self.assertEqual(run.returncode, 0)
        self.assertEqual(json.loads(run.stdout), {"status": "saved", "digest": digest})
        self.assertEqual(self.path.read_bytes(), data)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the pinned download transport")
    def test_portable_export_has_a_one_use_receipt_and_a_separate_publication_result(self):
        state = self.root / "state"
        state.mkdir(mode=0o700)
        data = b"protected encrypted ZIP fixture"
        digest = hashlib.sha256(data).hexdigest()
        reference = "a" * 64
        context, pin = session_tls()
        server = self.enterContext(LocalServer(self.root, state, "Native Ubuntu", desktop_tls=context))
        listener = threading.Thread(target=server.serve_forever)
        listener.start()
        self.addCleanup(listener.join, 3)
        self.addCleanup(server.shutdown)
        record = state / "terminal-result.json"
        transfer = PortableExport.stage(reference, record, state, len(data))
        server.native_export = transfer
        transfer.file.write(data)
        transfer.file.flush()
        write_record(record, {"status": "verified", "nativeExport": reference,
                              "portable": {"id": "b" * 32, "size": len(data), "digest": digest, "exported": False}})
        transfer.ready.set()
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { receivePortableExport, sessionRequest } = require('./desktop/session-request.cjs');
const {session, reference, digest, length} = JSON.parse(fs.readFileSync(0, 'utf8'));
function output(size, source) {
    assert.equal(size, BigInt(length));
    assert.equal(source, digest);
    const chunks = [];
    return {write(bytes) { chunks.push(bytes); }, abort() {}, finish() {
        assert.equal(Buffer.concat(chunks).toString('utf8'), 'protected encrypted ZIP fixture');
        return {status: 'saved'};
    }};
}
(async () => {
    const bad = await receivePortableExport(session, 'c'.repeat(64), output);
    assert.equal(bad.status, 409);
    const received = await receivePortableExport(session, reference, output);
    assert.deepEqual(received, {status: 200, payload: {status: 'saved'}});
    assert.equal((await receivePortableExport(session, reference, output)).status, 409);
    const outcome = await sessionRequest(session, '/api/transfers/published', {reference, status: 'saved'});
    assert.deepEqual(outcome, {status: 200, payload: {status: 'recorded'}});
})().catch((error) => { process.stderr.write(error.stack); process.exitCode = 1; });
"""
        run = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=15,
                             input=json.dumps({"session": {"port": server.server_port, "token": server.token,
                                                          "certificateSha256": pin},
                                               "reference": reference, "digest": digest, "length": len(data)}))
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertTrue(json.loads(record.read_text())["portable"]["exported"])
        self.assertIsNone(server.native_export)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the pinned download transport")
    def test_pinned_download_checks_source_and_never_commits_a_short_body(self):
        proof = "a" * 64
        data = b"fixture output"

        class FixtureDownload(Handler):
            def do_GET(self):
                if not self.allowed(api=True):
                    self.reply(403, {"error": "Invalid fixture session."})
                    return
                self.reply_headers(200, len(data), "application/octet-stream")
                self.send_header("X-HCM-Source", proof)
                self.end_headers()
                self.wfile.write(data[:-1] if self.path.endswith("short.txt") else data)

        context, pin = session_tls()
        server = self.enterContext(LocalServer(self.root, self.root / "state", "Native Ubuntu",
                                               desktop_tls=context, request_handler=FixtureDownload))
        listener = threading.Thread(target=server.serve_forever)
        listener.start()
        self.addCleanup(listener.join, 3)
        self.addCleanup(server.shutdown)
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { receiveStoreDownload } = require('./desktop/session-request.cjs');
const session = JSON.parse(fs.readFileSync(0, 'utf8'));
let opened = 0, saved = 0;
function open(length) {
    assert.equal(length, Buffer.byteLength('fixture output'));
    opened++;
    const parts = [];
    return {write(bytes) { parts.push(bytes); }, abort() { return {status: 'refused'}; },
        finish() { saved++; return {text: Buffer.concat(parts).toString('utf8')}; }};
}
(async () => {
    const proof = 'a'.repeat(64);
    const correct = await receiveStoreDownload(session, 'library', 'file.txt', proof, open);
    assert.deepEqual(correct, {status: 200, payload: {text: 'fixture output'}});
    await assert.rejects(receiveStoreDownload(session, 'library', 'file.txt', 'b'.repeat(64), open), /source changed/);
    await assert.rejects(receiveStoreDownload(session, 'library', 'short.txt', proof, open), /ended early/);
    assert.equal(opened, 2);
    assert.equal(saved, 1);
})().catch((error) => { process.stderr.write(error.message); process.exitCode = 1; });
"""
        run = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=10,
                             input=json.dumps({"port": server.server_port, "token": server.token, "certificateSha256": pin}))
        self.assertEqual(run.returncode, 0, run.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node is required for the pinned archive transport")
    def test_pinned_archive_streams_only_the_requested_zip(self):
        data = b"fixture zip bytes"
        digest = hashlib.sha256(data).hexdigest()
        archive = "folder-records-1700000000-" + digest + ".zip"
        selection = {"items": [{"path": "records.txt"}]}

        class FixtureArchive(Handler):
            def send_archive(self):
                self.reply_headers(200, len(data), "application/zip")
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.allowed(api=True) and self.path == "/api/files/folder-zip?store=library&path=" + archive:
                    self.send_archive()
                else:
                    self.reply(403, {"error": "Invalid fixture download."})

            def do_POST(self):
                if (self.allowed(api=True) and self.path == "/api/files/archive?store=safe&path=" and
                        json.loads(self.rfile.read(int(self.headers["Content-Length"]))) == selection):
                    self.send_archive()
                else:
                    self.reply(403, {"error": "Invalid fixture archive selection."})

        context, pin = session_tls()
        server = self.enterContext(LocalServer(self.root, self.root / "state", "Native Ubuntu",
                                               desktop_tls=context, request_handler=FixtureArchive))
        listener = threading.Thread(target=server.serve_forever)
        listener.start()
        self.addCleanup(listener.join, 3)
        self.addCleanup(server.shutdown)
        script = """
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { receiveStoreArchive } = require('./desktop/session-request.cjs');
const { session, archive, selection, digest } = JSON.parse(fs.readFileSync(0, 'utf8'));
function output(expected) {
    return (length, expectedDigest) => {
        assert.equal(length, Buffer.byteLength('fixture zip bytes'));
        assert.equal(expectedDigest, expected);
        const parts = [];
        return {
            write(bytes) { parts.push(bytes); },
            abort() {},
            finish() { return Buffer.concat(parts).toString('utf8'); },
        };
    };
}
(async () => {
    const selected = await receiveStoreArchive(session, 'safe', undefined, selection, output());
    assert.deepEqual(selected, {status: 200, payload: 'fixture zip bytes'});
    const retained = await receiveStoreArchive(session, 'library', archive, undefined, output(digest));
    assert.deepEqual(retained, selected);
    await assert.rejects(receiveStoreArchive(session, 'imports', archive, undefined, output()), /current store/);
    await assert.rejects(receiveStoreArchive(session, 'library', '../' + archive, undefined, output()), /current store/);
    await assert.rejects(receiveStoreArchive(session, 'safe', undefined, {items: []}, output()), /1 and 100/);
})().catch((error) => { process.stderr.write(error.stack); process.exitCode = 1; });
"""
        run = subprocess.run(["node", "-e", script], text=True, capture_output=True, timeout=10,
                             input=json.dumps({"session": {"port": server.server_port, "token": server.token,
                                                          "certificateSha256": pin},
                                               "selection": selection, "archive": archive, "digest": digest}))
        self.assertEqual(run.returncode, 0, run.stderr)
