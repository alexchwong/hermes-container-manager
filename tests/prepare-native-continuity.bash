#!/bin/bash
# Provision the official managed Agent only on a disposable Ubuntu runner.
set -euo pipefail
[[ $(id -u) == 0 && ${1:-} == --disposable && $# == 3 ]]
owner=$2
backend=$3
home=$(getent passwd "$owner" | cut -d: -f6)
[[ -n $home && ! -e /var/lib/hermes-config-manager && -d $backend/hcm ]]
apt-get update -qq
apt-get install -y -qq apparmor bubblewrap docker.io nftables python3-yaml
restriction=/proc/sys/kernel/apparmor_restrict_unprivileged_userns
if [[ -r $restriction && $(<"$restriction") == 1 ]]; then
    apparmor_parser --replace tests/apparmor/bwrap
fi
runuser -u "$owner" -- /usr/bin/bwrap --unshare-all --cap-drop ALL --ro-bind / / /usr/bin/true
systemctl start docker
state="$home/.local/state/hermes-config-manager"
runuser -u "$owner" -- mkdir -m 700 -p "$state"
SUDO_UID=$(id -u "$owner") /usr/bin/python3 -I -B "$backend/hcm/managed_service.py" install "$state"
runuser -u "$owner" -- /usr/bin/python3 -I -B - "$backend" "$state" <<'PY'
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from hcm.desktop_client import open_gateway
from hcm.managed_files import FileClient, owner_token

state = Path(sys.argv[2])
token = owner_token(state)
with FileClient(state).request("GET", "/status?store=safe&path=", token) as response:
    assert response.status == 200
    overview = json.load(response)
cloud = next(row for row in overview["environments"] if row["environment"] == "cloud")
connection, result = open_gateway("cloud", "open", token, action={"actionReference": cloud["actionReference"]})
connection.close()
PY
systemctl is-active --quiet hermes-config-manager.service
docker inspect --format '{{.State.Running}}' hcm-cloud-hermes | grep -qx true
