# Operates only on a fresh GitHub-hosted Windows test registration.
param([Parameter(Mandatory)][string]$Installer, [switch]$InstallOnly)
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
function Click-SetupButton([string]$Label) {
    $button = Wait-DesktopCondition "HCM installer button $Label" 45 {
        $names = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $title)
        $windows = [Windows.Automation.AutomationElement]::RootElement.FindAll([Windows.Automation.TreeScope]::Children, $names)
        foreach ($window in $windows) {
            $name = [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, $Label)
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

wsl.exe -d $distro -u root --exec sh -ec 'useradd -m -s /bin/bash hcm-launch; printf "\n[user]\ndefault=hcm-launch\n" >> /etc/wsl.conf'
wsl.exe --terminate $distro
if (Test-Path -LiteralPath $root) { throw 'The native Windows installer check needs a fresh user installation.' }
$registrations = @(Get-ChildItem HKCU:\Software\Microsoft\Windows\CurrentVersion\Lxss |
    Where-Object { (Get-ItemProperty -LiteralPath $_.PSPath).DistributionName -ceq $distro })
if ($registrations.Count -ne 1) { throw 'Expected exactly one Ubuntu registration fixture.' }
$registration = ([guid]$registrations[0].PSChildName).ToString('D')
$fresh = Start-Process -FilePath $Installer -ArgumentList "/deploy=$registration" -PassThru
try {
    Complete-Setup $fresh 'Initial paired Windows installation' 0
} catch {
    $result = Join-Path $state 'last-deployment-check.json'
    if (Test-Path -LiteralPath $result) {
        $evidence = Get-Content -LiteralPath $result -Raw | ConvertFrom-Json
        if ($evidence.phase -cmatch '^[a-z-]{1,32}$') { Write-Output "Windows installer stopped at $($evidence.phase)." }
    }
    throw
}
if (Test-Path -LiteralPath (Join-Path $state 'package-transaction.json')) { throw 'The Windows transaction marker remained after a verified installation.' }
$receipt = Get-Content -LiteralPath (Join-Path $state 'installed-pair.json') -Raw | ConvertFrom-Json
if ($receipt.affected.Count -ne 1 -or $receipt.affected[0].name -cne $distro) { throw 'The receipt did not identify the reviewed Ubuntu registration.' }
if ($InstallOnly) {
    Write-Output 'PASS: verified the installed Windows and WSL2 pair from the native EXE'
    return
}
$link = Join-Path ([Environment]::GetFolderPath('Programs')) "$title.lnk"
Start-Process -FilePath $link
$manager = Wait-DesktopCondition 'Windows Start menu launched the verified paired manager' 45 {
    Get-Process -Name electron -ErrorAction SilentlyContinue | Where-Object {
        $_.Path -eq (Join-Path $root 'electron.exe') -and $_.MainWindowTitle -ceq $title
    } | Select-Object -First 1
}
$before = Get-FileHash -LiteralPath (Join-Path $root 'host-files.json')
$busy = Start-Process -FilePath $Installer -ArgumentList '/uninstall' -PassThru
# The stable guard refuses before opening the setup controller.
$error = Wait-DesktopCondition 'Busy Windows package refusal' 20 {
    $busy.Refresh()
    if ($busy.MainWindowHandle -ne 0) {
        [Windows.Automation.AutomationElement]::FromHandle($busy.MainWindowHandle)
    }
}
$okay = $error.FindFirst([Windows.Automation.TreeScope]::Descendants,
    [Windows.Automation.PropertyCondition]::new([Windows.Automation.AutomationElement]::NameProperty, 'OK'))
if (!$okay) { throw 'The package guard refusal could not be dismissed.' }
$okay.GetCurrentPattern([Windows.Automation.InvokePattern]::Pattern).Invoke()
Complete-Setup $busy 'Refusal during active Windows session' 1
if ((Get-FileHash -LiteralPath (Join-Path $root 'host-files.json')).Hash -ne $before.Hash) {
    throw 'Busy refusal changed the installed host.'
}
$keys = New-Object -ComObject WScript.Shell
if (!$keys.AppActivate($manager.Id)) { throw 'Could not focus the installed HCM manager.' }
$keys.SendKeys('^q')
Click-SetupButton 'Quit'
Wait-DesktopCondition 'Voluntary quit of the paired Windows manager' 25 {
    if ($manager.HasExited) { $true }
} | Out-Null
# This is the freshly created, disposable CI registration, with fixture files only.
wsl.exe --unregister $distro
$remove = Start-Process -FilePath $Installer -ArgumentList '/uninstall' -PassThru
Click-SetupButton 'Remove HCM'
Complete-Setup $remove 'Windows uninstall after proven registration absence' 0
if ((Test-Path -LiteralPath $root) -or (Test-Path -LiteralPath (Join-Path $state 'package-transaction.json'))) {
    throw 'The verified Windows-only removal left an application or transaction marker.'
}
Write-Output 'PASS: actual EXE paired installation, Start menu launch, busy refusal and removal after proven WSL absence'
