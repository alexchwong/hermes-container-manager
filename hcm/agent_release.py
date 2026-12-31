"""Verify the official Agent release receipt against Docker Hub, without pulling."""

import hashlib
from http.client import HTTPSConnection, HTTPException
import json
import platform
import re
import sys
import time

REPOSITORY = "nousresearch/hermes-agent"
IMAGE = "docker.io/" + REPOSITORY
GITHUB = "api.github.com"
API = "/repos/NousResearch/hermes-agent"
INDICES = ("application/vnd.oci.image.index.v1+json", "application/vnd.docker.distribution.manifest.list.v2+json")
MANIFESTS = ("application/vnd.oci.image.manifest.v1+json", "application/vnd.docker.distribution.manifest.v2+json")
CONFIGS = ("application/vnd.oci.image.config.v1+json", "application/vnd.docker.container.image.v1+json")
LIMIT = 1024 * 1024
UNAVAILABLE = "The official stable Hermes Agent image could not be verified. Check registry and release access, then try again."
CHANGED = "The official Agent release changed. Check releases and review the current candidate again."
SUPPORTED_VERSION = re.compile(r"[1-9][0-9]{0,8}\.[0-9]{1,9}\.[0-9]{1,9}")
VERSION_REQUIRED = "Managed Hermes requires an official release at version 1.0.0 or later."


class ReleaseUnavailable(ValueError):
    """Official discovery could not establish the latest stable image."""


class ReleaseChanged(ValueError):
    """The reviewed release is no longer current."""


def identity(value):
    if (not isinstance(value, dict) or set(value) != {"version", "commit", "releaseId", "tagObject", "tag",
                                                       "platform", "indexDigest", "image", "configDigest"}
            or not isinstance(value["version"], str) or not SUPPORTED_VERSION.fullmatch(value["version"])
            or not git_sha(value["commit"]) or not git_sha(value["tagObject"])
            or type(value["releaseId"]) is not int or value["releaseId"] <= 0
            or not isinstance(value["tag"], str)
            or not re.fullmatch(rf"rc\.[1-9][0-9]{{0,5}}-v{re.escape(value['version'])}", value["tag"])
            or value["platform"] != host_platform() or not digest(value["indexDigest"])
            or not isinstance(value["image"], str) or not value["image"].startswith(IMAGE + "@")
            or not digest(value["image"].split("@", 1)[1]) or not digest(value["configDigest"])):
        raise ValueError(UNAVAILABLE)
    return value


def host_platform():
    return {"x86_64": "linux/amd64", "aarch64": "linux/arm64"}.get(platform.machine())


def review(value):
    if identity(value) != discover():
        raise ReleaseChanged(CHANGED)
    return value


def image_ids(receipt):
    """Docker can identify the verified image by its config or child manifest."""
    return {receipt["configDigest"], receipt["image"].split("@", 1)[1]} - {receipt.get("indexDigest")}


def github(path):
    return document(request(GITHUB, API + path)[0])


def digest(value):
    return isinstance(value, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", value) is not None


def git_sha(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{40}", value) is not None


def document(raw):
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError(UNAVAILABLE)
    return value


def request(host, path, headers=None):
    stage = "registry manifest"
    if host == GITHUB:
        stage = "release" if path.startswith(API + "/releases") else "tag"
    elif host == "auth.docker.io":
        stage = "registry authentication"
    started = time.monotonic()
    connection = HTTPSConnection(host, timeout=5)
    try:
        connection.request("GET", path, headers={"User-Agent": "Hermes-Config-Manager", **(headers or {})})
        with connection.getresponse() as response:
            if response.status == 200:
                raw = response.read(LIMIT + 1)
                if len(raw) <= LIMIT:
                    return raw, response.getheader("Docker-Content-Digest")
                reason = "response too large"
            else:
                reason = f"HTTP {response.status}"
        print(f"Agent verification ({stage}): {reason}", file=sys.stderr)
        raise ValueError(UNAVAILABLE)
    except (OSError, HTTPException) as error:
        reason = "transport error"
        if isinstance(error, TimeoutError):
            reason = f"5s socket timeout after {time.monotonic() - started:.1f}s"
        print(f"Agent verification ({stage}): {reason}", file=sys.stderr)
        raise
    finally:
        connection.close()


def descriptor(value, types):
    return (isinstance(value, dict) and value.get("mediaType") in types and digest(value.get("digest"))
            and type(value.get("size")) is int and 0 < value["size"] <= LIMIT and not value.get("urls"))


def registry_manifest(token, reference, expected, media_types, size=None):
    raw, header = request("registry-1.docker.io", f"/v2/{REPOSITORY}/manifests/{reference}",
                          {"Authorization": "Bearer " + token, "Accept": ", ".join(media_types)})
    if header != expected or "sha256:" + hashlib.sha256(raw).hexdigest() != expected or (
            size is not None and len(raw) != size):
        raise ValueError(UNAVAILABLE)
    value = document(raw)
    if value.get("schemaVersion") != 2 or value.get("mediaType") not in media_types:
        raise ValueError(UNAVAILABLE)
    return value


def discover():
    """Return reviewable identity only. Re-run and compare before a privileged pull."""
    try:
        return _discover()
    except (OSError, HTTPException, ValueError, TypeError, RecursionError) as error:
        raise ReleaseUnavailable(UNAVAILABLE) from error


def _discover():
    platform_name = host_platform()
    release = github("/releases/latest")
    tag_name = release.get("tag_name")
    version = tag_name[1:] if isinstance(tag_name, str) and tag_name.startswith("v") else ""
    if (not platform_name or not SUPPORTED_VERSION.fullmatch(version) or release.get("draft") is not False
            or release.get("prerelease") is not False or type(release.get("id")) is not int):
        raise ValueError(UNAVAILABLE)
    arch = platform_name.split("/")[1]
    ref = github(f"/git/ref/tags/v{version}")
    tag_object = ref.get("object")
    if (ref.get("ref") != f"refs/tags/v{version}" or not isinstance(tag_object, dict)
            or tag_object.get("type") != "tag" or not git_sha(tag_object.get("sha"))):
        raise ValueError(UNAVAILABLE)
    tag_sha = tag_object["sha"]
    tag = github(f"/git/tags/{tag_sha}")
    commit = tag.get("object")
    if (tag.get("sha") != tag_sha or tag.get("tag") != f"v{version}" or not isinstance(commit, dict)
            or commit.get("type") != "commit" or not git_sha(commit.get("sha"))):
        raise ValueError(UNAVAILABLE)
    receipt = document(tag.get("message"))
    index_digest = receipt.get("dockerManifestDigest")
    attempt = receipt.get("claimTag")
    if (type(receipt.get("schema")) is not int or receipt["schema"] != 1 or receipt.get("version") != version
            or receipt.get("releaseId") != release["id"] or receipt.get("commit") != commit["sha"]
            or not digest(index_digest) or not isinstance(attempt, str)
            or not re.fullmatch(rf"rc\.[1-9][0-9]{{0,5}}-v{re.escape(version)}", attempt)):
        raise ValueError(UNAVAILABLE)
    token = document(request("auth.docker.io", f"/token?service=registry.docker.io&scope=repository:{REPOSITORY}:pull")[0]).get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,16384}", token):
        raise ValueError(UNAVAILABLE)
    index = registry_manifest(token, attempt, index_digest, INDICES)
    children = index.get("manifests")
    if not isinstance(children, list) or not 1 <= len(children) <= 32:
        raise ValueError(UNAVAILABLE)
    matching = [row for row in children if isinstance(row, dict) and isinstance(row.get("platform"), dict)
                and row["platform"].get("os") == "linux" and row["platform"].get("architecture") == arch]
    if len(matching) != 1 or not descriptor(matching[0], MANIFESTS):
        raise ValueError(UNAVAILABLE)
    child = matching[0]
    if child["platform"].get("variant") not in ((None, "v8") if arch == "arm64" else (None, "v1")):
        raise ValueError(UNAVAILABLE)
    manifest = registry_manifest(token, child["digest"], child["digest"], MANIFESTS, child["size"])
    if manifest["mediaType"] != child["mediaType"] or not descriptor(manifest.get("config"), CONFIGS):
        raise ValueError(UNAVAILABLE)
    return identity({"version": version, "commit": commit["sha"], "releaseId": release["id"], "tagObject": tag_sha,
            "tag": attempt, "platform": "linux/" + arch, "indexDigest": index_digest,
            "image": IMAGE + "@" + child["digest"], "configDigest": manifest["config"]["digest"]})
