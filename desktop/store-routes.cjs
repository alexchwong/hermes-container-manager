'use strict';

const STORES = new Set(['imports', 'library', 'safe']);
const READS = new Set(['list', 'preview']);
const CHANGES = new Set(['move', 'delete', 'folder']);
const FOLDER_ARCHIVE = /^folder-[a-z][a-z0-9-]{0,63}-[0-9]{10}-([a-f0-9]{64})\.zip$/;

function storeRoute(action, store, relative, change = false) {
    if (!(change ? CHANGES : READS).has(action)) return null;
    if ((action === 'move' || action === 'delete') && store === 'library') return null;
    if (action === 'folder' && store === 'imports') return null;
    if (action === 'delete' && relative) return null;
    return pathFor(action, store, relative);
}

function downloadRoute(store, relative) {
    return pathFor('download', store, relative);
}

function uploadRoute(action, store, relative) {
    if (!['review', 'upload'].includes(action) || !['imports', 'safe'].includes(store) || !relative) return null;
    return pathFor(action, store, relative);
}

function archiveRoute(store, archive) {
    if (archive === undefined) return pathFor('archive', store, '');
    if (typeof archive !== 'string' || !FOLDER_ARCHIVE.test(archive) || store === 'imports') return null;
    return pathFor('folder-zip', store, archive);
}

function archiveDigest(archive) {
    return typeof archive === 'string' ? FOLDER_ARCHIVE.exec(archive)?.[1] : undefined;
}

function pathFor(action, store, relative) {
    if (!STORES.has(store) || typeof relative !== 'string' || relative.length > 4096) return null;
    const parts = relative ? relative.split('/') : [];
    if ((!relative && ['download', 'preview'].includes(action)) || parts.length > 32 || parts.some((part) =>
        !part || part === '.' || part === '..' || Buffer.byteLength(part, 'utf8') > 255 ||
        part !== part.normalize('NFC') || /[\\:\p{C}]/u.test(part))) return null;
    const query = new URLSearchParams({ store, path: relative });
    return '/api/files/' + action + '?' + query;
}

function isStoreRoute(route, change = false) {
    const match = /^\/api\/files\/([a-z]+)\?store=(imports|library|safe)&path=([^\r\n]*)$/.exec(route);
    if (!match) return false;
    try {
        const relative = decodeURIComponent(match[3].replaceAll('+', ' '));
        return storeRoute(match[1], match[2], relative, change) === route;
    } catch {
        return false;
    }
}

module.exports = { archiveDigest, archiveRoute, downloadRoute, isStoreRoute, storeRoute, uploadRoute };
