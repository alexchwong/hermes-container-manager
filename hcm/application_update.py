"""Read-only stable release metadata for System status."""
import json
import re

from hcm import versions

PROJECT = "alexchwong/hermes-container-manager"


def stable_release_metadata():
    data = json.loads(versions.fetch("api.github.com", f"/repos/{PROJECT}/releases/latest"))
    tag = data.get("tag_name", "")
    if data.get("draft") is not False or data.get("prerelease") is not False or not re.fullmatch(rf"v{versions.RELEASE}", tag):
        raise ValueError("No official stable HCM release is available.")
    return data, tag
