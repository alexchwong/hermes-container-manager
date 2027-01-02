#!/bin/bash
# Run on a disposable native Ubuntu runner as an ordinary user.
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:-short}
case "$mode" in short|desktop-shell|desktop-terminal|desktop-continuity) ;; *) exit 2 ;; esac
reboot=${2:-}
[[ $# -le 2 && ( -z $reboot || ( $mode == desktop-shell && $reboot == --prepare-reboot ) ) ]]
root=/usr/lib/hermes-container-manager
guard=/var/lib/hcm-package
[[ $(id -u) != 0 && ! -e $root && ! -e $guard ]]

if [[ -n $reboot ]]; then
    [[ ${HCM_DISPOSABLE_NATIVE_UBUNTU:-} == 1 && $(uname -r | tr '[:upper:]' '[:lower:]') != *wsl2* ]]
    tmp="$HOME/.local/state/hcm-desktop-reboot-fixture"
    mkdir -p -m 700 "$HOME/.local/state"
    mkdir -m 700 "$tmp"
else
    tmp=$(mktemp -d)
fi
pid=
cleanup() {
    if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || true; fi
    if [[ -z $reboot || ! -f $tmp/boot-before ]]; then rm -rf "$tmp"; fi
}
trap cleanup EXIT
read -r url digest < <(python3 - <<'PY'
import json
from pathlib import Path
release = json.loads(Path("desktop/electron-release.json").read_text())
asset = f'electron-v{release["version"]}-linux-x64.zip'
print(release["source"].rsplit("/", 1)[0] + "/" + asset, release["sha256"][asset])
PY
)
curl --fail --silent --show-error --location --retry 2 --max-time 90 "$url" -o "$tmp/electron.zip"
printf '%s  %s\n' "$digest" "$tmp/electron.zip" | sha256sum --check
sudo apt-get update -qq
sudo apt-get install -y -qq apparmor xvfb xauth xdotool libgtk-3-0t64 libnss3 libasound2t64 libgbm1 xterm
if [[ $mode != short && $mode != desktop-terminal ]]; then sudo apt-get install -y -qq openbox; fi
python3 tools/build-deb.py --electron "$tmp/electron.zip" "$tmp/hermes-container-manager.deb"
if [[ ! -e /usr/bin/hermes-container-manager ]]; then
    if ./hermes-config-manager 2>"$tmp/migration"; then exit 1; fi
    grep -q 'matching HCM desktop DEB' "$tmp/migration"
fi
sudo dpkg -i "$tmp/hermes-container-manager.deb"
test ! -e "$guard/package-transaction.json"
if [[ $mode == short || $mode == desktop-shell ]]; then
    python3 - "$guard" "$tmp/hermes-container-manager.deb" <<'PY'
import os
from pathlib import Path
import pwd
import selectors
import subprocess
import sys
import time

guard, package = Path(sys.argv[1]), sys.argv[2]
assert pwd.getpwnam("nobody").pw_uid != os.getuid()
command = ["sudo", "-n", "runuser", "-u", "nobody", "--", str(guard / "hcm-package-guard"),
           "--", "/usr/bin/python3", "-I", "-c", "import sys; print('held', flush=True); sys.stdin.read(1)"]
with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as holder:
    try:
        with selectors.DefaultSelector() as selector:
            selector.register(holder.stdout, selectors.EVENT_READ)
            started = time.monotonic()
            if not selector.select(8):
                raise RuntimeError(f"Cross-account guard readiness took {time.monotonic() - started:.2f}s (limit 8s).")
            if holder.stdout.readline().strip() != b"held":
                raise RuntimeError("The other Ubuntu account did not acquire the package guard.")
        started = time.monotonic()
        try:
            replacement = subprocess.run(["sudo", "-n", "dpkg", "-i", package],
                                         stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=20)
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                f"Cross-account package refusal took {time.monotonic() - started:.2f}s (limit 20s)."
            ) from None
        if replacement.returncode == 0 or b"HCM or Hermes Desktop is in use" not in replacement.stdout:
            raise RuntimeError("Native replacement did not prove that it refused the other Ubuntu account.")
        if os.path.lexists(guard / "package-transaction.json"):
            raise RuntimeError("Refused cross-account replacement left a package transaction marker.")
    finally:
        holder.stdin.close()
        started = time.monotonic()
        try:
            assert holder.wait(timeout=8) == 0
        except subprocess.TimeoutExpired:
            holder.kill()
            raise RuntimeError(f"Cross-account guard release took {time.monotonic() - started:.2f}s (limit 8s).") from None
PY
    dpkg-query -W -f='${db:Status-Status}\n' hermes-container-manager | grep -qx installed
    echo 'PASS: native package replacement refused a shared guard held by another Ubuntu account'
fi
if [[ $mode == desktop-terminal ]]; then
    sudo bash tests/run-native-terminal.bash --disposable
    exit
fi
if [[ $mode == desktop-continuity || $mode == desktop-shell ]]; then
    xvfb-run -a "$guard/hcm-package-guard" -- "$root/electron" "$PWD/tests/installed-transfer.cjs" "${mode#desktop-}"
    sudo bash tests/prepare-native-continuity.bash --disposable "$(id -un)" "$root/backend"
fi
for role in local cloud; do
    if output=$(sudo flock -x "$guard/package.lock" runuser -u "$(id -un)" -- "$guard/hcm-desktop-role" "$role" 2>&1) ||
        [[ $output != 'HCM or Hermes Desktop is in use,'* ]]; then
        echo "The $role role entry did not refuse an active package lock." >&2
        exit 1
    fi
done
export XDG_CONFIG_HOME="$tmp/config" XDG_STATE_HOME="$tmp/state"
export XDG_DATA_HOME="$tmp/data"
mkdir -m 700 "$XDG_CONFIG_HOME" "$XDG_STATE_HOME" "$XDG_DATA_HOME"
if [[ $mode == desktop-continuity || $mode == desktop-shell ]]; then
    export XDG_STATE_HOME="$HOME/.local/state"
fi
if [[ $mode == desktop-shell ]]; then
    extracted="$tmp/extracted"
    mkdir -m 700 "$extracted"
    dpkg-deb -x "$tmp/hermes-container-manager.deb" "$extracted"
    command="$extracted$root/backend/packaging/hcm-managed-remove"
    invocation=$(systemctl show -p InvocationID --value hermes-config-manager.service)
    test -n "$invocation"
    sudo dpkg -r hermes-container-manager
    printf 'n\n' | script -qec "$command" /dev/null >"$tmp/extracted-review.log"
    grep -q 'Remove Managed Hermes' "$tmp/extracted-review.log"
    grep -q 'Cancelled.' "$tmp/extracted-review.log"
    systemctl is-active --quiet hermes-config-manager.service
    test ! -e "$HOME/.local/bin/hermes-managed-remove"
    sudo dpkg -i "$tmp/hermes-container-manager.deb"
    test "$invocation" = "$(systemctl show -p InvocationID --value hermes-config-manager.service)"
    echo 'PASS: the extracted DEB command reviewed removal before the first HCM launch and cancelled without changes'
fi
node - "$tmp" <<'JS'
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { linuxOutput } = require('./desktop/native-output.cjs');

(async () => {
    const root = process.argv[2];
    const parent = await fs.stat(root, { bigint: true });
    const filename = path.join(root, 'verified-save.txt');
    const source = Buffer.from('synthetic download');
    const output = linuxOutput(filename, [String(parent.dev), String(parent.ino)], source.length);
    try {
        await output.write(source);
        assert.deepEqual(await output.finish(), { status: 'saved' });
        assert.deepEqual(await fs.readFile(filename), source);
    } finally {
        await output.abort();
    }
    const incomplete = path.join(root, 'incomplete-save.txt');
    const aborted = linuxOutput(incomplete, [String(parent.dev), String(parent.ino)], source.length);
    try {
        await aborted.write(source);
    } finally {
        await aborted.abort();
    }
    await assert.rejects(fs.lstat(incomplete), { code: 'ENOENT' });
    console.log('PASS: the guarded native publisher only saves complete output');
})().catch(() => {
    console.error('The guarded native publisher did not confirm the synthetic save.');
    process.exitCode = 1;
});
JS
if [[ $mode == desktop-shell ]]; then
    node tests/native-large-output.cjs "$tmp"
fi
if [[ $mode == short ]]; then
    ELECTRON_RUN_AS_NODE=1 NODE_OPTIONS=--invalid-hcm-launch-fixture-flag \
        xvfb-run -a ./hermes-config-manager >"$tmp/launcher.log" 2>&1 &
else
    xvfb-run -a bash -c 'openbox --sm-disable >/dev/null 2>&1 & exec /usr/bin/hermes-container-manager' >"$tmp/launcher.log" 2>&1 &
fi
pid=$!
# Locate the X display created by xvfb-run from its child environment.
start=$SECONDS
while (( SECONDS - start < 30 )); do
    kill -0 "$pid" 2>/dev/null || break
    for child in $(pgrep -P "$pid" || true); do
        [[ -r /proc/$child/environ ]] || continue
        display=$(tr '\0' '\n' </proc/"$child"/environ 2>/dev/null | sed -n 's/^DISPLAY=//p' || true)
        auth=$(tr '\0' '\n' </proc/"$child"/environ 2>/dev/null | sed -n 's/^XAUTHORITY=//p' || true)
        [[ -n $display && -n $auth ]] || continue
        for id in $(DISPLAY="$display" XAUTHORITY="$auth" xdotool search --onlyvisible --name '^Hermes Container Manager$' 2>/dev/null || true); do
            geometry=$(DISPLAY="$display" XAUTHORITY="$auth" xdotool getwindowgeometry --shell "$id" 2>/dev/null || true)
            if grep -qx WIDTH=1200 <<<"$geometry" && grep -qx HEIGHT=820 <<<"$geometry"; then
                lock_status=0
                sudo flock -x -n -E 42 "$guard/package.lock" true || lock_status=$?
                if [[ $lock_status != 42 ]]; then
                    echo "The visible HCM session did not hold the package guard." >&2
                    exit 1
                fi
                if sudo dpkg -r hermes-container-manager >"$tmp/remove.log" 2>&1; then
                    echo "The package removed HCM during a live application session." >&2
                    exit 1
                fi
                grep -q 'HCM or Hermes Desktop is in use' "$tmp/remove.log"
                dpkg-query -W -f='${db:Status-Status}\n' hermes-container-manager | grep -qx installed
                test ! -e "$guard/package-transaction.json"
                echo "PASS: fixed Ubuntu launcher displayed the manager with Chromium sandbox enabled"
                echo "PASS: Ubuntu package removal refused a live manager without blocking the installed pair"
                if [[ $mode == desktop-continuity ]]; then
                    browser_pid=$(DISPLAY="$display" XAUTHORITY="$auth" xdotool getwindowpid "$id")
                    snapshot=(sudo python3 tests/native-continuity-snapshot.py "$(id -un)" "$root/backend")
                    manager_visible() {
                        DISPLAY="$display" XAUTHORITY="$auth" xdotool search --onlyvisible --name '^Hermes Container Manager$' |
                            grep -qx "$id"
                    }
                    for desktop in closed open; do
                        options=()
                        if [[ $desktop == open ]]; then
                            DISPLAY="$display" XAUTHORITY="$auth" gio launch \
                                "$XDG_DATA_HOME/applications/hcm-hermes-cloud.desktop"
                            options=(--desktop)
                            before=$("${snapshot[@]}" "${options[@]}" --wait)
                        else
                            before=$("${snapshot[@]}")
                        fi
                        # Openbox sends a normal close request with Alt+F4.
                        DISPLAY="$display" XAUTHORITY="$auth" xdotool windowactivate --sync "$id" key alt+F4
                        hiding=$SECONDS
                        while manager_visible && (( SECONDS - hiding < 5 )); do sleep .2; done
                        if manager_visible; then
                            echo "Ubuntu close did not hide the manager (limit 5s, elapsed $((SECONDS - hiding))s)." >&2
                            exit 1
                        fi
                        sleep 185
                        DISPLAY="$display" XAUTHORITY="$auth" ./hermes-config-manager >/dev/null 2>&1 &
                        activation=$SECONDS
                        while (( SECONDS - activation < 15 )); do
                            if manager_visible; then break; fi
                            sleep .2
                        done
                        if (( SECONDS - activation >= 15 )); then
                            echo "Ubuntu reactivation timed out after $((SECONDS - activation))s (limit 15s)." >&2
                            exit 1
                        fi
                        test "$(DISPLAY="$display" XAUTHORITY="$auth" xdotool getwindowpid "$id")" = "$browser_pid"
                        after=$("${snapshot[@]}" "${options[@]}")
                        test "$before" = "$after"
                        echo "PASS: HCM, backend, gateway and protected service survived 185 seconds with Desktop $desktop"
                    done
                    exit 0
                fi
                if [[ $mode == desktop-shell ]]; then
                    if sudo dpkg -i "$tmp/hermes-container-manager.deb" >"$tmp/replace.log" 2>&1; then
                        echo "The package replaced HCM during a live application session." >&2
                        exit 1
                    fi
                    test ! -e "$guard/package-transaction.json"
                    # Quit refuses while a request is active, such as the first status check.
                    # Dismiss that explanation and ask again, as the owner would. Returning
                    # to the window starts another status check, so let it finish first.
                    idle=$SECONDS
                    while kill -0 "$pid" 2>/dev/null && (( SECONDS - idle < 90 )); do
                        refused=$(DISPLAY="$display" XAUTHORITY="$auth" xdotool search --onlyvisible --name '^Error$' 2>/dev/null | head -1 || true)
                        if [[ -n $refused ]]; then
                            DISPLAY="$display" XAUTHORITY="$auth" xdotool windowactivate --sync "$refused" key Return || true
                            sleep 8
                        fi
                        DISPLAY="$display" XAUTHORITY="$auth" xdotool windowactivate --sync "$id" key ctrl+q || true
                        attempt=$SECONDS
                        while kill -0 "$pid" 2>/dev/null && (( SECONDS - attempt < 5 )); do sleep .2; done
                    done
                    if kill -0 "$pid" 2>/dev/null; then
                        echo "Ubuntu voluntary Quit timed out after $((SECONDS - idle))s (limit 90s)." >&2
                        exit 1
                    fi
                    sudo dpkg -i "$tmp/hermes-container-manager.deb"
                    [[ ${GITHUB_ACTIONS:-} == true || ${HCM_DISPOSABLE_NATIVE_UBUNTU:-} == 1 ]]
                    sudo env HCM_DISPOSABLE_NATIVE_UBUNTU=1 python3 tests/native-continuity-snapshot.py \
                        "$(id -un)" "$root/backend" --installed-roles "$XDG_DATA_HOME"
                    assets=()
                    for role in local cloud; do
                        entry="$XDG_DATA_HOME/applications/hcm-hermes-$role.desktop"
                        grep -Fqx "Exec=\"$guard/hcm-desktop-role\" $role" "$entry"
                        icon=$(sed -n 's/^Icon=//p' "$entry")
                        [[ $icon == "$HOME/.local/share/hermes-managed-tools/releases/"*/hcm/icons/*.png ]]
                        assets+=("$entry" "$icon")
                    done
                    sha256sum -- "${assets[@]}" >"$tmp/retained-desktop.sha256"
                    sudo dpkg -r hermes-container-manager
                    test -x "$guard/hcm-package-guard" && test -x "$guard/hcm-managed-tools"
                    test ! -e "$guard/package-transaction.json"
                    sha256sum --check --status "$tmp/retained-desktop.sha256"
                    echo 'PASS: idle replacement and removal retained the stable managed tools guard'
                    test ! -e "$root" && test -x "$HOME/.local/bin/hermes-managed-remove"
                    if [[ -n $reboot ]]; then
                        sha256sum -- "$tmp/hermes-container-manager.deb" >"$tmp/candidate.sha256"
                        cat /proc/sys/kernel/random/boot_id >"$tmp/boot-before"
                        echo 'PASS: native Ubuntu fixture retained the exact DEB and both menus for the next boot'
                        exit 0
                    fi
                    sudo python3 tests/native-continuity-snapshot.py "$(id -un)" "$root/backend" \
                        --after-uninstall "$XDG_DATA_HOME" "$tmp/hermes-container-manager.deb"
                    sha256sum --check --status "$tmp/retained-desktop.sha256"
                fi
                exit 0
            fi
        done
    done
    sleep 1
done
echo "Fixed Ubuntu launcher did not display the manager (limit 30s, elapsed $((SECONDS - start))s)." >&2
grep -Ei 'sandbox|namespace|apparmor|could not start' "$tmp/launcher.log" >&2 || true
exit 1
