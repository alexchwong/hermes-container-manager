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
    libatomic1 libglib2.0-bin libgtk-3-0t64 libnss3 libasound2t64 xauth xserver-xephyr xvfb
if [[ $mode == desktop-package ]]; then apt-get install -y -qq sudo xdotool xterm; fi
if ! command -v dockerd >/dev/null; then
    apt-get install -y -qq docker.io
fi
restriction=/proc/sys/kernel/apparmor_restrict_unprivileged_userns
# Ubuntu 26.04 already ships a Bubblewrap profile. A second one for the same
# program would conflict and leave it without its private network.
if [[ -r $restriction && $(<"$restriction") == 1 && ! -e /etc/apparmor.d/bwrap-userns-restrict ]]; then
    apparmor_parser --replace tests/apparmor/bwrap
fi
runuser -u "$owner" -- /usr/bin/bwrap --unshare-all --cap-drop ALL --ro-bind / / /usr/bin/true
systemctl start docker
state="$home/.local/state/hermes-config-manager"
runuser -u "$owner" -- mkdir -m 700 -p "$state"
SUDO_UID=$(id -u "$owner") /usr/bin/python3 -I -B "$backend/hcm/managed_service.py" install "$state"
systemctl is-active --quiet hermes-config-manager.service
# Exercise the installed payload in a separate home before the real account's first launch.
runuser -u "$owner" -- /usr/bin/python3 -I -B - "$backend" <<'PY'
import os, sys, tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, sys.argv[1])
from hcm.server import adopt_managed_tools

os.environ.pop("XDG_DATA_HOME", None)
version = (Path(sys.argv[1]) / "VERSION").read_text().strip()
with tempfile.TemporaryDirectory(dir=Path.home()) as folder:
    home = Path(folder)
    state = home / "state"
    state.mkdir(mode=0o700)
    app = SimpleNamespace(workspace=SimpleNamespace(home=home, state=state), desktop_tls=True,
                          app_version=version, platform=os.uname().release)
    inherited = os.umask(0o002)
    print(f"Installed publication umask {inherited:04o} inherited, exercising 0002")
    for repair in (False, False, True):
        adopt_managed_tools(app, repair=repair)
        assert app.tools_status == "ready"
        assert os.access(home / ".local/bin/hermes-managed-remove", os.X_OK)
        for role in ("local", "cloud"):
            assert (home / f".local/share/applications/hcm-hermes-{role}.desktop").is_file()
PY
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

guard=(/var/lib/hcm-package/hcm-package-guard)
if [[ $(uname -r | tr '[:upper:]' '[:lower:]') == *wsl2* ]]; then
    guard=("$home/.local/state/hcm-package/hcm-package-guard" --private)
fi
runuser -u "$owner" -- "${guard[@]}" -- /usr/bin/python3 -I -B tests/native-tools-repair.py "$backend"
