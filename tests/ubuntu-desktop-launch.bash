#!/bin/bash
# Run on a disposable, native Ubuntu 24.04 runner as an ordinary user.
set -euo pipefail
cd "$(dirname "$0")/.."
root=/usr/lib/hermes-container-manager
guard=/var/lib/hcm-package
[[ $(id -u) != 0 && ! -e $root && ! -e $guard ]]

tmp=$(mktemp -d)
pid=
cleanup() {
    if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || true; fi
    rm -rf "$tmp"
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
sudo apt-get install -y -qq apparmor xvfb xauth xdotool libgtk-3-0t64 libnss3 libasound2t64 libgbm1
sudo install -d "$root/backend"
sudo unzip -q "$tmp/electron.zip" -d "$root"
sudo cp -r desktop hcm "$root/"
sudo cp -r hcm "$root/backend/"
sudo install -m 644 VERSION "$root/VERSION"
sudo install -m 644 VERSION "$root/backend/VERSION"
sudo chmod -R a+rX "$root"
sudo python3 -I packaging/hcm-package-guard --provision
sudo install -m 755 packaging/hcm-package-guard "$guard/hcm-package-guard"
sudo install -m 755 packaging/hcm-desktop-role "$guard/hcm-desktop-role"
sudo install -m 755 packaging/hcm-desktop "$root/hcm-desktop"
sudo apparmor_parser -r packaging/hcm-electron.apparmor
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
ELECTRON_RUN_AS_NODE=1 NODE_OPTIONS=--invalid-hcm-launch-fixture-flag \
    xvfb-run -a "$root/hcm-desktop" >"$tmp/launcher.log" 2>&1 &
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
                echo "PASS: fixed Ubuntu launcher displayed the manager with Chromium sandbox enabled"
                exit 0
            fi
        done
    done
    sleep 1
done
echo "Fixed Ubuntu launcher did not display the manager (limit 30s, elapsed $((SECONDS - start))s)." >&2
grep -Ei 'sandbox|namespace|apparmor|could not start' "$tmp/launcher.log" >&2 || true
exit 1
