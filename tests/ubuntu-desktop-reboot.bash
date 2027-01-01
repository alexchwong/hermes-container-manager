#!/bin/bash
# Continue the native desktop-shell test on the same disposable Ubuntu guest.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ $(id -u) != 0 && ${HCM_DISPOSABLE_NATIVE_UBUNTU:-} == 1 && $# == 1 && $1 == --after-reboot ]]
[[ $(uname -r | tr '[:upper:]' '[:lower:]') != *wsl2* ]]
fixture="$HOME/.local/state/hcm-desktop-reboot-fixture"
root=/usr/lib/hermes-container-manager
guard=/var/lib/hcm-package
package="$fixture/hermes-container-manager.deb"
[[ -d $fixture && ! -L $fixture && ! -e $fixture/completed && ! -e $root && ! -L $root ]]
[[ -x $guard/hcm-package-guard && ! -e $guard/package-transaction.json ]]
before=$(<"$fixture/boot-before")
after=$(</proc/sys/kernel/random/boot_id)
if [[ ! $before =~ ^[a-f0-9-]{36}$ || ! $after =~ ^[a-f0-9-]{36}$ || $before == "$after" ]]; then
    echo 'The native Ubuntu fixture needs a new kernel boot on the same guest.' >&2
    exit 1
fi
sha256sum --check --status "$fixture/candidate.sha256"
sha256sum --check --status "$fixture/retained-desktop.sha256"
export XDG_STATE_HOME="$HOME/.local/state" XDG_DATA_HOME="$fixture/data"
started=$SECONDS
if timeout 90s sudo -n systemctl start hermes-config-manager.service; then
    systemctl is-active --quiet hermes-config-manager.service
else
    status=$?
    if [[ $status == 124 ]]; then
        echo "Protected service after reboot timed out after $((SECONDS - started))s (limit 90s)." >&2
    fi
    exit 1
fi

extracted=$(mktemp -d "$fixture/extracted-after-boot.XXXXXX")
trap 'rm -rf "$extracted"' EXIT
dpkg-deb -x "$package" "$extracted"
command="$extracted$root/backend/packaging/hcm-managed-remove"
started=$SECONDS
if output=$(printf 'n\n' | HCM_FIXTURE_REMOVE="$command" timeout 35s script -qec 'exec "$HCM_FIXTURE_REMOVE"' /dev/null 2>&1); then
    grep -q 'Remove Managed Hermes' <<<"$output"
    grep -q 'Cancelled.' <<<"$output"
else
    status=$?
    if [[ $status == 124 ]]; then
        echo "Extracted keep-data review timed out after $((SECONDS - started))s (limit 35s)." >&2
    else
        echo 'The extracted command could not review keep-data removal after reboot.' >&2
    fi
    exit 1
fi
systemctl is-active --quiet hermes-config-manager.service
sudo -n python3 tests/native-continuity-snapshot.py "$(id -un)" "$root/backend" \
    --after-ubuntu-reboot "$XDG_DATA_HOME" "$package"
sha256sum --check --status "$fixture/retained-desktop.sha256"
touch "$fixture/completed"
echo 'PASS: both retained Ubuntu role menus and the extracted keep-data review worked after a verified reboot'
