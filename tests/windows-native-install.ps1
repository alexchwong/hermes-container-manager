# Operates only on a fresh GitHub-hosted Windows test registration.
param([Parameter(Mandatory)][string]$Installer, [string]$Second, [switch]$InstallOnly, [switch]$Upgrade)
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
if ($env:GITHUB_ACTIONS -cne 'true' -or $env:RUNNER_OS -cne 'Windows') {
    throw 'Use this installed check only on a disposable Windows CI runner.'
}
Add-Type -AssemblyName UIAutomationClient,UIAutomationTypes
$title = 'Hermes Container Manager'
$root = Join-Path $env:LOCALAPPDATA "Programs\$title"
$state = Join-Path $env:LOCALAPPDATA 'hermes-container-manager\package-state'
$distro = 'Ubuntu-24.04'

function Wait-DesktopCondition([string]$Label, [int]$Limit, [ScriptBlock]$Condition) {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    do {
        $value = & $Condition
        if ($value) { return $value }
        Start-Sleep -Milliseconds 200
    } while ($clock.Elapsed.TotalSeconds -lt $Limit)
    throw "$Label timed out after $($clock.Elapsed.TotalSeconds)s (limit ${Limit}s)."
}
function Click-SetupButton([string]$Caption, [int]$Seconds = 45) {
    # The condition runs inside Wait-DesktopCondition and sees that function's
    # variables first, so never reuse its parameter names here.
    $button = Wait-DesktopCondition "HCM installer button $Caption" $Seconds {
        # Electron names a question after HCM and an error box Error.
        $names = [Windows.Automation.OrCondition]::new([Windows.Automation.Condition[]]@($title, 'Error' | ForEach-Object {
            [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $_) }))
        $windows = [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children, $names)
        foreach ($window in $windows) {
            $name = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $Caption)
            $candidate = $window.FindFirst([Windows.Automation.TreeScope]::Descendants, $name)
            if ($candidate -and $candidate.Current.ControlType -eq [Windows.Automation.ControlType]::Button) { return $candidate }
        }
    }
    $button.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
}
function Complete-Setup($Process, [string]$Label, [int]$Expected) {
    Wait-DesktopCondition $Label 90 { if ($Process.HasExited) { $true } } | Out-Null
    if ($Process.ExitCode -ne $Expected) { throw "$Label returned $($Process.ExitCode), expected $Expected." }
}

function Invoke-FixtureWsl {
    # Windows PowerShell drops the double quotes inside a native argument.
    $quoted = @($args | ForEach-Object { ([string]$_) -replace '"', '\"' })
    & wsl.exe @quoted
    if ($LASTEXITCODE -ne 0) { throw "A disposable WSL fixture command failed ($LASTEXITCODE)." }
}
function Invoke-IsolatedWslRoleCheck([string]$RoleDistro, [string]$RoleSource) {
    # WSLg's X11 socket directory is read-only. The disposable Xvfb checks
    # need a filesystem socket that HCM can see and bind into the role sandbox.
    $roleCheck = @'
test "$WSL_DISTRO_NAME" = Hcm-Replacement-Ubuntu
mount -t tmpfs -o mode=1777,nodev,nosuid,noexec tmpfs /tmp/.X11-unix
exec python3 tests/native-continuity-snapshot.py "$@"
'@
    Invoke-FixtureWsl -d $RoleDistro -u root --cd $RoleSource --exec unshare --mount --propagation private bash -ec ($roleCheck.Replace("`r", "")) bash @args
}
function RegistrationId([string]$Name) {
    $matches = @(Get-ChildItem HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss |
        Where-Object { (Get-ItemProperty -LiteralPath $_.PSPath).DistributionName -ceq $Name })
    if ($matches.Count -ne 1) { throw "Expected exactly one $Name registration fixture." }
    return ([guid]$matches[0].PSChildName).ToString('D')
}
function Install-Pair([string]$Registration, [string]$Label) {
    $process = Start-Process -FilePath $Installer -ArgumentList "/deploy=$Registration" -PassThru
    try {
        Complete-Setup $process $Label 0
    } catch {
        $result = Join-Path $state 'last-deployment-check.json'
        if (Test-Path -LiteralPath $result) {
            $evidence = Get-Content -LiteralPath $result -Raw | ConvertFrom-Json
            if ($evidence.phase -cmatch '^[a-z-]{1,32}$') { Write-Output "Windows installer stopped at $($evidence.phase)." }
            if ($evidence.reason -cmatch '^(host-tree|worker|windows)-[a-z-]{1,20}$') { Write-Output "Package check refused at $($evidence.reason)." }
        }
        throw
    }
    if (Test-Path -LiteralPath (Join-Path $state 'package-transaction.json')) {
        throw 'The Windows transaction marker remained after a verified installation.'
    }
    $receipt = Get-Content -LiteralPath (Join-Path $state 'installed-pair.json') -Raw | ConvertFrom-Json
    if ($receipt.affected.Count -ne 1 -or $receipt.affected[0].id -cne $Registration) {
        throw 'The receipt did not identify the reviewed Ubuntu registration.'
    }
    $entry = Join-Path ([Environment]::GetFolderPath('Programs')) "$title.lnk"
    if (!(Test-Path -LiteralPath $entry -PathType Leaf)) { throw 'The installed Start menu entry is missing.' }
    $shortcut = (New-Object -ComObject WScript.Shell).CreateShortcut($entry)
    if ($shortcut.TargetPath -ine (Join-Path $root 'hcm-desktop.exe') -or
        $shortcut.Arguments -cne "--wsl-registration=$Registration") {
        throw 'The installed Start menu entry did not bind the exact launcher and registration.'
    }
    $maintenance = Join-Path $state ("remove-" + $receipt.maintenance + ".exe")
    $app = Get-ItemProperty -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\HermesContainerManager'
    if (!(Test-Path -LiteralPath $maintenance -PathType Leaf) -or $app.UninstallString -cne ('"' + $maintenance + '" /uninstall')) {
        throw 'The installed Windows Apps entry did not point to the verified maintenance executable.'
    }
}

function Open-InstalledManager {
    $link = Join-Path ([Environment]::GetFolderPath('Programs')) "$title.lnk"
    Start-Process -FilePath $link
    Wait-DesktopCondition 'Windows Start menu launched the verified paired manager' 45 {
        Get-Process -Name electron -ErrorAction SilentlyContinue | Where-Object {
            $_.Path -eq (Join-Path $root 'electron.exe') -and $_.MainWindowTitle -ceq $title
        } | Select-Object -First 1
    }
}

function Find-QuitBusyButton($Manager) {
    $process = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::ProcessIdProperty, [int]$Manager.Id)
    $busyMessage = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty,
        'Another HCM request is active. Wait for it to finish before quitting.')
    $okay = [Windows.Automation.PropertyCondition]::new(
        [Windows.Automation.AutomationElement]::NameProperty, 'OK')
    $desktop = [Windows.Automation.AutomationElement]::RootElement
    foreach ($nativeWindow in $desktop.FindAll([Windows.Automation.TreeScope]::Children, $process)) {
        try {
            if ($nativeWindow.FindFirst([Windows.Automation.TreeScope]::Descendants, $busyMessage)) {
                return $nativeWindow.FindFirst([Windows.Automation.TreeScope]::Descendants, $okay)
            }
        } catch [Windows.Automation.ElementNotAvailableException] {
            # The window closed while it was being inspected.
        }
    }
}

function Close-InstalledManager($Manager) {
    $keys = New-Object -ComObject WScript.Shell
    # A check can start before the Quit confirmation or as focus returns
    # after it. Accept only the explicit active-request refusal for a retry.
    for ($attempt = 1; $attempt -le 4 -and !$Manager.HasExited; $attempt++) {
        if (!$keys.AppActivate($Manager.Id)) { throw 'Could not focus the installed HCM manager.' }
        Start-Sleep -Seconds 10
        $keys.SendKeys('^q')
        try {
            Click-SetupButton 'Quit' 10
        } catch {
            $retryButton = Find-QuitBusyButton $Manager
            if (!$retryButton) { throw }
            $retryButton.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
            continue
        }
        $quitResult = Wait-DesktopCondition 'Voluntary quit of the paired Windows manager' 25 {
            if ($Manager.HasExited) { $true } else { Find-QuitBusyButton $Manager }
        }
        if ($quitResult -is [Windows.Automation.AutomationElement]) {
            $quitResult.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
        }
    }
    if (!$Manager.HasExited) { throw 'HCM refused four voluntary Quit attempts because a request was active.' }
    Wait-DesktopCondition 'Windows launcher exited after voluntary quit' 10 {
        $launchers = @(Get-Process -Name 'hcm-desktop' -ErrorAction SilentlyContinue |
            Where-Object { $_.Path -ieq (Join-Path $root 'hcm-desktop.exe') })
        if (!$launchers.Count) { $true }
    } | Out-Null
}

function Remove-InstalledPair([string]$Executable, [string]$Label, [string]$Argument = '/uninstall') {
    $remove = Start-Process -FilePath $Executable -ArgumentList $Argument -PassThru
    Click-SetupButton 'Remove HCM'
    Complete-Setup $remove $Label 0
    $entry = Join-Path ([Environment]::GetFolderPath('Programs')) "$title.lnk"
    $app = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\HermesContainerManager'
    foreach ($path in @($root, $entry, $app, (Join-Path $state 'installed-pair.json'),
            (Join-Path $state 'package-transaction.json'))) {
        if (Test-Path -LiteralPath $path) { throw "$Label left an HCM application entry or transaction record." }
    }
}

function Start-InterruptedRemoval([switch]$Moved) {
    # Model the saved state of a removal that stopped before or after the
    # program folder moved. Neither retry may report success and leave it.
    $pair = Get-Content -Raw (Join-Path $state 'installed-pair.json') | ConvertFrom-Json
    $serial = [guid]::NewGuid().ToString('N')
    $record = [ordered]@{
        sid=$pair.sid; operation='remove'; serial=$serial; host=$pair.host; linux=$pair.linux
        previousHost=$pair.host; previousLinux=$pair.linux; previousMaintenance=$pair.maintenance
        affected=@($pair.affected); phase='preflight'
    }
    [IO.File]::WriteAllText((Join-Path $state 'package-transaction.json'), ($record | ConvertTo-Json -Depth 6),
        [Text.UTF8Encoding]::new($false))
    if ($Moved) { Move-Item -LiteralPath $root -Destination (Join-Path (Split-Path $root) ".hcm-previous-$serial") }
}

function Confirm-MovedRemovalNamesRepair([string]$Executable) {
    $blocked = Start-Process -FilePath $Executable -ArgumentList '/uninstall' -PassThru
    $window = Wait-DesktopCondition 'Guidance after the program folder moved' 20 {
        $blocked.Refresh()
        if ($blocked.MainWindowHandle -ne 0) { [Windows.Automation.AutomationElement]::FromHandle($blocked.MainWindowHandle) }
    }
    $text = @($window.FindAll([Windows.Automation.TreeScope]::Descendants,
        [Windows.Automation.Condition]::TrueCondition) | ForEach-Object { $_.Current.Name }) -join ' '
    if ($text -cnotmatch 'matching Windows installer with /repair') { throw 'The removal entry did not name the repair command.' }
    $okay = $window.FindFirst([Windows.Automation.TreeScope]::Descendants,
        [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, 'OK'))
    if (!$okay) { throw 'The repair guidance could not be dismissed.' }
    $okay.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
    Complete-Setup $blocked 'Removal entry without its program folder' 1
}

function Confirm-SurvivingBackendRefusesReplacement([string]$Registration) {
    $backend = '/home/hcm-launch/.local/share/hermes-container-manager/backend'
    $guard = '/home/hcm-launch/.local/state/hcm-package/hcm-package-guard'
    $source = "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); runpy.run_module('hcm.desktop_session',run_name='__main__')"
    $encoded = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($source))
    $info = [Diagnostics.ProcessStartInfo]::new('wsl.exe',
        ('-d {0} --exec {1} --private -- /usr/bin/python3 -I -B -c "import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))" {2} {3}' -f $distro, $guard, $backend, $encoded))
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $pairPath = Join-Path $state 'installed-pair.json'
    $hostManifest = Join-Path $root 'host-files.json'
    $beforePair = (Get-FileHash -LiteralPath $pairPath).Hash
    $beforeHost = (Get-FileHash -LiteralPath $hostManifest).Hash
    $beforeLinux = Invoke-FixtureWsl -d $distro --exec sha256sum "$backend/backend-files.json"

    $worker = [Diagnostics.Process]::Start($info)
    try {
        # The backend writes its private readiness frame after taking both locks.
        $null = $worker.StandardError.ReadToEndAsync()
        $clock = [Diagnostics.Stopwatch]::StartNew()
        $line = $worker.StandardOutput.ReadLineAsync()
        if (!$line.Wait(20000)) {
            throw "Guarded WSL backend readiness timed out after $($clock.Elapsed.TotalSeconds)s (limit 20s)."
        }
        try { $ready = $line.Result | ConvertFrom-Json -ErrorAction Stop }
        catch { throw 'The guarded WSL backend did not provide a valid readiness frame.' }
        if ($ready.schema -ne 1 -or $ready.distribution -cne $distro -or $ready.pid -le 0 -or $worker.HasExited) {
            throw 'The independent backend did not remain active in the paired WSL registration.'
        }

        $attempt = Start-Process -FilePath $Installer -ArgumentList "/deploy=$Registration" -PassThru
        Complete-Setup $attempt 'Replacement while only the guarded WSL backend is active' 1
        $outcome = Get-Content -LiteralPath (Join-Path $state 'last-deployment-check.json') -Raw | ConvertFrom-Json
        if ($outcome.status -cne 'refused' -or $outcome.phase -cne 'verify-wsl-guard' -or $outcome.reason -cne 'worker-busy') {
            throw 'The replacement did not refuse specifically at the active WSL package guard.'
        }
        $afterLinux = Invoke-FixtureWsl -d $distro --exec sha256sum "$backend/backend-files.json"
        if ($worker.HasExited -or $beforeLinux -cne $afterLinux -or
            (Get-FileHash -LiteralPath $pairPath).Hash -ne $beforePair -or
            (Get-FileHash -LiteralPath $hostManifest).Hash -ne $beforeHost -or
            (Test-Path -LiteralPath (Join-Path $state 'package-transaction.json'))) {
            throw 'The WSL guard refusal changed the installed pair or interrupted the surviving backend.'
        }
    } finally {
        $worker.StandardInput.Close()
        $clock = [Diagnostics.Stopwatch]::StartNew()
        if (!$worker.WaitForExit(20000)) {
            $worker.Kill()
            throw "Guarded WSL backend shutdown timed out after $($clock.Elapsed.TotalSeconds)s (limit 20s)."
        }
        if ($worker.ExitCode -ne 0) { throw 'The guarded WSL backend did not stop cleanly after pipe closure.' }
        $worker.Dispose()
    }
    Install-Pair $Registration 'Replacement after the surviving WSL backend released its guard'
    Write-Output 'PASS: surviving WSL backend refused replacement without mutation, then allowed an idle retry'
}

Invoke-FixtureWsl -d $distro -u root --exec sh -ec "useradd -m -s /bin/bash hcm-launch; printf '\n[user]\ndefault=hcm-launch\n' >> /etc/wsl.conf"
Invoke-FixtureWsl --terminate $distro
$owner = (Invoke-FixtureWsl -d $distro --exec id -un | Out-String).Trim()
if ($owner -cne 'hcm-launch') { throw 'The test registration did not start as the ordinary fixture owner.' }
Invoke-FixtureWsl -d $distro --exec test -x /usr/bin/openssl
Invoke-FixtureWsl --terminate $distro
if (Test-Path -LiteralPath $root) { throw 'The native Windows installer check needs a fresh user installation.' }
$registration = RegistrationId $distro
if (!$InstallOnly -and !$Upgrade) {
    $replacement = 'Hcm-Replacement-Ubuntu'
    $rootfs = Join-Path $env:RUNNER_TEMP 'hcm-clean-fixture.tar'
    $replacementPath = Join-Path $env:RUNNER_TEMP $replacement
    Invoke-FixtureWsl --export $distro $rootfs
    New-Item -ItemType Directory -Path $replacementPath | Out-Null
    Invoke-FixtureWsl --import $replacement $replacementPath $rootfs --version 2
    Invoke-FixtureWsl -d $replacement -u hcm-launch --exec touch /home/hcm-launch/fixture-retained
    Invoke-FixtureWsl --terminate $replacement
}
Install-Pair $registration 'Initial paired Windows installation'
if ($InstallOnly) {
    Write-Output 'PASS: verified the installed Windows and WSL2 pair from the native EXE'
    return
}
& (Join-Path $root 'electron.exe') "$PSScriptRoot/installed-transfer.cjs" shell $distro | Out-Host
if ($LASTEXITCODE -ne 0) { throw 'Installed Windows transfer and reconnect failed.' }
# Model the durable boundary after Linux released the applied pair but before
# the Windows transaction was cleared. Use only this fixture's fresh receipt.
$transaction = Join-Path $state 'package-transaction.json'
$pairFile = Join-Path $state 'installed-pair.json'
$pair = Get-Content -Raw $pairFile | ConvertFrom-Json
$pending = [ordered]@{
    sid=$pair.sid; operation='install'; serial=[guid]::NewGuid().ToString('N')
    host=$pair.host; linux=$pair.linux; previousLinux=$null; previousHost=$null
    previousMaintenance=$null; affected=$pair.affected; phase='applied'
}
$expectedOwner = $pair.affected[0].owner
$pending.affected[0].owner = $expectedOwner + 1
$utf8 = [Text.UTF8Encoding]::new($false)
[IO.File]::WriteAllText($transaction, ($pending | ConvertTo-Json -Depth 6), $utf8)
$before = Get-FileHash -LiteralPath @($transaction, $pairFile, (Join-Path $root 'host-files.json'))
$wrong = Start-Process -FilePath $Installer -ArgumentList "/deploy=$registration" -PassThru
Wait-DesktopCondition 'Wrong owner refusal' 90 { if ($wrong.HasExited) { $true } } | Out-Null
if ($wrong.ExitCode -eq 0) { throw 'An inconsistent owner was accepted.' }
foreach ($item in $before) {
    if ((Get-FileHash -LiteralPath $item.Path).Hash -cne $item.Hash) { throw 'Refusal changed the deployment.' }
}
$pending.affected[0].owner = $expectedOwner
[IO.File]::WriteAllText($transaction, ($pending | ConvertTo-Json -Depth 6), $utf8)
Install-Pair $registration 'Resume the exact interrupted Windows pair'
if ($Upgrade) {
    # Move only the verified fixture registration and receipt aside to model
    # interruption before first registration, with both trees fully applied.
    $key = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\HermesContainerManager'
    $oldKey = 'HcmFixture-' + [guid]::NewGuid().ToString('N')
    Rename-Item -LiteralPath $key -NewName $oldKey
    Move-Item -LiteralPath $pairFile -Destination (Join-Path $env:RUNNER_TEMP 'fixture-prior.json')
    $pending.affected[0].owner = $expectedOwner + 1
    [IO.File]::WriteAllText($transaction, ($pending | ConvertTo-Json -Depth 6), $utf8)
    $before = Get-FileHash -LiteralPath @($transaction, (Join-Path $root 'host-files.json'))
    $Installer = $Second
    $attempt = Start-Process -FilePath $Installer -ArgumentList "/deploy=$registration" -PassThru
    Complete-Setup $attempt 'Cross-build owner mismatch' 1
    foreach ($item in $before) {
        if ((Get-FileHash -LiteralPath $item.Path).Hash -cne $item.Hash) { throw 'Legacy retry mutated the pair.' }
    }
    $pending.affected[0].owner = $expectedOwner
    [IO.File]::WriteAllText($transaction, ($pending | ConvertTo-Json -Depth 6), $utf8)
    Install-Pair $registration 'Finish the applied legacy pair before the new deployment'
    $next = Get-Content -Raw $pairFile | ConvertFrom-Json
    if ($next.linux.manifest -ceq $pair.linux.manifest) { throw 'Expected a new managed inventory.' }
    $source = (Invoke-FixtureWsl -d $distro --exec wslpath -a (Get-Location).Path | Out-String).Trim()
    Invoke-FixtureWsl -d $distro -u root --cd $source --exec bash tests/wsl-release-upgrade.bash --disposable
    Invoke-FixtureWsl --terminate $distro
    if ((RegistrationId $distro) -cne $registration) { throw 'OS upgrade changed registration identity.' }
    Invoke-FixtureWsl -d $distro --exec sh -ec '. /etc/os-release; test "$ID" = ubuntu; test "$VERSION_ID" = 26.04; test "$(id -un)" = hcm-launch'
    $receipt = '/home/hcm-launch/.local/state/hcm-package/wsl-pair.json'
    Invoke-FixtureWsl -d $distro --exec cp -p $receipt "$receipt.fixture"
    try {
        Invoke-FixtureWsl -d $distro --exec sed -i 's/[0-9a-f]\{64\}/ffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffffff/' $receipt
        $before = Get-FileHash -LiteralPath $pairFile
        $attempt = Start-Process -FilePath $Installer -ArgumentList "/deploy=$registration" -PassThru
        Complete-Setup $attempt 'Reject foreign Ubuntu receipt after release upgrade' 1
        if ((Get-FileHash -LiteralPath $pairFile).Hash -cne $before.Hash) { throw 'Changed the pair on refusal.' }
    } finally {
        Invoke-FixtureWsl -d $distro --exec mv "$receipt.fixture" $receipt
    }
    $repair = Start-Process -FilePath $Installer -ArgumentList '/repair' -PassThru
    Click-SetupButton 'Continue'
    Complete-Setup $repair 'Repair after Ubuntu LTS upgrade' 0
    $manager = Open-InstalledManager
    Close-InstalledManager $manager
    $current = Get-Content -Raw $pairFile | ConvertFrom-Json
    Remove-InstalledPair (Join-Path $state ("remove-" + $current.maintenance + ".exe")) 'Removal after Ubuntu LTS upgrade'
    Invoke-FixtureWsl -d $distro --exec test ! -e /home/hcm-launch/.local/share/hermes-container-manager/backend
    return
}
Invoke-FixtureWsl --terminate $distro
$repair = Start-Process -FilePath $Installer -ArgumentList '/repair' -PassThru
Click-SetupButton 'Continue'
Complete-Setup $repair 'Windows repair of a registered, stopped Ubuntu copy' 0
$manager = Open-InstalledManager
$before = Get-FileHash -LiteralPath (Join-Path $root 'host-files.json')
$busy = Start-Process -FilePath $Installer -ArgumentList '/uninstall' -PassThru
# The stable guard refuses before opening the setup controller.
$refusalWindow = Wait-DesktopCondition 'Busy Windows package refusal' 20 {
    $busy.Refresh()
    if ($busy.MainWindowHandle -ne 0) {
        [Windows.Automation.AutomationElement]::FromHandle($busy.MainWindowHandle)
    }
}
$okay = $refusalWindow.FindFirst([Windows.Automation.TreeScope]::Descendants,
    [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, 'OK'))
if (!$okay) { throw 'The package guard refusal could not be dismissed.' }
$okay.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
Complete-Setup $busy 'Refusal during active Windows session' 1
if ((Get-FileHash -LiteralPath (Join-Path $root 'host-files.json')).Hash -ne $before.Hash) {
    throw 'Busy refusal changed the installed host.'
}
Close-InstalledManager $manager
Confirm-SurvivingBackendRefusesReplacement $registration
# This is the freshly created, disposable CI registration, with fixture files only.
Invoke-FixtureWsl --unregister $distro
$first = $Installer
$installed = Get-Content -Raw (Join-Path $state 'installed-pair.json') | ConvertFrom-Json
Start-InterruptedRemoval -Moved
Confirm-MovedRemovalNamesRepair (Join-Path $state ("remove-" + $installed.maintenance + ".exe"))
Remove-InstalledPair $Installer 'Windows removal finished by repair after proven registration absence' '/repair'
if (Get-ChildItem -Force -LiteralPath (Split-Path $root) -Filter '.hcm-previous-*') { throw 'Removal left the moved program folder.' }
$Installer = $Second
$unknown = Join-Path $state 'hermes-container-manager-setup.exe'
[IO.File]::WriteAllText($unknown, 'fixture')
Write-Output 'PASS: actual EXE paired installation, Start menu launch, busy refusal and removal after proven WSL absence'

Invoke-FixtureWsl -d $replacement -u hcm-launch --exec sh -ec 'test -f ~/fixture-retained; test ! -e ~/.local/share/hermes-container-manager'
$replacementId = RegistrationId $replacement
if ($replacementId -ceq $registration) { throw 'The replacement registration did not have a distinct GUID.' }
Install-Pair $replacementId 'Explicitly selected replacement Ubuntu installation'
Invoke-FixtureWsl -d $replacement -u hcm-launch --exec sh -ec 'test -f ~/fixture-retained; test -f ~/.local/share/hermes-container-manager/backend/VERSION'
Write-Output 'PASS: stopped registration repaired and explicitly selected replacement installed while preserving its existing files'

# Attach only a new, named test image and confirm the storage cmdlets resolve it
# to an empty virtual disk before initializing it.
$storageFixture = Join-Path $env:RUNNER_TEMP ('hcm-exfat-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Path $storageFixture | Out-Null
$image = Join-Path $storageFixture 'unsupported.vhd'
$commands = Join-Path $storageFixture 'diskpart.txt'
try {
    [IO.File]::WriteAllLines($commands, @(
        ('create vdisk file="' + $image + '" maximum=128 type=expandable'),
        ('select vdisk file="' + $image + '"'),
        'attach vdisk'
    ))
    & "$env:SystemRoot\System32\diskpart.exe" /s $commands | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not attach the disposable exFAT test image.' }
    $virtual = @(Get-DiskImage -ImagePath $image | Get-Disk)
    if ($virtual.Count -ne 1 -or $virtual[0].PartitionStyle -cne 'RAW' -or $virtual[0].Size -ne 128MB) {
        throw 'Could not verify the empty virtual disk. No disk was formatted.'
    }
    $initialized = Initialize-Disk -InputObject $virtual[0] -PartitionStyle MBR -PassThru
    $partition = New-Partition -DiskNumber $initialized.Number -UseMaximumSize -AssignDriveLetter
    $volume = Format-Volume -Partition $partition -FileSystem exFAT -NewFileSystemLabel 'HCM evidence' -Confirm:$false
    if ($volume.FileSystem -ine 'exFAT' -or $volume.DriveLetter -notmatch '^[A-Z]$') {
        throw 'The disposable exFAT volume did not finish mounting.'
    }
    $destination = Join-Path "$($volume.DriveLetter):\" 'fixture.txt'
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    try {
        $acl = Get-Acl -LiteralPath $storageFixture
        $acl.SetOwner($identity.User)
        Set-Acl -LiteralPath $storageFixture -AclObject $acl
    } finally { $identity.Dispose() }
    $env:HCM_STORAGE_FIXTURE_CONTROL = Join-Path $storageFixture 'fixture.txt'
    $env:HCM_STORAGE_FIXTURE_DESTINATION = $destination
    $env:HCM_STORAGE_FIXTURE_LAUNCHER = Join-Path $root 'hcm-desktop.exe'
    @'
const assert = require('node:assert/strict');
const { windowsOutputParent } = require('./desktop/native-output.cjs');
(async () => {
    const launcher = process.env.HCM_STORAGE_FIXTURE_LAUNCHER;
    assert.ok(await windowsOutputParent(launcher, process.env.HCM_STORAGE_FIXTURE_CONTROL),
        'The launcher did not accept the positive NTFS control.');
    const parent = await windowsOutputParent(launcher, process.env.HCM_STORAGE_FIXTURE_DESTINATION);
    assert.equal(parent, null, 'The launcher accepted an unsupported exFAT destination.');
})().catch(error => { console.error(error.message); process.exitCode = 1; });
'@ | node -
    if ($LASTEXITCODE -ne 0 -or (Test-Path -LiteralPath $destination)) {
        throw 'The native output helper did not safely refuse the exFAT volume.'
    }
    Write-Output 'PASS: native Windows output refused a real exFAT destination without writing'
    node tests/native-large-output.cjs $storageFixture $env:HCM_STORAGE_FIXTURE_LAUNCHER
    if ($LASTEXITCODE -ne 0) { throw 'The installed Windows launcher failed the large NTFS publication fixture.' }
} finally {
    Remove-Item Env:HCM_STORAGE_FIXTURE_DESTINATION,Env:HCM_STORAGE_FIXTURE_LAUNCHER,Env:HCM_STORAGE_FIXTURE_CONTROL -ErrorAction SilentlyContinue
    if (Test-Path -LiteralPath $image) {
        if ((Get-DiskImage -ImagePath $image).Attached) { Dismount-DiskImage -ImagePath $image }
    }
    Remove-Item -LiteralPath $storageFixture -Recurse
}

# This registration survives normal uninstall. Exercise its retained tools
# independently of the earlier case where the first registration is absent.
$source = (Invoke-FixtureWsl -d $replacement --exec wslpath -a (Get-Location).Path | Out-String).Trim()
$backend = '/home/hcm-launch/.local/share/hermes-container-manager/backend'
Invoke-FixtureWsl -d $replacement -u root --cd $source --exec bash tests/prepare-native-continuity.bash --disposable hcm-launch $backend desktop-package
Invoke-FixtureWsl -d $replacement -u root --exec apt-get install -y -qq git
Invoke-FixtureWsl -d $replacement --cd $source --exec bash tests/wsl-extracted-removal.bash --disposable
$serviceBefore = (Invoke-FixtureWsl -d $replacement --exec systemctl show -p InvocationID --value hermes-config-manager.service | Out-String).Trim()
Install-Pair $replacementId 'Repeat deployment without changing the protected service'
$serviceAfter = (Invoke-FixtureWsl -d $replacement --exec systemctl show -p InvocationID --value hermes-config-manager.service | Out-String).Trim()
if (-not $serviceBefore -or $serviceBefore -cne $serviceAfter) { throw 'The protected service changed during package deployment.' }
$manager = Open-InstalledManager
Wait-DesktopCondition 'Publication of independent WSL removal and role entries' 30 {
    $published = Invoke-FixtureWsl -d $replacement --exec sh -c 'if test -x ~/.local/bin/hermes-managed-remove && test -f ~/.local/share/applications/hcm-hermes-local.desktop && test -f ~/.local/share/applications/hcm-hermes-cloud.desktop; then printf ready; fi'
    if (($published | Out-String).Trim() -ceq 'ready') { $true }
} | Out-Null
Close-InstalledManager $manager
Invoke-IsolatedWslRoleCheck $replacement $source hcm-launch $backend --installed-roles /home/hcm-launch/.local/share
$guardPath = '/home/hcm-launch/.local/state/hcm-package/hcm-package-guard'
Invoke-FixtureWsl -d $replacement --cd $source --exec $guardPath --private -- /usr/bin/python3 -I -B tests/native-settlement.py $backend before
Invoke-FixtureWsl --shutdown
Wait-DesktopCondition 'Restart protected service for settlement' 60 {
    $result = Invoke-FixtureWsl -d $replacement --exec sh -c 'if systemctl is-active --quiet hermes-config-manager.service; then printf ready; fi'
    if (($result | Out-String).Trim() -ceq 'ready') { $true }
} | Out-Null
Invoke-FixtureWsl -d $replacement --cd $source --exec $guardPath --private -- /usr/bin/python3 -I -B tests/native-settlement.py $backend after
$retained = (Invoke-FixtureWsl -d $replacement --cd $source --exec bash tests/wsl-retained-tools.bash --disposable installed | Out-String).Trim()
Start-InterruptedRemoval
$bootBefore = (Invoke-FixtureWsl -d $replacement --exec cat /proc/sys/kernel/random/boot_id | Out-String).Trim()
Remove-InstalledPair (Join-Path $state ("remove-" + (Get-Content -Raw (Join-Path $state 'installed-pair.json') | ConvertFrom-Json).maintenance + ".exe")) 'Windows uninstall with a retained Ubuntu registration'
if ((RegistrationId $replacement) -cne $replacementId) { throw 'The reviewed Ubuntu registration changed during uninstall.' }
$removed = (Invoke-FixtureWsl -d $replacement --cd $source --exec bash tests/wsl-retained-tools.bash --disposable removed | Out-String).Trim()
if (!$retained -or $retained -cne $removed) { throw 'Normal uninstall changed the independent launcher, icons or owner fixture.' }

Invoke-FixtureWsl --shutdown
$bootAfter = (Invoke-FixtureWsl -d $replacement --exec cat /proc/sys/kernel/random/boot_id | Out-String).Trim()
if ($bootBefore -notmatch '^[a-f0-9-]{36}$' -or $bootAfter -notmatch '^[a-f0-9-]{36}$' -or $bootBefore -ceq $bootAfter) {
    throw 'The fixture did not establish a new WSL kernel boot after package removal.'
}
Wait-DesktopCondition 'Protected service restarted in retained Ubuntu' 60 {
    $service = Invoke-FixtureWsl -d $replacement --exec sh -c 'if systemctl is-active --quiet hermes-config-manager.service; then printf ready; fi'
    if (($service | Out-String).Trim() -ceq 'ready') { $true }
} | Out-Null
$afterReview = (Invoke-FixtureWsl -d $replacement --cd $source --exec bash tests/wsl-retained-tools.bash --disposable review | Out-String).Trim()
if ($afterReview -cne $retained) { throw 'Reboot or cancelled removal review changed the independent files.' }
Invoke-IsolatedWslRoleCheck $replacement $source hcm-launch $backend --after-wsl-reboot $bootAfter
$afterRoles = (Invoke-FixtureWsl -d $replacement --cd $source --exec bash tests/wsl-retained-tools.bash --disposable removed | Out-String).Trim()
if ($afterRoles -cne $retained) { throw 'Launching the two roles changed the retained entry and tools inventory.' }
Invoke-FixtureWsl -d $replacement -u root --cd $source --exec python3 tests/native-removal-recovery.py interrupt
Invoke-FixtureWsl --shutdown
Invoke-FixtureWsl -d $replacement -u root --cd $source --exec python3 tests/native-removal-recovery.py recover
$Installer = $first
if ([IO.File]::ReadAllText($unknown) -cne 'fixture') { throw 'An unknown legacy file changed.' }
Install-Pair $replacementId 'Reinstall after retained WSL tools survived a reboot'
Write-Output 'PASS: normal Windows uninstall retained the registered WSL tools across reboot and accepted an idle reinstall'

# A second, clean registration must not inherit the retained service or tools.
$additional = 'Hcm-Additional-Ubuntu'
$additionalPath = Join-Path $env:RUNNER_TEMP $additional
New-Item -ItemType Directory -Path $additionalPath | Out-Null
Invoke-FixtureWsl --import $additional $additionalPath $rootfs --version 2
Remove-Item -LiteralPath $rootfs
$additionalId = RegistrationId $additional
$selection = Join-Path $env:APPDATA 'hermes-container-manager\wsl-selection.json'
$launcher = Join-Path $root 'hcm-desktop.exe'
function Confirm-Selection($Manager, [string]$Name, [string]$Registration) {
    Wait-DesktopCondition "Selected $Name in the original manager" 45 {
        $Manager.Refresh()
        if ($Manager.HasExited) { throw 'Switching terminated the original manager.' }
        if ($Manager.MainWindowTitle -ceq $title -and (Test-Path -LiteralPath $selection)) {
            $saved = Get-Content -LiteralPath $selection -Raw | ConvertFrom-Json
            if ($saved.name -ceq $Name -and $saved.id -ceq $Registration) { $true }
        }
    } | Out-Null
    Invoke-FixtureWsl -d $Name --exec sh -ec 'p="$HOME/.local/state/hermes-config-manager/session.lock"; test -f "$p"; if flock -n "$p" true; then exit 1; else test "$?" = 1; fi'
}
$manager = Open-InstalledManager
Confirm-Selection $manager $replacement $replacementId
Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$additionalId"
Click-SetupButton 'OK'
Confirm-Selection $manager $replacement $replacementId
Close-InstalledManager $manager
$add = Start-Process -FilePath $Installer -PassThru
Click-SetupButton 'Add distribution'
Click-SetupButton $additional
Click-SetupButton 'Continue'
Complete-Setup $add 'Normal additional deployment' 0
$both = Get-Content -Raw $pairFile | ConvertFrom-Json
if ($both.affected.Count -ne 2 -or $both.affected.id -cnotcontains $replacementId -or
    $both.affected.id -cnotcontains $additionalId) { throw 'Pair receipt lost a deployment.' }
Invoke-FixtureWsl -d $additional --exec sh -ec 'test ! -e ~/.local/share/hermes-managed-tools; test -f ~/.local/share/hermes-container-manager/backend/VERSION'
$manager = Open-InstalledManager
Confirm-Selection $manager $additional $additionalId
# Model a stale registration binding and an incomplete guarded Linux deployment.
$binding = [IO.File]::ReadAllBytes($pairFile)
try {
    $target = @($both.affected | Where-Object { $_.id -ceq $replacementId })
    if ($target.Count -ne 1) { throw 'Expected one destination binding.' }
    $target[0].id = [guid]::NewGuid().ToString('D')
    [IO.File]::WriteAllText($pairFile, ($both | ConvertTo-Json -Depth 6), $utf8)
    Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$replacementId"
    Click-SetupButton 'OK'
    Confirm-Selection $manager $additional $additionalId
} finally {
    [IO.File]::WriteAllBytes($pairFile, $binding)
}
Invoke-FixtureWsl -d $replacement --exec mv "$backend/VERSION" "$backend/VERSION.fixture"
try {
    Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$replacementId"
    Click-SetupButton 'OK'
    Confirm-Selection $manager $additional $additionalId
} finally {
    Invoke-FixtureWsl -d $replacement --exec mv "$backend/VERSION.fixture" "$backend/VERSION"
}
# Keep the destination's real Cloud lock across preflight, without launching
# another graphical client or changing the service in that registration.
$hold = @'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from hcm.desktop_client import desktop_lock
with desktop_lock(Path.home() / ".local/state/hermes-config-manager", "cloud") as acquired:
    assert acquired
    print("locked", flush=True)
    sys.stdin.read()
'@
$encoded = [Convert]::ToBase64String([Text.Encoding]::ASCII.GetBytes($hold))
$info = [Diagnostics.ProcessStartInfo]::new('wsl.exe',
    ('-d {0} --exec /usr/bin/python3 -I -B -c "import base64,sys;exec(base64.b64decode(sys.argv.pop(1)))" {1} {2}' -f $replacement, $encoded, $backend))
$info.UseShellExecute = $false
$info.CreateNoWindow = $true
$info.RedirectStandardInput = $true
$info.RedirectStandardOutput = $true
$holder = [Diagnostics.Process]::Start($info)
try {
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $ready = $holder.StandardOutput.ReadLineAsync()
    if (!$ready.Wait(20000)) { throw "Destination lock readiness timed out after $($clock.Elapsed.TotalSeconds)s (limit 20s)." }
    if ($ready.Result -cne 'locked') { throw 'Destination Cloud lock was unavailable.' }
    Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$replacementId"
    Click-SetupButton 'OK'
    Confirm-Selection $manager $additional $additionalId
} finally {
    $holder.StandardInput.Close()
    $clock = [Diagnostics.Stopwatch]::StartNew()
    if (!$holder.WaitForExit(20000)) { throw "Destination lock release timed out after $($clock.Elapsed.TotalSeconds)s (limit 20s)." }
    if ($holder.ExitCode -ne 0) { throw 'Destination lock holder failed.' }
    $holder.Dispose()
}
Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$replacementId"
Click-SetupButton 'Cancel'
Confirm-Selection $manager $additional $additionalId
$keys = New-Object -ComObject WScript.Shell
if (!$keys.AppActivate($manager.Id)) { throw 'Cannot activate the distribution menu.' }
# Focus the single application menu, open it and choose Switch Ubuntu.
$keys.SendKeys('{F10}{DOWN}{ENTER}')
Click-SetupButton $replacement
Click-SetupButton 'Switch'
Confirm-Selection $manager $replacement $replacementId
Start-Process -FilePath $launcher -ArgumentList "--wsl-registration=$additionalId"
Click-SetupButton 'Switch'
Confirm-Selection $manager $additional $additionalId
Close-InstalledManager $manager
Invoke-FixtureWsl -d $replacement --exec test -f /home/hcm-launch/fixture-retained
Write-Output 'PASS: undeployed shortcut preserved the old session, Add distribution deployed both, menu and alternate shortcut switched back'
