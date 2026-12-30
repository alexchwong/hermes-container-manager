"""Read-only version checks and official Hermes Desktop release evidence."""
import base64
import http.client
import json
import platform
import re

from hcm.agent_release import SUPPORTED_VERSION, VERSION_REQUIRED
from hcm.confinement import private_text


RELEASE = r"[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}"
BUILD = RELEASE + r"(?:-[0-9]{1,9})?"
HERMES_ASSETS = "hermes-assets.nousresearch.com"
HERMES_RELEASE_PATH = "/repos/NousResearch/hermes-agent/releases/latest"


def hermes_version(checkout):
    try:
        if checkout.resolve(strict=True) != checkout:
            return None
        try:
            stamp = json.loads(private_text(checkout / "install-stamp.json", 16384).lstrip("\ufeff"))
            version = stamp.get("baseVersion") if isinstance(stamp, dict) else None
        except FileNotFoundError:
            cli = checkout / "hermes_cli"
            if cli.is_symlink():
                return None
            text = private_text(cli / "__init__.py", 65536)
            matches = re.findall(rf'''^__version__\s*=\s*['"]({RELEASE})['"]\s*$''', text, re.M)
            version = matches[0] if len(matches) == 1 else None
        if isinstance(version, str) and re.fullmatch(RELEASE, version) and version != "0.0.0":
            return version
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def fetch(host, path, method="GET"):
    connection = http.client.HTTPSConnection(host, timeout=5)
    try:
        connection.request(method, path, headers={"User-Agent": "Hermes-Config-Manager"})
        with connection.getresponse() as response:
            if method == "HEAD":
                return response.getheader("Location", "") if response.status in (302, 307) else ""
            if response.status == 200:
                body = response.read(262145)
                if len(body) <= 262144:
                    return body.decode("utf-8")
            raise ValueError("Release metadata unavailable. Check internet access and refresh the update check.")
    finally:
        connection.close()


def studio_release():
    arch = {"x86_64": "x64", "aarch64": "arm64"}.get(platform.machine())
    if arch:
        target = fetch("lmstudio.ai", f"/download/latest/linux/{arch}", "HEAD")
        match = re.fullmatch(rf"https://installers\.lmstudio\.ai(/linux/{arch}/({BUILD})/"
                             rf"LM-Studio-\2-{arch}\.AppImage)", target)
        if match:
            return match[2], match[1]
    return None, None


def official_hermes_release():
    data = json.loads(fetch("api.github.com", HERMES_RELEASE_PATH))
    if isinstance(data, dict) and data.get("prerelease") is False and data.get("draft") is False:
        match = re.fullmatch(rf"v?({RELEASE})", str(data.get("tag_name")))
        if match:
            return data, match[1]
    return None, None


def linux_desktop_package(arch, metadata):
    """Read the bounded, single-artifact subset of the official Linux feed."""
    failure = "The official Linux feed does not identify one matching Desktop package. Refresh the update check later."
    metadata = metadata.replace("\r\n", "\n")
    files = re.findall(r"(?ms)^files:[ \t]*\n(.*?)(?=^[A-Za-z][A-Za-z0-9]*:|\Z)", metadata)
    if len(files) != 1 or len(re.findall(r"(?m)^[ ]*- ", files[0])) != 1:
        raise ValueError(failure)

    def field(text, prefix, name):
        matches = list(re.finditer(rf"(?m)^{prefix}{name}:[ \t]*([^\n]*)$", text))
        if len(matches) != 1:
            raise ValueError(failure)
        match = matches[0]
        value = match[1].strip()
        if not value:
            # The upstream emitter can put long scalars on the next line.
            line = text[match.end() + 1:].partition("\n")[0]
            indent = len(match[0]) - len(match[0].lstrip(" "))
            if len(line) - len(line.lstrip(" ")) <= indent:
                raise ValueError(failure)
            value = line.strip()
        if value[:1] in ("'", '"') and len(value) >= 2 and value[-1] == value[0]:
            return value[1:-1]
        return value

    version = field(metadata, "", "version")
    if arch not in ("x86_64", "arm64") or not re.fullmatch(RELEASE, version):
        raise ValueError(failure)
    if not SUPPORTED_VERSION.fullmatch(version):
        raise ValueError(VERSION_REQUIRED)
    filename = f"HermesBundled-{version}-linux-{arch}.AppImage"
    url = field(files[0], r" *(?:- )?", "url")
    origin = f"https://{HERMES_ASSETS}"
    package = origin + url if url.startswith("/") else url
    digest = field(files[0], r" *(?:- )?", "sha512")
    size = field(files[0], r" *(?:- )?", "size")
    if (not re.fullmatch(rf"{re.escape(origin)}/releases/tag/[A-Za-z0-9_-][A-Za-z0-9_.-]*/{re.escape(filename)}", package)
            or field(metadata, "", "path") != url or field(metadata, "", "sha512") != digest
            or not re.fullmatch(r"[A-Za-z0-9+/]{86}==", digest)
            or base64.b64encode(base64.b64decode(digest)).decode("ascii") != digest
            or not re.fullmatch(r"[0-9]{1,10}", size) or not 0 < int(size) <= 2 * 1024**3):
        raise ValueError(failure)
    return {"version": version, "architecture": arch, "url": package, "sha512": digest, "size": int(size)}


def linux_desktop_release():
    arch = {"x86_64": "x86_64", "aarch64": "arm64"}.get(platform.machine())
    if not arch:
        raise ValueError("The upstream Linux Desktop is unavailable for this architecture.")
    feed_path = "/releases/linux/stable/stable-linux" + ("-arm64" if arch == "arm64" else "") + ".yml"
    return linux_desktop_package(arch, fetch(HERMES_ASSETS, feed_path))


class DesktopSuperseded(ValueError):
    """The stable feed has a verified newer Desktop release."""


def linux_desktop_repair_release(version):
    """Only the approved official feed can authorize a same-version repair."""
    if not isinstance(version, str) or not SUPPORTED_VERSION.fullmatch(version):
        raise ValueError(VERSION_REQUIRED)
    package = linux_desktop_release()
    if package["version"] != version:
        if comparison("hermes", version, package["version"]) == "Newer version available":
            raise DesktopSuperseded("No exact-version official Desktop metadata is available. Review the newer Desktop update separately.")
        raise ValueError("No exact-version official Desktop metadata is available.")
    return package


def latest(app):
    if app == "studio":
        return studio_release()[0]
    elif app == "hermes":
        return official_hermes_release()[1]
    return None


def comparison(app, installed, candidate):
    if not candidate:
        return "Check unavailable"
    if not installed:
        return "Installed version unknown"
    pattern = RELEASE if app == "hermes" else BUILD
    if all(isinstance(v, str) and re.fullmatch(pattern, v) for v in (installed, candidate)):
        local, remote = [tuple(map(int, re.split(r"[.-]", v))) for v in (installed, candidate)]
        if local[:3] != remote[:3] or len(local) == len(remote):
            return ("Newer version available" if local < remote else
                    "Installed version is newer" if local > remote else "Up to date")
    return "Comparison unavailable"


def check(app, installed):
    if app not in ("studio", "hermes"):
        raise ValueError("Unsupported application.")
    try:
        candidate = latest(app)
    except (OSError, ValueError, http.client.HTTPException, RecursionError):
        candidate = None
    return {"latest": candidate, "status": comparison(app, installed, candidate)}
