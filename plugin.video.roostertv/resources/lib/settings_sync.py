"""Profile-scoped Kodi preferences over the existing revisioned setup endpoint."""
import base64
import hashlib
import json
import os
import time
import urllib.error
import urllib.request

from resources.lib import nuvio

DEFAULTS = {'skip_opening': False, 'write_progress': True, 'live_buffer': 0,
            'user_agent': nuvio.DEFAULT_AGENT, 'cache_minutes': 15}
ROUTE = '/functions/v1/livetv-cloud/setup'


def validate(value):
    if not isinstance(value, dict) or set(value) != set(DEFAULTS):
        raise nuvio.NuvioError('Kodi preferences are incomplete. Refresh before syncing.')
    for key in ('skip_opening', 'write_progress'):
        if type(value[key]) is not bool:
            raise nuvio.NuvioError('Kodi preferences contain an invalid toggle.')
    for key, low, high in (('live_buffer', 0, 15), ('cache_minutes', 1, 1440)):
        if type(value[key]) is not int or not low <= value[key] <= high:
            raise nuvio.NuvioError('Kodi preferences contain an invalid number.')
    agent = value['user_agent']
    if not isinstance(agent, str) or not agent.strip() or len(agent) > 300 or any(c in agent for c in ('\r', '\n', '\0')):
        raise nuvio.NuvioError('Choose a valid player user agent.')
    return dict(value)


def local_settings():
    addon = nuvio.ADDON
    result = {}
    for key, default in DEFAULTS.items():
        try:
            if type(default) is bool:
                result[key] = addon.getSettingBool(key)
            elif type(default) is int:
                result[key] = addon.getSettingInt(key)
            else:
                result[key] = addon.getSettingString(key)
        except Exception:
            result[key] = default
    return validate(result)


def apply_settings(values):
    for key, value in validate(values).items():
        if type(value) is bool:
            nuvio.ADDON.setSettingBool(key, value)
        elif type(value) is int:
            nuvio.ADDON.setSettingInt(key, value)
        else:
            nuvio.ADDON.setSettingString(key, value)


def merge_settings(baseline, local, remote):
    if baseline is None:
        return remote if remote is not None else local
    merged = dict(local)
    for key in DEFAULTS:
        local_changed = local[key] != baseline[key]
        if remote is None:
            continue
        remote_changed = remote[key] != baseline[key]
        if local_changed and remote_changed and local[key] != remote[key]:
            raise nuvio.NuvioError('Kodi preferences changed on another device. Your local changes were kept. Review them before syncing again.')
        if remote_changed:
            merged[key] = remote[key]
    return merged


class SettingsSync:
    def __init__(self, backend=None):
        self.backend = backend or nuvio.Backend()

    def request(self, method, payload=None):
        backend = self.backend
        data = None if payload is None else json.dumps(payload).encode('utf8')
        request = urllib.request.Request(backend.url + ROUTE, data=data, method=method, headers={
            'apikey': backend.key, 'Authorization': 'Bearer ' + backend.token(),
            'Content-Type': 'application/json', 'User-Agent': 'RoosterTV-Kodi/1.10.5'})
        try:
            with urllib.request.urlopen(request, timeout=25) as response:
                result = json.load(response)
                if not isinstance(result, dict):
                    raise ValueError('Invalid setup')
                return result
        except urllib.error.HTTPError as error:
            if method == 'GET' and error.code == 404:
                return {'revision': 0, 'data': {}}
            if error.code == 409:
                raise
            raise nuvio.NuvioError('Could not sync Kodi preferences. Check your connection and sign in again.')
        except (OSError, ValueError):
            raise nuvio.NuvioError('Could not sync Kodi preferences. Check your connection and try again.')

    def identity(self):
        backend = self.backend
        token = backend.token()
        try:
            encoded = token.split('.')[1]
            subject = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))['sub']
        except (ValueError, KeyError, IndexError):
            subject = token
        profile = backend.profile_id()
        scope_url = 'https://roostertv-api.nolanslab.cc' if backend.url == 'https://api.roostertv.app' else backend.url
        digest = hashlib.sha256(('%s|%s|%d' % (scope_url, subject, profile)).encode()).hexdigest()
        return digest, profile

    def sync(self):
        if not self.backend.ready():
            return {'guest': True, 'saved': False}
        identity, profile = self.identity()
        path = nuvio.profile_path('kodi_settings_' + identity + '.json')
        lock = path + '.lock'
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            # A process can die mid-request. Recover only its expired lock.
            if time.time() - os.path.getmtime(lock) > 180:
                os.unlink(lock)
            raise nuvio.NuvioError('Kodi preferences are already syncing. Try again shortly.')
        try:
            os.close(fd)
            return self._sync(path, profile, identity)
        finally:
            os.unlink(lock)

    def _sync(self, path, profile, identity):
        state = nuvio._read_json(path) or {}
        baseline = state.get('settings')
        if baseline is not None:
            baseline = validate(baseline)
        local = local_settings()
        slot = 'kodi_settings' + ('_' + str(profile) if profile != 1 else '')
        for attempt in range(3):
            setup = self.request('GET')
            data = setup.get('data') or {}
            if not isinstance(data, dict) or type(setup.get('revision')) is not int:
                raise nuvio.NuvioError('The account setup could not load. Your preferences were kept.')
            raw = data.get(slot)
            remote = None
            if raw is not None:
                try:
                    parsed = json.loads(raw['v']) if raw['t'] == 'str' else {}
                    if parsed.get('schemaVersion') != 1:
                        raise ValueError('Unsupported preferences')
                    remote = validate(parsed['settings'])
                except (ValueError, KeyError, TypeError):
                    raise nuvio.NuvioError('The saved Kodi preferences cannot be read. Your preferences were kept.')
            merged = merge_settings(baseline, local, remote)
            if local_settings() != local:
                raise nuvio.NuvioError('Kodi preferences changed during sync. Your edits were kept. Try again.')
            if merged != remote:
                updated = dict(data)
                updated[slot] = {'t': 'str', 'v': json.dumps({'schemaVersion': 1, 'settings': merged})}
                try:
                    self.request('PUT', {'data': updated, 'baseRevision': setup['revision'],
                                         'device': 'kodi', 'deviceId': identity})
                except urllib.error.HTTPError as error:
                    if error.code == 409:
                        continue
                    raise
            if local_settings() != local:
                raise nuvio.NuvioError('Kodi preferences changed during sync. Your edits were kept. Try again.')
            apply_settings(merged)
            nuvio._write_json(path, {'settings': merged})
            return {'guest': False, 'saved': merged != remote, 'settings': merged}
        raise nuvio.NuvioError('The account changed while syncing. Your local preferences were kept. Try again.')
