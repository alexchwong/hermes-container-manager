#!/bin/bash
# Use an ephemeral CI host or an ephemeral Ubuntu WSL2 registration.
set -euo pipefail
[[ $(id -u) == 0 && ${1:-} == --disposable ]]
role_owner=hcm-launch
if ! uname -r | grep -qi wsl2; then
    role_owner=hcm-terminal
    useradd -m -G sudo "$role_owner"
else
    id "$role_owner" >/dev/null
    usermod -aG sudo "$role_owner"
fi
owner_home=$(getent passwd "$role_owner" | cut -d: -f6)
password=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
printf '%s:%s\n' "$role_owner" "$password" | chpasswd
apt-get update -qq
apt-get install -y -qq sudo openssl xterm xvfb xauth xdotool gnupg
runuser -u "$role_owner" -- mkdir -p -m 700 "$owner_home/.local/state/hermes-config-manager"
runuser -u "$role_owner" -- env HCM_FIXTURE_PASSWORD="$password" xvfb-run -a python3 tests/native-terminal-fixture.py
