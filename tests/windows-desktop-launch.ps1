# Short fixed-entry check for the disposable WSL runner.
param([ValidateSet('short','desktop-shell','desktop-terminal','desktop-continuity','desktop-upgrade')][string]$Mode = 'short')
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$root = Join-Path $env:LOCALAPPDATA 'Programs\Hermes Container Manager'
$state = Join-Path $env:LOCALAPPDATA 'hermes-container-manager'
$guard = Join-Path $state 'package-state'
if (Test-Path $root) { throw 'The native smoke requires an empty application location.' }
if (Test-Path $state) { throw 'The native smoke requires a fresh Windows user profile.' }

$release = Get-Content desktop/electron-release.json -Raw | ConvertFrom-Json -AsHashtable
$asset = "electron-v$($release.version)-win32-x64.zip"
$zip = Join-Path $env:RUNNER_TEMP $asset
$url = ($release.source -replace '/[^/]+$','') + '/' + $asset
Invoke-WebRequest -Uri $url -OutFile $zip -TimeoutSec 90
if ((Get-FileHash $zip -Algorithm SHA256).Hash.ToLowerInvariant() -cne $release.sha256[$asset]) {
    throw 'The Electron distribution digest does not match the pinned value.'
}
$installer = Join-Path $env:RUNNER_TEMP 'hermes-container-manager-candidate.exe'
python tools/build-windows-exe.py --electron $zip $installer
if ((Get-Item -LiteralPath $installer).Length -le 0) { throw 'The Windows executable candidate is empty.' }
Write-Output 'PASS: built the fixed-entry Windows EXE candidate from the pinned Electron distribution'
$windowsPowerShell = "$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe"
if ($Mode -in 'desktop-shell','desktop-upgrade') {
    # Install an earlier build first. It comes from a disposable checkout of the
    # same revision with another version, so both payload manifests differ. The
    # later Linux fixtures compare with the candidate built from this checkout.
    $earlier = Join-Path $env:RUNNER_TEMP 'hcm-earlier.exe'
    $checkout = Join-Path $env:RUNNER_TEMP 'hcm-earlier-source'
    git clone --quiet --no-hardlinks . $checkout
    [IO.File]::WriteAllText((Join-Path $checkout 'VERSION'), "0.0.1-dev`n")
    python (Join-Path $checkout 'tools/build-windows-exe.py') --electron $zip $earlier
    if ((Get-FileHash $earlier).Hash -eq (Get-FileHash $installer).Hash) { throw 'Expected distinct installers.' }
    $options = @()
    if ($Mode -eq 'desktop-upgrade') { $options += '-Upgrade' }
    & $windowsPowerShell -NoProfile -NonInteractive -File "$PSScriptRoot/windows-native-install.ps1" -Installer $earlier -Second $installer @options
    return
}
& $windowsPowerShell -NoProfile -NonInteractive -File "$PSScriptRoot/windows-native-install.ps1" -Installer $installer -InstallOnly
$launcher = Join-Path $root 'hcm-desktop.exe'
$distro = 'Ubuntu-24.04'
if ($Mode -eq 'desktop-continuity') {
    & (Join-Path $root 'electron.exe') "$PSScriptRoot/installed-transfer.cjs" continuity $distro | Out-Host
    if ($LASTEXITCODE -ne 0) { throw 'Windows hide during an admitted transfer failed.' }
    $wslConfig = Join-Path $env:USERPROFILE '.wslconfig'
    if (Test-Path -LiteralPath $wslConfig) { throw 'The 60-second WSL idle fixture requires a disposable profile with no WSL configuration.' }
    [IO.File]::WriteAllLines($wslConfig, @('[wsl2]', 'vmIdleTimeout=60000'))
    wsl.exe --shutdown
    $source = (wsl.exe -d $distro -u root --exec wslpath -a (Get-Location).Path).Trim()
    wsl.exe -d $distro -u root --cd $source --exec bash tests/prepare-native-continuity.bash --disposable hcm-launch /home/hcm-launch/.local/share/hermes-container-manager/backend
}

$export = Join-Path $env:RUNNER_TEMP 'hcm-private-output'
New-Item -ItemType Directory -Path $export | Out-Null
$privateKey = Join-Path $export 'fixture-private-key.json'
$sharedKey = Join-Path $export 'fixture-shared-key.json'
[IO.File]::WriteAllText($privateKey, 'synthetic key material')
[IO.File]::WriteAllText($sharedKey, 'synthetic key material')
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
try {
    $acl = Get-Acl -LiteralPath $export
    $acl.SetOwner($identity.User)
    Set-Acl -LiteralPath $export -AclObject $acl
    foreach ($key in $privateKey,$sharedKey) {
        $acl = New-Object Security.AccessControl.FileSecurity
        $acl.SetOwner($identity.User)
        $acl.SetAccessRuleProtection($true, $false)
        $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($identity.User, 'FullControl', 'Allow'))
        if ($key -ceq $sharedKey) {
            $everyone = [Security.Principal.SecurityIdentifier]::new('S-1-1-0')
            $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($everyone, 'Read', 'Allow'))
        }
        Set-Acl -LiteralPath $key -AclObject $acl
    }
} finally { $identity.Dispose() }
$env:HCM_CI_OUTPUT_LAUNCHER = $launcher
$env:HCM_CI_OUTPUT_FOLDER = $export
$env:HCM_NATIVE_OUTPUT_DIAGNOSTICS = '1'
$saveFailure = $null
try {
    @'
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const { windowsOutput, windowsOutputParent, windowsReadBackupKey } = require('./desktop/native-output.cjs');
(async () => {
    const launcher = process.env.HCM_CI_OUTPUT_LAUNCHER;
    const privateKey = await windowsReadBackupKey(launcher, path.join(process.env.HCM_CI_OUTPUT_FOLDER, 'fixture-private-key.json'));
    assert.ok(privateKey && privateKey.equals(Buffer.from('synthetic key material')), 'The fixed launcher did not read the private key fixture.');
    privateKey.fill(0);
    assert.equal(await windowsReadBackupKey(launcher, path.join(process.env.HCM_CI_OUTPUT_FOLDER, 'fixture-shared-key.json')), null);
    console.log('PASS: the fixed launcher read the private key fixture and refused the shared ACL');
    const destination = path.join(process.env.HCM_CI_OUTPUT_FOLDER, 'fixture.txt');
    const parent = await windowsOutputParent(launcher, destination);
    assert.ok(parent, 'The private NTFS folder could not be verified.');
    const data = Buffer.from('synthetic download');
    const output = windowsOutput(launcher, destination, parent, data.length);
    let saved;
    try {
        await output.write(data);
        saved = await output.finish();
    } finally {
        await output.abort();
    }
    assert.equal(saved.status, 'saved', 'The native output helper could not confirm the NTFS save: ' + saved.status);
    assert.deepEqual(await fs.readFile(destination), data);
    const collision = windowsOutput(launcher, destination, parent, data.length);
    try {
        await collision.write(Buffer.alloc(data.length));
        assert.equal((await collision.finish()).status, 'occupied');
    } catch (error) {
        assert.equal((await collision.abort()).status, 'occupied');
    } finally {
        await collision.abort();
    }
    assert.deepEqual(await fs.readFile(destination), data);
    console.log('PASS: Windows output published privately on NTFS and preserved an occupied target');
})().catch((error) => {
    console.error(error.message);
    process.exitCode = 1;
});
'@ | node -
} catch {
    $saveFailure = $_
    Write-Output 'FAIL: the NTFS save check failed. Continuing the independent paired launcher check.'
} finally {
    Remove-Item Env:HCM_CI_OUTPUT_LAUNCHER,Env:HCM_CI_OUTPUT_FOLDER,Env:HCM_NATIVE_OUTPUT_DIAGNOSTICS
}

$user = (wsl.exe -d $distro --exec id -un).Trim()
if ($user -cne 'hcm-launch') { throw 'WSL did not start as the fixture owner.' }
wsl.exe -d $distro --exec /home/hcm-launch/.local/state/hcm-package/hcm-package-guard --help | Out-Null
foreach ($role in 'local','cloud') {
    wsl.exe -d $distro --exec sh -ec 'guard="$HOME/.local/state/hcm-package"; if output=$(flock -x "$guard/package.lock" "$guard/hcm-desktop-role" "$1" 2>&1); then exit 1; fi; case "$output" in "HCM or Hermes Desktop is in use,"*) ;; *) exit 1;; esac' sh $role
}

@'
const { spawnSync } = require('node:child_process');
const { join } = require('node:path');
const program = 'import os,stat,sys; print(int(stat.S_ISFIFO(os.fstat(0).st_mode)),int(stat.S_ISFIFO(os.fstat(1).st_mode)),sys.stdin.read() == "fixture\\n")';
const child = spawnSync(join(process.env.SystemRoot, 'System32', 'wsl.exe'),
    ['--distribution', 'Ubuntu-24.04', '--exec', '/usr/bin/python3', '-I', '-c',
        'import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))', Buffer.from(program).toString('base64')],
    { windowsHide: true, input: 'fixture\n', encoding: 'utf8', timeout: 10000 });
const status = child.stdout?.trim();
if (child.status === 0 && /^[01] [01] (?:True|False)$/.test(status)) {
    console.log('WSL pipe probe: ' + status);
} else {
    console.log('WSL pipe probe did not return the expected response (limit 10s).');
}
'@ | node -

$registrations = @(Get-ChildItem HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss |
    Where-Object { (Get-ItemProperty -LiteralPath $_.PSPath).DistributionName -ceq $distro })
if ($registrations.Count -ne 1) { throw 'Expected exactly one Ubuntu fixture registration.' }
$id = ([guid]$registrations[0].PSChildName).ToString('D')
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
using System.Text;
public static class HcmWindowProbe {
    private delegate bool Visitor(IntPtr window, IntPtr state);
    [DllImport("user32.dll")] private static extern bool EnumWindows(Visitor visitor, IntPtr state);
    [DllImport("user32.dll")] private static extern bool EnumChildWindows(IntPtr window, Visitor visitor, IntPtr state);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr window);
    [DllImport("user32.dll", ExactSpelling = true)] private static extern bool PostMessageW(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr window, out uint pid);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetClassName(IntPtr window, StringBuilder text, int limit);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(IntPtr window, StringBuilder text, int limit);
    public static string Classify(int id) { return Classify(id, false); }
    public static string Classify(int id, bool close) {
        string result = "no-visible-window";
        EnumWindows((window, state) => {
            uint pid;
            GetWindowThreadProcessId(window, out pid);
            if (pid != id || !IsWindowVisible(window)) return true;
            var text = new StringBuilder(512);
            GetWindowText(window, text, text.Capacity);
            if (text.ToString() != "Hermes Container Manager") return true;
            text.Clear();
            GetClassName(window, text, text.Capacity);
            if (text.ToString().StartsWith("Chrome_WidgetWin_")) {
                result = "manager";
                if (close) result = PostMessageW(window, 0x0010, IntPtr.Zero, IntPtr.Zero) ? "close-requested" : "close-failed";
                return false;
            }
            result = "startup-dialog";
            EnumChildWindows(window, (child, ignore) => {
                text.Clear();
                GetWindowText(child, text, text.Capacity);
                string message = text.ToString();
                if (message.Contains("startup message")) result = "invalid-readiness";
                else if (message.Contains("within 15 seconds")) result = "readiness-timeout";
                else if (message.Contains("backend closed")) result = "backend-closed";
                else if (message.Contains("Windows status could not be refreshed")) result = "status-refresh";
                return true;
            }, IntPtr.Zero);
            return true;
        }, IntPtr.Zero);
        return result;
    }
}
'@
$trace = Join-Path $env:RUNNER_TEMP 'hcm-startup-checkpoints.txt'
$env:HCM_STARTUP_DIAGNOSTICS = '1'
$env:ELECTRON_RUN_AS_NODE = '1'
$env:NODE_OPTIONS = '--invalid-hcm-launch-fixture-flag'
try {
    $start = Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$id" -RedirectStandardError $trace -PassThru
} finally {
    Remove-Item Env:HCM_STARTUP_DIAGNOSTICS,Env:ELECTRON_RUN_AS_NODE,Env:NODE_OPTIONS
}
$watch = [Diagnostics.Stopwatch]::StartNew()
$window = $null
$observed = @()
$activation = $null
function Assert-BackendLock {
    wsl.exe -d $distro --exec sh -ec 'p="$HOME/.local/state/hermes-config-manager/session.lock"; test -f "$p"; if flock -n "$p" true; then exit 1; else test "$?" = 1; fi'
}
try {
    while ($watch.Elapsed.TotalSeconds -lt 30 -and !$start.HasExited) {
        $owned = @(Get-Process -Name electron -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -eq (Join-Path $root 'electron.exe') })
        $observed = @($owned | ForEach-Object { [HcmWindowProbe]::Classify($_.Id) })
        $window = $owned | Where-Object { [HcmWindowProbe]::Classify($_.Id) -eq 'manager' } | Select-Object -First 1
        if ($window) { break }
        Start-Sleep -Milliseconds 250
    }
    if (!$window) {
        Get-Content $trace | Where-Object { $_ -cmatch '^HCM startup: [a-zA-Z ]{1,48}$' } | Write-Output
        $lockState = (wsl.exe -d $distro --exec sh -c 'p="$HOME/.local/state/hermes-config-manager/session.lock"; if [ ! -f "$p" ]; then echo absent; elif flock -n "$p" true; then echo released; else echo held; fi').Trim()
        throw "Native paired launcher did not display HCM (limit 30s, elapsed $($watch.Elapsed.TotalSeconds)s, windows $($observed -join ','), backend lock $lockState)."
    }
    Assert-BackendLock
    Write-Output 'PASS: guarded Windows launcher displayed HCM with the ordinary WSL backend holding the session lock'
    $controls = if ($Mode -eq 'desktop-continuity') { @('closed', 'open') } else { @('short') }
    $backendSource = '/home/hcm-launch/.local/share/hermes-container-manager/backend'
    foreach ($control in $controls) {
        $snapshotOptions = @()
        if ($control -eq 'open') {
            $menu = '/home/hcm-launch/.local/share/applications/hcm-hermes-cloud.desktop'
            $null = Start-Process -FilePath "$env:SystemRoot\System32\wsl.exe" -WindowStyle Hidden -ArgumentList @(
                '--distribution', $distro, '--exec', '/usr/bin/env', 'WAYLAND_DISPLAY=wayland-0',
                'XDG_RUNTIME_DIR=/mnt/wslg/runtime-dir', '/usr/bin/gio', 'launch', $menu)
            $snapshotOptions = @('--desktop')
            $before = (wsl.exe -d $distro -u root --cd $source --exec python3 tests/native-continuity-snapshot.py hcm-launch $backendSource --desktop --wait).Trim()
        } elseif ($control -eq 'closed') {
            $before = (wsl.exe -d $distro -u root --cd $source --exec python3 tests/native-continuity-snapshot.py hcm-launch $backendSource).Trim()
        }
        if ([HcmWindowProbe]::Classify($window.Id, $true) -cne 'close-requested') {
            throw 'Could not close the native HCM manager to verify its resident session.'
        }
        $watch.Restart()
        while ([HcmWindowProbe]::Classify($window.Id) -ceq 'manager' -and $watch.Elapsed.TotalSeconds -lt 5) {
            Start-Sleep -Milliseconds 100
        }
        if ([HcmWindowProbe]::Classify($window.Id) -ceq 'manager') {
            throw "Closing the HCM manager did not hide it (limit 5s, elapsed $($watch.Elapsed.TotalSeconds)s)."
        }
        if ($start.HasExited -or $window.HasExited) { throw 'Closing the manager ended its guarded Windows process.' }
        Assert-BackendLock
        if ($control -ne 'short') {
            Start-Sleep -Seconds 185
            $running = @(wsl.exe --list --running --quiet | ForEach-Object { ($_ -replace '\x00','').Trim() })
            if ($running -cnotcontains $distro) { throw 'The selected WSL registration stopped during the 185-second idle interval.' }
        }
        $activation = Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$id" -PassThru
        $watch.Restart()
        while ([HcmWindowProbe]::Classify($window.Id) -cne 'manager' -and $watch.Elapsed.TotalSeconds -lt 10) {
            Start-Sleep -Milliseconds 100
        }
        if ([HcmWindowProbe]::Classify($window.Id) -cne 'manager' -or $start.HasExited -or $window.HasExited) {
            throw "The second activation did not reveal the existing manager (limit 10s, elapsed $($watch.Elapsed.TotalSeconds)s)."
        }
        Assert-BackendLock
        if ($control -eq 'short') {
            Write-Output 'PASS: closing and reopening HCM preserved the Windows manager and its WSL session lock'
        } else {
            $after = (wsl.exe -d $distro -u root --cd $source --exec python3 tests/native-continuity-snapshot.py hcm-launch $backendSource @snapshotOptions).Trim()
            if ($before -cne $after) { throw 'A backend, protected service, gateway or Desktop identity changed during the wait.' }
            Write-Output "PASS: Windows manager, WSL backend, real gateway and service survived 185 seconds with Desktop $control"
        }
    }
} finally {
    Get-Process -Name electron -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -eq (Join-Path $root 'electron.exe') } |
        Stop-Process -ErrorAction SilentlyContinue
    if (!$start.HasExited) { Stop-Process -Id $start.Id -ErrorAction SilentlyContinue }
    if ($activation -and !$activation.HasExited) { Stop-Process -Id $activation.Id -ErrorAction SilentlyContinue }
}
if ($saveFailure) { throw $saveFailure }
if ($Mode -eq 'desktop-terminal') {
    $source = (wsl.exe -d $distro -u root --exec wslpath -a (Get-Location).Path).Trim()
    wsl.exe -d $distro -u root --cd $source --exec bash tests/run-native-terminal.bash --disposable
}
