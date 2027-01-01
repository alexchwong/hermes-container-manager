#!/bin/sh
set -eu
cd -- "$(dirname -- "$0")/.."
python3 -m unittest discover -s tests -v
node --check hcm/manager_assignments.js
node --check hcm/manager.js
node tests/desktop-readiness.cjs
node tests/wsl-registration.cjs
node tests/store-selection.cjs
for script in hermes-config-manager tests/*.sh; do
    sh -n "$script"
done
"${HCM_TEST_PWSH:-pwsh}" -NoLogo -NoProfile -File tests/windows-offline.ps1
