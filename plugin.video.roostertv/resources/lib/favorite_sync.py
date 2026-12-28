# -*- coding: utf-8 -*-
"""Profile-owned Live TV favorites shared with RoosterTV's other clients.

Only account playlist IDs and digests leave Kodi. Provider URLs and credentials
never enter this queue or the favorite operation requests.
"""

import base64
import hashlib
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
import uuid

from resources.lib import nuvio

_UUID = re.compile(r'^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$')
_QUEUE_LIMIT = 5000
_BASE = '/functions/v1/livetv-cloud/v1'


def _owner(backend):
    """A JWT subject scopes local edits; the server verifies the token itself."""
    token = (backend._read_session() or {}).get('access_token') or ''
    try:
        raw = token.split('.')[1]
        raw += '=' * (-len(raw) % 4)
        value = json.loads(base64.urlsafe_b64decode(raw.encode('ascii')).decode('utf-8'))
        return value.get('sub') or ''
    except (IndexError, ValueError, TypeError, KeyError):
        return ''


def _path():
    return nuvio.profile_path('profile_favorite_queue.json')


def _binding_path():
    return nuvio.profile_path('profile_favorite_bindings.json')


def _cached_profile_uuid(owner, index):
    try:
        with open(_binding_path(), 'r', encoding='utf-8') as handle:
            bindings = json.load(handle)
        value = bindings.get(owner, {}).get(str(index), '')
        return value if isinstance(value, str) and _UUID.fullmatch(value) else ''
    except (OSError, ValueError, TypeError, AttributeError):
        return ''


def _save_profile_uuid(owner, index, profile_uuid):
    if not _UUID.fullmatch(profile_uuid or ''):
        return False
    path = _binding_path()
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            bindings = json.load(handle)
        if not isinstance(bindings, dict):
            return False
    except FileNotFoundError:
        bindings = {}
    except (OSError, ValueError, TypeError):
        return False
    scope = bindings.get(owner, {})
    if not isinstance(scope, dict):
        return False
    scope[str(index)] = profile_uuid
    bindings[owner] = scope
    temporary = path + '.tmp'
    try:
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(bindings, handle, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        return True
    except OSError:
        return False


def _read_queue():
    path = _path()
    if not os.path.exists(path):
        return []
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            rows = json.load(handle)
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            return None
        required = ('owner', 'profile_index', 'operation_id', 'source_id',
                    'channel_digest', 'content_id', 'favorite')
        if any(any(key not in row for key in required) for row in rows):
            return None
        return rows
    except (OSError, ValueError, TypeError):
        return None


def _write_queue(rows):
    path = _path()
    temporary = path + '.tmp'
    try:
        with open(temporary, 'w', encoding='utf-8') as handle:
            json.dump(rows, handle, separators=(',', ':'))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        return True
    except OSError:
        return False


def _normalized(value):
    return ' '.join((value or '').strip().lower().split())


def identities(channels):
    """Return unique content ID -> (local source ID, channel digest)."""
    candidates = []
    counts = {}
    for channel in channels:
        source = str(channel.get('source_id') or '')
        content = channel.get('content_id') or ''
        guide = _normalized(channel.get('tvg_id'))
        name = _normalized(channel.get('name'))
        identity = 'guide:' + guide if guide else 'name:' + name if name else ''
        if not source or not content or not identity:
            continue
        pair = (source, identity)
        counts[pair] = counts.get(pair, 0) + 1
        candidates.append((content, pair))
    result = {}
    for content, pair in candidates:
        if counts[pair] == 1:
            digest = hashlib.sha256(('roostertv-channel-v1\n' + pair[1]).encode('utf-8')).hexdigest()
            result[content] = (pair[0], digest)
    return result


def source_id(owner, local_id):
    raw = hashlib.sha256(('roostertv-source-v1\n%s\n%s' % (owner, local_id)).encode('utf-8')).hexdigest()
    return '%s-%s-5%s-8%s-%s' % (raw[:8], raw[8:12], raw[13:16], raw[17:20], raw[20:32])


def enqueue(channels, channel, favorite):
    backend = nuvio.Backend()
    owner = _owner(backend)
    identity = identities(channels).get(channel.get('content_id') or '')
    if not owner or identity is None:
        return False
    rows = _read_queue()
    if rows is None:
        return False
    local_source, digest = identity
    explicit = channel.get('favorite_source_id') or ''
    chosen = explicit if _UUID.match(explicit) else source_id(owner, local_source)
    profile = backend.profile_id()
    profile_uuid = _cached_profile_uuid(owner, profile)
    if not profile_uuid:
        try:
            profile_uuid = _profile_uuid(backend)
        except (OSError, ValueError, TypeError, nuvio.NuvioError):
            return False
        if not _save_profile_uuid(owner, profile, profile_uuid):
            return False
    rows = [row for row in rows if not (row['owner'] == owner and row['profile_index'] == profile
            and row.get('profile_uuid') == profile_uuid and row['source_id'] == chosen
            and row['channel_digest'] == digest)]
    if len(rows) >= _QUEUE_LIMIT:
        return False
    rows.append({'owner': owner, 'profile_index': profile, 'profile_uuid': profile_uuid,
                 'operation_id': str(uuid.uuid4()),
                 'source_id': chosen, 'channel_digest': digest,
                 'content_id': channel['content_id'], 'favorite': bool(favorite)})
    return _write_queue(rows)


def _request(backend, method, path, body=None):
    token = backend.token()
    url = backend.url + _BASE + path
    headers = {'Authorization': 'Bearer ' + token, 'apikey': backend.key,
               'Accept': 'application/json', 'User-Agent': nuvio.user_agent()}
    payload = None if body is None else json.dumps(body).encode('utf-8')
    if payload is not None:
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(url, data=payload, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            return response.status, json.loads(response.read().decode('utf-8'))
    except urllib.error.HTTPError as error:
        try:
            data = json.loads(error.read().decode('utf-8'))
        except (ValueError, UnicodeError):
            data = {}
        return error.code, data


def _profile_uuid(backend):
    code, body = _request(backend, 'GET', '/favorite-profile?index=%d' % backend.profile_id())
    return body.get('profileId') if code == 200 and isinstance(body, dict) else ''


def _source_bindings(backend, channels, owner):
    from resources.lib import account
    sources = {row.get('id'): row for row in account.Account().sources() if isinstance(row, dict)}
    bindings = {}
    for local_id in set(ch.get('source_id') for ch in channels if ch.get('source_id')):
        record = sources.get(local_id)
        if not record:
            continue
        fallback = source_id(owner, local_id)
        explicit = record.get('favoriteSourceId') or ''
        preferred = explicit if _UUID.match(explicit) else fallback
        for candidate in (preferred, fallback) if preferred != fallback else (preferred,):
            code, _ = _request(backend, 'POST', '/favorite-sources',
                               {'sourceId': candidate, 'displayName': (record.get('name') or '')[:120]})
            if code == 200:
                bindings[local_id] = candidate
                break
    return bindings


def reconcile(channels, legacy_rows=None):
    """Replay this account/profile's edits and return matching content IDs with values.

    A failed request leaves the durable queue intact. A server false tombstone
    suppresses stale legacy favorites after a later removal.
    """
    backend = nuvio.Backend()
    owner = _owner(backend)
    if not owner or not channels:
        return {}
    rows = _read_queue()
    if rows is None:
        return {}
    profile = backend.profile_id()
    cached_uuid = _cached_profile_uuid(owner, profile)
    pending_values = {row['content_id']: row['favorite'] for row in rows
                      if row['owner'] == owner and row['profile_index'] == profile
                      and row.get('profile_uuid') == cached_uuid and cached_uuid}
    try:
        profile_uuid = _profile_uuid(backend)
        if not profile_uuid:
            return pending_values
        if not _save_profile_uuid(owner, profile, profile_uuid):
            return pending_values
        scoped = [row for row in rows if row['owner'] == owner and row['profile_index'] == profile]
        if any(row.get('profile_uuid') != profile_uuid for row in scoped):
            rows = [row for row in rows if row not in scoped or row.get('profile_uuid') == profile_uuid]
            if not _write_queue(rows):
                return {}
        pending_values = {row['content_id']: row['favorite'] for row in rows
                          if row['owner'] == owner and row['profile_index'] == profile
                          and row.get('profile_uuid') == profile_uuid}
        bindings = _source_bindings(backend, channels, owner)
        matched = identities(channels)
        by_wire = {(bindings[source], digest): content for content, (source, digest) in matched.items()
                   if source in bindings}
        for row in list(rows):
            if row['owner'] != owner or row['profile_index'] != profile or row.get('profile_uuid') != profile_uuid:
                continue
            wire = (row['source_id'], row['channel_digest'])
            if wire not in by_wire:
                continue
            query = urllib.parse.urlencode({'profileId': profile_uuid, 'sourceId': wire[0],
                                            'channelDigest': wire[1]})
            code, current = _request(backend, 'GET', '/favorite-state/item?' + query)
            if code != 200:
                continue
            desired = row['favorite']
            if current.get('favorite') != desired:
                result, _ = _request(backend, 'POST', '/favorite-operations', {
                    'profileId': profile_uuid, 'operationId': row['operation_id'],
                    'sourceId': wire[0], 'channelDigest': wire[1], 'favorite': desired,
                    'expectedRevision': current.get('revision') or 0,
                })
                if result == 409:
                    row['operation_id'] = str(uuid.uuid4())
                    if not _write_queue(rows):
                        return pending_values
                    continue
                if result != 200:
                    continue
            rows.remove(row)
            if not _write_queue(rows):
                return pending_values
        pending_values = {row['content_id']: row['favorite'] for row in rows
                          if row['owner'] == owner and row['profile_index'] == profile
                          and row.get('profile_uuid') == profile_uuid}
        result = {}
        cursor = 0
        while True:
            query = urllib.parse.urlencode({'profileId': profile_uuid, 'since': cursor})
            code, page = _request(backend, 'GET', '/favorite-state?' + query)
            if code != 200 or not isinstance(page, dict):
                result.update(pending_values)
                return result
            for item in page.get('items') or []:
                wire = (item.get('source_id'), item.get('channel_digest'))
                content = by_wire.get(wire)
                if content:
                    result[content] = bool(item.get('favorite'))
            next_cursor = page.get('nextCursor') or cursor
            if not page.get('hasMore'):
                break
            if next_cursor <= cursor:
                result.update(pending_values)
                return result
            cursor = next_cursor
        for row in rows:
            if row['owner'] == owner and row['profile_index'] == profile and row.get('profile_uuid') == profile_uuid:
                content = by_wire.get((row['source_id'], row['channel_digest']))
                if content:
                    result[content] = row['favorite']
        # Existing Kodi library stars are imported only where the operation store has
        # no value. A server false tombstone always wins over an old library row.
        for legacy in legacy_rows or []:
            content = legacy.get('content_id') or ''
            if not content or content in result or len(rows) >= _QUEUE_LIMIT:
                continue
            wire = next((key for key, value in by_wire.items() if value == content), None)
            if wire is None:
                continue
            row = {'owner': owner, 'profile_index': profile, 'profile_uuid': profile_uuid,
                   'operation_id': str(uuid.uuid4()),
                   'source_id': wire[0], 'channel_digest': wire[1],
                   'content_id': content, 'favorite': True}
            rows.append(row)
            if not _write_queue(rows):
                rows.pop()
                break
            result[content] = True
        return result
    except (OSError, ValueError, TypeError, nuvio.NuvioError):
        return pending_values
