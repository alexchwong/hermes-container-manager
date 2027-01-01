#!/bin/bash
# Provision the official managed Agent only on a disposable Ubuntu runner.
set -euo pipefail
[[ $(id -u) == 0 && ${1:-} == --disposable && $# -ge 3 && $# -le 4 ]]
owner=$2
backend=$3
mode=${4:-desktop}
[[ $mode == desktop || $mode == desktop-package ]]
home=$(getent passwd "$owner" | cut -d: -f6)
[[ -n $home && ! -e /var/lib/hermes-config-manager && -d $backend/hcm ]]
apt-get update -qq
apt-get install -y -qq apparmor bubblewrap nftables python3-yaml \
    libatomic1 libglib2.0-bin libgtk-3-0t64 libnss3 xauth xserver-xephyr xvfb
if [[ $mode == desktop-package ]]; then apt-get install -y -qq sudo xdotool xterm; fi
if ! command -v dockerd >/dev/null; then
    apt-get install -y -qq docker.io
fi
restriction=/proc/sys/kernel/apparmor_restrict_unprivileged_userns
if [[ -r $restriction && $(<"$restriction") == 1 ]]; then
    apparmor_parser --replace tests/apparmor/bwrap
fi
runuser -u "$owner" -- /usr/bin/bwrap --unshare-all --cap-drop ALL --ro-bind / / /usr/bin/true
systemctl start docker
state="$home/.local/state/hermes-config-manager"
if uname -r | grep -qi wsl2; then
    # The disposable runner has no public dev release. Compare with a second
    # build from the checked-out source before adding the CI-only root proof.
    proof=$(mktemp -d)
    trap 'rm -rf "$proof"' EXIT
    python3 tools/build-managed-tools.py "$proof/tools" "$proof/manifest.json"
    cmp "$proof/manifest.json" "$backend/packaging/managed-tools-sha256.json"
    version=$(<"$proof/tools/VERSION")
    case "$version" in
        *-dev) install -d -m 755 /var/lib/hcm-package
               install -m 644 "$proof/manifest.json" "/var/lib/hcm-package/managed-tools-v$version.json" ;;
    esac
fi
runuser -u "$owner" -- mkdir -m 700 -p "$state"
SUDO_UID=$(id -u "$owner") /usr/bin/python3 -I -B "$backend/hcm/managed_service.py" install "$state"
systemctl is-active --quiet hermes-config-manager.service
runuser -u "$owner" -- /usr/bin/python3 -I -B - "$backend" "$state" "$mode" <<'PY'
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from hcm import desktop_client
from hcm.managed_files import FileClient, owner_token

state = Path(sys.argv[2])
record = state / "native-continuity-desktop.json"
desktop_client.install_package(state, {"release": desktop_client.linux_desktop_release()}, record)
if json.loads(record.read_text()).get("status") != "verified":
    raise RuntimeError("Could not install the verified official Desktop package for the continuity fixture.")
if sys.argv[3] == "desktop-package":
    raise SystemExit(0)

token = owner_token(state)
with FileClient(state).request("GET", "/status?store=safe&path=", token) as response:
    assert response.status == 200
    overview = json.load(response)
cloud = next(row for row in overview["environments"] if row["environment"] == "cloud")
connection, result = desktop_client.open_gateway("cloud", "open", token, action={"actionReference": cloud["actionReference"]})
connection.close()
PY
systemctl is-active --quiet hermes-config-manager.service
if [[ $mode == desktop ]]; then
    docker inspect --format '{{.State.Running}}' hcm-cloud-hermes | grep -qx true
fi
