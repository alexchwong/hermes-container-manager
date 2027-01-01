'use strict';

const { eligibleRegistration, findRegistration } = require('../desktop/wsl-registration.cjs');

const NOTICE = 'Restore access to WSL from the original Windows account and retry. Keep registered and stopped Ubuntu distributions.';

function installationTargets(registrations, sid, affected, operation, chosen) {
    if (!Array.isArray(registrations) || !Array.isArray(affected) ||
        !['install', 'repair', 'remove'].includes(operation)) throw new Error(NOTICE);
    const absent = [];
    const present = [];
    const seen = new Set();
    for (const target of affected) {
        if (target.sid !== sid || typeof target.id !== 'string' || seen.has(target.id)) throw new Error(NOTICE);
        seen.add(target.id);
        const registration = findRegistration(registrations, target.name, target.id);
        if (!registration) absent.push(target);
        else present.push(registration);
    }
    if (operation === 'remove') return { present, absent };
    if (!present.length && !chosen) {
        throw new Error('Choose a validated replacement Ubuntu WSL2 distribution before deploying the Windows and Linux pair.');
    }
    if (chosen) {
        const actual = findRegistration(registrations, chosen.name, chosen.id);
        if (!actual || !eligibleRegistration(actual)) throw new Error(NOTICE);
        if (!present.some((entry) => entry.id === actual.id)) present.push(actual);
    }
    if (present.some((entry) => !eligibleRegistration(entry))) throw new Error(NOTICE);
    return { present, absent };
}

async function guardInstallTargets(targets, preflight) {
    const held = [];
    try {
        for (const registration of targets.present) held.push(await preflight(registration));
        return held;
    } catch (error) {
        await Promise.allSettled(held.reverse().map(lease => lease.close()));
        throw error;
    }
}

module.exports = { guardInstallTargets, installationTargets };
