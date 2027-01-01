#!/bin/bash
# Run as the ordinary owner of the disposable WSL replacement registration.
set -euo pipefail
[[ $(id -un) == hcm-launch && $(id -u) != 0 && ${1:-} == --disposable && $# == 2 ]]
guard="$HOME/.local/state/hcm-package"
backend="$HOME/.local/share/hermes-container-manager/backend"
tools="$HOME/.local/share/hermes-managed-tools"
remove="$HOME/.local/bin/hermes-managed-remove"

snapshot() {
    [[ -x $guard/hcm-package-guard && -x $guard/hcm-desktop-role && -x $guard/hcm-managed-tools && -x $remove ]]
    [[ ! -e $guard/package-transaction.json && -f $HOME/fixture-retained ]]
    local version role entry icon
    version=$(<"$tools/current")
    [[ $version =~ ^[0-9]+\.[0-9]+\.[0-9]+(-dev)?$ ]]
    local assets=("$guard/hcm-package-guard" "$guard/hcm-desktop-role" "$guard/hcm-managed-tools"
                  "$remove" "$tools/current" "$tools/releases/$version/VERSION" "$HOME/fixture-retained")
    for role in local cloud; do
        entry="$HOME/.local/share/applications/hcm-hermes-$role.desktop"
        grep -Fqx "Exec=\"$guard/hcm-desktop-role\" $role" "$entry"
        icon=$(sed -n 's/^Icon=//p' "$entry")
        [[ $icon == "$tools/releases/$version/hcm/icons/"*.png ]]
        assets+=("$entry" "$icon")
    done
    sha256sum -- "${assets[@]}"
}

case $2 in
    installed)
        [[ -f $backend/VERSION && -f $guard/wsl-pair.json ]]
        snapshot
        ;;
    removed|review)
        [[ ! -e $backend && ! -L $backend && ! -e $guard/wsl-pair.json && -f $guard/wsl-pair-removal.json ]]
        if [[ $2 == removed ]]; then
            snapshot
        else
            started=$SECONDS
            if output=$(printf 'n\n' | timeout 35s script -qec "$remove" /dev/null 2>&1); then
                grep -q 'Remove Managed Hermes' <<<"$output"
                grep -q 'Cancelled.' <<<"$output"
            else
                status=$?
                if [[ $status == 124 ]]; then
                    echo "Retained removal review timed out after $((SECONDS - started))s (limit 35s)." >&2
                else
                    echo 'The retained command could not review keep-data removal.' >&2
                fi
                exit 1
            fi
            systemctl is-active --quiet hermes-config-manager.service
            snapshot
        fi
        ;;
    *) exit 2 ;;
esac
