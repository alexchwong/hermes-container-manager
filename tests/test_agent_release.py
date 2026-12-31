import hashlib
import io
import json
import unittest
from unittest.mock import patch

from hcm import agent_release as agent


class ReleaseRequestTest(unittest.TestCase):
    def test_diagnostics_omit_private_transport_details(self):
        with (patch.object(agent, "HTTPSConnection") as connection,
              patch("sys.stderr", new_callable=io.StringIO) as log):
            response = connection.return_value.getresponse.return_value.__enter__.return_value
            response.status = 429
            with self.assertRaises(agent.ReleaseUnavailable):
                agent.discover()
            self.assertEqual(log.getvalue().strip(), "Agent verification (release): HTTP 429")
            response.status = 200
            response.read.return_value = b"x" * (agent.LIMIT + 1)
            with self.assertRaises(agent.ReleaseUnavailable):
                agent.discover()
            self.assertIn("response too large", log.getvalue())
            connection.return_value.request.side_effect = TimeoutError("private transport detail")
            with self.assertRaises(agent.ReleaseUnavailable):
                agent.discover()
            self.assertIn("socket timeout", log.getvalue())
            self.assertNotIn("private", log.getvalue())


class AgentReleaseTest(unittest.TestCase):
    def setUp(self):
        self.commit = "a" * 40
        self.tag_sha = "b" * 40
        self.attempt = "rc.2-v1.2.3"
        self.config = "sha256:" + "c" * 64
        self.release = dict(id=42, tag_name="v1.2.3", prerelease=False, draft=False)
        self.ref = dict(ref="refs/tags/v1.2.3", object=dict(type="tag", sha=self.tag_sha))
        self.receipt = dict(schema=1, releaseId=42, commit=self.commit, version="1.2.3", claimTag=self.attempt)
        self.manifest = dict(schemaVersion=2, mediaType=agent.MANIFESTS[0],
                             config=dict(mediaType=agent.CONFIGS[0], digest=self.config, size=350))
        self.child_raw, self.child_digest = self.encode(self.manifest)
        self.child = dict(mediaType=agent.MANIFESTS[0], digest=self.child_digest, size=len(self.child_raw),
                          platform=dict(os="linux", architecture="amd64"))
        self.children = [self.child, dict(self.child, platform=dict(os="linux", architecture="arm64", variant="v8"))]
        self.enterContext(patch.object(agent, "github", side_effect=self.fetch))
        self.request = self.enterContext(patch.object(agent, "request", side_effect=self.registry))
        self.machine = self.enterContext(patch.object(agent.platform, "machine", return_value="x86_64"))
        self.corrupt_manifest = None

    @staticmethod
    def encode(value):
        raw = json.dumps(value).encode()
        return raw, "sha256:" + hashlib.sha256(raw).hexdigest()

    def index(self):
        return self.encode(dict(schemaVersion=2, mediaType=agent.INDICES[0], manifests=self.children))

    def fetch(self, path):
        return {
            "/releases/latest": self.release,
            "/git/ref/tags/v1.2.3": self.ref,
            f"/git/tags/{self.tag_sha}": dict(sha=self.tag_sha, tag="v1.2.3",
                message=json.dumps({"dockerManifestDigest": self.index()[1], **self.receipt}),
                object=dict(type="commit", sha=self.commit)),
        }[path]

    def registry(self, host, path, headers=None):
        if host == "auth.docker.io":
            self.assertEqual(path, "/token?service=registry.docker.io&scope=repository:nousresearch/hermes-agent:pull")
            return b'{"token":"fixture"}', None
        self.assertEqual(host, "registry-1.docker.io")
        self.assertEqual(headers["Authorization"], "Bearer fixture")
        prefix = "/v2/nousresearch/hermes-agent/manifests/"
        return {prefix + self.attempt: self.index(), prefix + self.child_digest:
                self.corrupt_manifest or (self.child_raw, self.child_digest)}[path]

    def test_official_receipt_binds_architecture_manifest(self):
        for machine, arch in (("x86_64", "amd64"), ("aarch64", "arm64")):
            self.machine.return_value = machine
            self.assertEqual(agent.discover(), dict(version="1.2.3", commit=self.commit, releaseId=42,
                tagObject=self.tag_sha, tag=self.attempt, platform="linux/" + arch, indexDigest=self.index()[1],
                image="docker.io/nousresearch/hermes-agent@" + self.child_digest, configDigest=self.config))

    def test_invalid_release_or_receipt_never_reaches_registry(self):
        with patch.dict(self.release, tag_name="v0.9.99"), self.assertRaises(agent.ReleaseUnavailable):
            agent.discover()
        self.request.assert_not_called()
        for changes in (dict(releaseId=41), dict(commit="f" * 40), dict(claimTag="latest")):
            with self.subTest(changes=changes), patch.dict(self.receipt, changes), self.assertRaisesRegex(ValueError, "could not be verified"):
                agent.discover()
        with patch.dict(self.release, dict(prerelease=True)), self.assertRaises(ValueError):
            agent.discover()
        self.request.assert_not_called()

    def test_refuses_changed_index_ambiguous_platform_and_corrupt_child(self):
        with patch.dict(self.receipt, dict(dockerManifestDigest=self.config)), self.assertRaises(ValueError):
            agent.discover()
        with patch.object(self, "children", [self.child, self.child]), self.assertRaises(ValueError):
            agent.discover()
        for raw, digest in ((self.child_raw + b" ", self.child_digest), (self.child_raw, self.config)):
            with patch.object(self, "corrupt_manifest", (raw, digest)), self.assertRaises(ValueError):
                agent.discover()

    def test_registry_failure_is_reported_as_unavailable(self):
        self.request.side_effect = TimeoutError("private transport detail")
        with self.assertRaisesRegex(ValueError, "^" + agent.UNAVAILABLE.replace(".", r"\.") + "$"):
            agent.discover()
