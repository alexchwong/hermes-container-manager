'use strict';

const { guardInstallTargets, installationTargets } = require('../packaging/windows-install-selection.cjs');

const assert = require('node:assert/strict');
const { execFileSync } = require('node:child_process');
const path = require('node:path');
const test = require('node:test');
const { discoverRegistrations, findRegistration, parseRegistrations, preferredRegistration,
    shortcutRegistration } = require('../desktop/wsl-registration.cjs');

const sid = 'S-1-5-21-11-22-33-1001';
const ubuntu = { id: '11111111-aaaa-4444-8888-111111111111', name: 'Ubuntu-24.04', version: 2 };
const legacy = { id: '22222222-aaaa-4444-8888-222222222222', name: 'Imported Legacy WSL', version: 1 };
const unknown = { id: '33333333-aaaa-4444-8888-333333333333', name: 'Unknown version', version: null };
const encode = (registrations, owner = sid) => JSON.stringify({ schema: 1, sid: owner, registrations });

test('defaults only to an unchanged choice, a sole legacy match or a sole eligible registration', async () => {
    const second = { id: '44444444-aaaa-4444-8888-444444444444', name: 'Ubuntu-26.04', version: 2 };
    const entries = parseRegistrations(encode([ubuntu, second, legacy]), sid);
    const none = () => false;
    const mustNotReadLegacy = () => assert.fail('A saved choice requires revalidation or explicit replacement');
    assert.equal(await preferredRegistration([], sid, null, none), null);
    assert.deepEqual(await preferredRegistration([legacy, ubuntu], sid, null, none), ubuntu);
    assert.equal(await preferredRegistration(entries, sid, null, none), null);
    assert.deepEqual(await preferredRegistration(entries, sid, null, (entry) => entry.id === second.id), second);
    assert.equal(await preferredRegistration(entries, sid, null, () => true), null);
    assert.deepEqual(await preferredRegistration(entries, sid, { ...ubuntu, sid }, mustNotReadLegacy), ubuntu);
    assert.equal(await preferredRegistration(entries, sid, { name: ubuntu.name, sid }, mustNotReadLegacy), null);
    assert.equal(await preferredRegistration([second], sid, { ...ubuntu, sid }, mustNotReadLegacy), null);
    assert.equal(await preferredRegistration([second], sid, { ...second, sid: sid + '0' }, mustNotReadLegacy), null);
    assert.equal(await preferredRegistration([second], sid, { ...second, id: ubuntu.id, sid }, mustNotReadLegacy), null);
});

test('a shortcut resolves its exact WSL2 registration or refuses without falling back', () => {
    const entries = parseRegistrations(encode([ubuntu, legacy]), sid);
    assert.deepEqual(shortcutRegistration(['--wsl-registration=' + ubuntu.id], entries), ubuntu);
    assert.equal(shortcutRegistration([], entries), null);
    assert.throws(() => shortcutRegistration(['--wsl-registration=' + legacy.id], entries), /unavailable/);
    assert.throws(() => shortcutRegistration(['--wsl-registration=' + unknown.id], entries), /unavailable/);
    assert.throws(() => shortcutRegistration(['--wsl-registration=' + ubuntu.id, '--no-sandbox'], entries), /invalid/);
});

test('registered entries remain visible regardless of release, name spacing or version', () => {
    const entries = parseRegistrations(encode([ubuntu, legacy, unknown]), sid);
    assert.deepEqual(findRegistration(entries, 'ubuntu-24.04', ubuntu.id), ubuntu);
    assert.deepEqual(findRegistration(entries, legacy.name), legacy);
    assert.deepEqual(findRegistration(entries, unknown.name), unknown);
    assert.equal(findRegistration(entries, 'Unregistered', '44444444-aaaa-4444-8888-444444444444'), null);
    assert.equal(findRegistration(parseRegistrations(encode([]), sid), ubuntu.name, ubuntu.id), null);
});

test('refuses incomplete, contradictory or differently owned snapshots', () => {
    for (const output of [
        '',
        encode([ubuntu], 'S-1-5-21-11-22-33-1002'),
        encode([ubuntu, { ...legacy, name: ubuntu.name.toLowerCase() }]),
        encode([ubuntu, { ...legacy, id: ubuntu.id }]),
        encode([ubuntu, { ...legacy, name: 'Imported\nWSL' }]),
        encode([ubuntu, { ...legacy, version: undefined }]),
    ]) {
        assert.throws(() => parseRegistrations(output, sid));
    }
    const entries = parseRegistrations(encode([ubuntu]), sid);
    assert.throws(() => findRegistration(entries, ubuntu.name, legacy.id));
    assert.throws(() => findRegistration(entries, 'Renamed Ubuntu', ubuntu.id));
});

test('installer skips only proven absence and requires an explicit replacement', () => {
    const saved = [{...ubuntu, sid}];
    const complete = parseRegistrations(encode([ubuntu, legacy]), sid);
    assert.deepEqual(installationTargets(complete, sid, saved, 'remove'), {present: [ubuntu], absent: []});
    const removed = parseRegistrations(encode([legacy]), sid);
    assert.deepEqual(installationTargets(removed, sid, saved, 'remove'), {present: [], absent: saved});
    const replacement = {...ubuntu, id: '44444444-aaaa-4444-8888-444444444444', name: 'Replacement'};
    const withReplacement = parseRegistrations(encode([legacy, replacement]), sid);
    for (const operation of ['install', 'repair']) {
        assert.throws(() => installationTargets(removed, sid, saved, operation), /explicit|validated replacement/);
        assert.deepEqual(installationTargets(withReplacement, sid, saved, operation, replacement),
            {present: [replacement], absent: saved});
    }
});

test('installer retains stopped or ineligible registrations for the preflight and refuses uncertain ownership', async () => {
    const complete = parseRegistrations(encode([ubuntu, legacy, unknown]), sid);
    const expected = [ubuntu, legacy].map(row => ({...row, sid}));
    const targets = installationTargets(complete, sid, expected, 'remove');
    const observed = [];
    await assert.rejects(guardInstallTargets(targets, async registration => {
        observed.push(registration.name);
        if (registration.id === legacy.id) throw Error('unreachable');
        return {close: async () => observed.push('released')};
    }), /unreachable/);
    assert.deepEqual(observed, [ubuntu.name, legacy.name, 'released']);
    assert.throws(() => installationTargets(complete, sid, [{...ubuntu, sid: sid + '-1'}], 'remove'));
    assert.throws(() => installationTargets(complete, sid, [{...ubuntu, name: 'Renamed'}], 'remove'));
    assert.throws(() => installationTargets(undefined, sid, expected, 'remove'));
});

test('reads the current Windows user registration store', { skip: process.platform !== 'win32' }, async () => {
    const whoami = path.join(process.env.SystemRoot, 'System32', 'whoami.exe');
    const owner = execFileSync(whoami, ['/user', '/fo', 'csv', '/nh'], { encoding: 'utf8', timeout: 5000 })
        .match(/"([Ss]-[0-9]+(?:-[0-9]+)+)"/);
    assert.ok(owner, 'Windows did not report the expected account identity');
    const entries = await discoverRegistrations(owner[1].toUpperCase());
    assert.ok(Array.isArray(entries));
});
