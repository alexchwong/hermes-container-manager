#!/bin/bash
# Same source revision and managed inventory, independently disposable DEB key.
set -euo pipefail
[[ $EUID != 0 && $(id -un) == hcm-launch && $WSL_DISTRO_NAME == Hcm-Replacement-Ubuntu ]]
[[ $# == 1 && $1 == --disposable && ! -e $HOME/.local/bin/hermes-managed-remove ]]
umask 077
fixture="$HOME/hcm-fixture-deb"
mkdir "$fixture"
python3 tools/fetch-electron-package.py linux-x64 "$fixture/runtime.zip"
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$PWD"
python3 tools/build-deb.py --disposable-test --electron "$fixture/runtime.zip" "$fixture/hcm.deb"
cd "$fixture"
sha256sum hcm.deb >candidate.sha256
dpkg-deb -x hcm.deb extracted
backend=extracted/usr/lib/hermes-container-manager/backend
python3 -I - "$backend" <<'PY'
import json
from pathlib import Path
import sys

def inventory(path):
    return json.loads((path / "packaging/managed-tools-sha256.json").read_text())["inventory"]

assert inventory(Path(sys.argv[1])) == inventory(Path.home() / ".local/share/hermes-container-manager/backend")
PY
command="$backend/packaging/hcm-managed-remove"
module="$backend/managed-tools/hcm/privilege.py"
mv "$module" "$module.fixture"
if printf 'n\n' | script -qec "$command" /dev/null >refusal.log; then exit 1; fi
! grep -q 'Continue with this reviewed action' refusal.log
mv "$module.fixture" "$module"
printf 'n\n' | script -qec "$command" /dev/null >cancel.log
grep -q 'Remove Managed Hermes' cancel.log
grep -q 'Cancelled.' cancel.log
systemctl is-active --quiet hermes-config-manager.service
