'use strict';

const { execFile } = require('node:child_process');
const path = require('node:path');
const { promisify } = require('node:util');

const execFileAsync = promisify(execFile);
const SID = /^S-[0-9]+(?:-[0-9]+)+$/;
const GUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i;
const DISCOVERY_ERROR = 'WSL registrations could not be verified for this Windows account. Restore access to WSL and retry.';

// Use the Windows user's registration store. Names are collected before
// checking version, distribution eligibility or whether anything is running.
const ENUMERATE = String.raw`
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
try {
    $sid = $identity.User.Value
} finally {
    $identity.Dispose()
}
function Read-Registrations {
    $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Software\Microsoft\Windows\CurrentVersion\Lxss')
    if ($null -eq $key) { return }
    try {
        foreach ($name in @($key.GetSubKeyNames() | Sort-Object -CaseSensitive)) {
            $id = [guid]::Parse($name).ToString()
            $entry = $key.OpenSubKey($name)
            if ($null -eq $entry) { throw 'A WSL registration changed.' }
            try {
                $distribution = $entry.GetValue('DistributionName', $null)
                $version = $entry.GetValue('Version', $null)
                if ($distribution -isnot [string] -or
                    ($null -ne $version -and $version -isnot [int])) {
                    throw 'A WSL registration has invalid identity data.'
                }
                [ordered]@{ id = $id; name = $distribution; version = $version }
            } finally {
                $entry.Dispose()
            }
        }
    } finally {
        $key.Dispose()
    }
}
$registrations = @(Read-Registrations)
$current = @(Read-Registrations)
if ((ConvertTo-Json -Compress -InputObject $registrations) -cne
    (ConvertTo-Json -Compress -InputObject $current)) {
    throw 'The list of WSL registrations changed.'
}
ConvertTo-Json -Compress -Depth 3 -InputObject ([ordered]@{ schema = 1; sid = $sid; registrations = $registrations })
`;

function registrationName(value) {
    return typeof value === 'string' && value.length > 0 && value.length <= 256 &&
        value === value.trim() && !/[\u0000-\u001f\u007f]/.test(value);
}

function parseRegistrations(output, expectedSid) {
    if (typeof expectedSid !== 'string' || !SID.test(expectedSid)) {
        throw new Error(DISCOVERY_ERROR);
    }
    const document = JSON.parse(output);
    if (!document || document.schema !== 1 || document.sid !== expectedSid ||
        !Array.isArray(document.registrations)) {
        throw new Error(DISCOVERY_ERROR);
    }
    const ids = new Set();
    const names = new Set();
    const entries = document.registrations.map((entry) => {
        if (!entry || typeof entry.id !== 'string' || !GUID.test(entry.id) ||
            !registrationName(entry.name) || (entry.version !== null && !Number.isSafeInteger(entry.version))) {
            throw new Error(DISCOVERY_ERROR);
        }
        const id = entry.id.toLowerCase();
        const name = entry.name.toUpperCase();
        if (ids.has(id) || names.has(name)) {
            throw new Error(DISCOVERY_ERROR);
        }
        ids.add(id);
        names.add(name);
        return Object.freeze({ id, name: entry.name, version: entry.version });
    });
    return Object.freeze(entries);
}

async function discoverRegistrations(expectedSid) {
    if (process.platform !== 'win32' || !process.env.SystemRoot) {
        throw new Error(DISCOVERY_ERROR);
    }
    const executable = path.join(process.env.SystemRoot, 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
    try {
        const { stdout } = await execFileAsync(executable,
            ['-NoProfile', '-NonInteractive', '-EncodedCommand', Buffer.from(ENUMERATE, 'utf16le').toString('base64')], {
                windowsHide: true,
                timeout: 10000,
                maxBuffer: 1024 * 1024,
            });
        return parseRegistrations(stdout, expectedSid);
    } catch {
        throw new Error(DISCOVERY_ERROR);
    }
}

function findRegistration(registrations, name, id) {
    if (!registrationName(name) || (id !== undefined && (typeof id !== 'string' || !GUID.test(id)))) {
        throw new Error(DISCOVERY_ERROR);
    }
    const match = registrations.find((entry) => entry.name.toUpperCase() === name.toUpperCase());
    if (id !== undefined) {
        const canonicalId = id.toLowerCase();
        if ((match && match.id !== canonicalId) ||
            (!match && registrations.some((entry) => entry.id === canonicalId))) {
            throw new Error(DISCOVERY_ERROR);
        }
    }
    return match ?? null;
}

function eligibleRegistration(entry) {
    return entry.version === 2 && /^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$/.test(entry.name);
}

function shortcutRegistration(args, registrations) {
    if (args.length === 0) return null;
    const prefix = '--wsl-registration=';
    const id = args.length === 1 && args[0].startsWith(prefix)
        ? args[0].slice(prefix.length).toLowerCase() : '';
    if (!GUID.test(id)) {
        throw new Error('The HCM shortcut has an invalid WSL registration. Open HCM from the Start menu and repair the shortcut.');
    }
    const chosen = registrations.find((entry) => entry.id === id && eligibleRegistration(entry));
    if (!chosen) {
        throw new Error('The Ubuntu registration for this shortcut is unavailable. Open HCM from the Start menu to choose a replacement.');
    }
    return chosen;
}

async function preferredRegistration(registrations, sid, remembered, hasLegacyRecord) {
    if (remembered !== null) {
        if (remembered.sid !== sid || typeof remembered.id !== 'string') return null;
        try {
            const match = findRegistration(registrations, remembered.name, remembered.id);
            return match && eligibleRegistration(match) ? match : null;
        } catch {
            return null;
        }
    }
    const candidates = registrations.filter(eligibleRegistration);
    const legacy = [];
    for (const candidate of candidates) {
        if (await hasLegacyRecord(candidate)) legacy.push(candidate);
    }
    if (legacy.length === 1) return legacy[0];
    return legacy.length === 0 && candidates.length === 1 ? candidates[0] : null;
}

module.exports = { discoverRegistrations, eligibleRegistration, findRegistration, parseRegistrations,
    preferredRegistration, shortcutRegistration };
