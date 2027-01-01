"""Download and verify one of the repository's pinned Electron distributions."""
import argparse
import hashlib
import json
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, build_opener


ROOT = Path(__file__).resolve().parents[1]
RELEASE = json.loads((ROOT / "desktop/electron-release.json").read_text())


class OfficialElectronRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, status, message, headers, target):
        url = urlsplit(target)
        if url.scheme != "https" or url.netloc not in {"release-assets.githubusercontent.com",
                                                       "objects.githubusercontent.com"} or url.fragment:
            raise ValueError("Electron redirected outside its official release storage.")
        return super().redirect_request(request, response, status, message, headers, target)


def download(platform, output):
    asset = f'electron-v{RELEASE["version"]}-{platform}.zip'
    expected = RELEASE["sha256"][asset]
    url = f'https://github.com/electron/electron/releases/download/v{RELEASE["version"]}/{asset}'
    digest = hashlib.sha256()
    with build_opener(OfficialElectronRedirect()).open(url, timeout=120) as source, output.open("xb") as file:
        while data := source.read(1024**2):
            digest.update(data)
            file.write(data)
    if digest.hexdigest() != expected:
        output.unlink()
        raise ValueError("The Electron distribution did not match the pinned SHA-256.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("platform", choices=("linux-x64", "linux-arm64", "win32-x64", "win32-arm64"))
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    download(args.platform, args.output)
