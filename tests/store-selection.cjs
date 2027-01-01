'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const { readSelectedFile, StoreSelections } = require('../desktop/store-selection.cjs');

test('exposes only an opaque choice tied to its exact session, store, destination and review', async (t) => {
    const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'hcm-store-selection-'));
    t.after(() => fs.rm(directory, { recursive: true, force: true }));
    const filename = path.join(directory, 'fixture.txt');
    await fs.writeFile(filename, 'fixture');
    const paths = [await fs.realpath(filename)];
    const scope = { session: {}, store: 'safe', destination: 'selected' };
    const selections = new StoreSelections();
    const [publicChoice] = await selections.select(paths, scope);
    assert.deepEqual(Object.keys(publicChoice).sort(), ['id', 'name']);
    assert.equal(publicChoice.name, 'fixture.txt');
    const target = 'selected/fixture.txt';
    const entry = selections.lookup(publicChoice.id, scope.session, 'safe', target);
    entry.approval = 'fixture-approval';
    await assert.rejects(selections.consume(publicChoice.id, scope.session, 'imports', target, entry.approval), /expired or changed/);
    await assert.rejects(selections.consume(publicChoice.id, scope.session, 'safe', 'other/fixture.txt', entry.approval), /expired or changed/);
    await assert.rejects(selections.consume(publicChoice.id, scope.session, 'safe', target, 'wrong'), /Review the selected file/);
    const selected = await selections.consume(publicChoice.id, scope.session, 'safe', target, entry.approval);
    try {
        const received = [];
        for await (const bytes of readSelectedFile(selected.handle, selected.size)) received.push(bytes);
        assert.equal(Buffer.concat(received).toString(), 'fixture');
    } finally {
        await selected.handle.close();
    }
    await assert.rejects(selections.consume(publicChoice.id, scope.session, 'safe', target, entry.approval), /expired or changed/);
    const [newChoice] = await selections.select(paths, scope);
    selections.lookup(newChoice.id, scope.session, 'safe', target).approval = 'next';
    await fs.writeFile(filename, 'replacement');
    await assert.rejects(selections.consume(newChoice.id, scope.session, 'safe', target, 'next'), /file changed/);
    const [cancelled] = await selections.select(paths, scope);
    selections.discard([cancelled.id]);
    assert.throws(() => selections.lookup(cancelled.id, scope.session, 'safe', target), /expired or changed/);
});
