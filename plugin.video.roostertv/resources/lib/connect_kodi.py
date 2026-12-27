"""Kodi controls and local-only consent for Rooster TV Connect."""
import json
import base64
import datetime
import os
import secrets
import threading
import time
import urllib.parse
import uuid

import xbmc
import xbmcgui

from resources.lib import nuvio, profiles, account
from resources.lib.connect import Api, ConnectError, Receiver, now_ms, request_id, validate_descriptor

WINDOW = 'RoosterTV.Connect.'


def account_context():
    # This unverified subject is only a local invalidation signal, never authentication.
    session = nuvio.Backend()._read_session() or {}
    token = session.get('access_token') or ''
    try:
        raw = token.split('.')[1]
        return json.loads(base64.urlsafe_b64decode(raw + '=' * (-len(raw) % 4))).get('sub')
    except (ValueError, IndexError, TypeError, AttributeError):
        return None


def identity():
    path = nuvio.profile_path('connect-installation.json')
    value = nuvio._read_json(path)
    if not isinstance(value, dict) or not value.get('installationSecret'):
        value = {'installationId': 'install-' + uuid.uuid4().hex, 'installationSecret': secrets.token_hex(32)}
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(value, handle)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return value


def content_from_playback(saved):
    if saved.get('live') and saved.get('station_id'):
        return {'kind': 'live', 'stationId': saved['station_id']}
    ident = saved.get('content_id')
    if not ident:
        raise ConnectError('NO_EXACT_MATCH', 'Open an item in RoosterTV first')
    if saved.get('season') is not None and saved.get('episode') is not None:
        return {'kind': 'episode', 'catalogId': ident, 'videoId': '%s:%s:%s' % (ident, saved['season'], saved['episode']),
                'season': int(saved['season']), 'episode': int(saved['episode'])}
    return {'kind': 'movie', 'catalogId': ident, 'videoId': ident}


def descriptor_from_url(url):
    base, _, suffix = url.partition('|')
    headers = dict(urllib.parse.parse_qsl(suffix))
    value = {'kind': 'hls' if '.m3u8' in urllib.parse.urlsplit(base).path.lower() else 'file',
             'url': base, 'headers': headers, 'expiresAtMs': now_ms() + 8 * 60 * 60 * 1000}
    return validate_descriptor(value)


def remember_source(saved):
    """Keep a bounded exact index from already opened household items."""
    try:
        nuvio._write_json(nuvio.profile_path('connect-current.json'), saved)
        descriptor = descriptor_from_url(saved['url'])
        content = content_from_playback(saved)
        path = nuvio.profile_path('connect-exact.json')
        entries = nuvio._read_json(path) or []
        profile = nuvio.Backend().profile_id()
        entries = [entry for entry in entries if entry.get('expires', 0) > now_ms()
                   and not (entry.get('profile') == profile and entry.get('content') == content)]
        entries.append({'profile': profile, 'content': content, 'descriptor': descriptor, 'expires': now_ms() + 600000})
        nuvio._write_json(path, entries[-24:])
    except (ConnectError, ValueError, KeyError, TypeError):
        pass


class KodiAdapter:
    def __init__(self, player):
        self.player = player
        self.window = xbmcgui.Window(10000)
        self.last_sample = {'positionMs': 0, 'durationMs': None}
        self.owned = False
        self.gate = bool((nuvio._read_json(nuvio.profile_path('connect-gate.json')) or {}).get('guest'))

    def account_token(self):
        backend = nuvio.Backend()
        return backend.token() if backend.ready() else None

    def profile_id(self):
        return nuvio.Backend().profile_id()

    def version(self):
        return nuvio.ADDON.getAddonInfo('version')

    def name(self):
        return (nuvio.ADDON.getSetting('connect_name') or 'RoosterTV Kodi')[:64]

    def guest_gate(self, value):
        if value != self.gate:
            self.gate = value
            nuvio._write_json(nuvio.profile_path('connect-gate.json'), {'guest': value})
        self.window.setProperty(WINDOW + 'Guest', 'true' if value else 'false')

    def is_guest_gate(self):
        return self.gate

    def verify_profile(self, profile_id):
        rows = profiles.Profile(nuvio.Backend()).request('/profiles')['profiles']
        if not any(row.get('profileIndex') == profile_id for row in rows):
            raise ConnectError('NOT_ALLOWED')

    def activate_profile(self, profile_id):
        if profile_id:
            nuvio.ADDON.setSetting('profile_id', str(profile_id))

    def exact_source(self, content):
        entries = nuvio._read_json(nuvio.profile_path('connect-exact.json')) or []
        for entry in entries[-24:]:
            if entry.get('profile') == self.profile_id() and entry.get('content') == content and entry.get('expires', 0) > now_ms():
                return entry['descriptor']
        raise ConnectError('NO_EXACT_MATCH', 'This exact item is not ready on Kodi. Send the stream instead.')

    def play(self, descriptor, args):
        url = descriptor['url']
        if descriptor.get('headers'):
            url += '|' + urllib.parse.urlencode(descriptor['headers'])
        title = (args.get('preview') or {}).get('title') or 'Rooster TV Connect'
        item = xbmcgui.ListItem(label=title, path=url)
        item.setContentLookup(False)
        item.setProperty('RoosterTV.Connect', 'true')
        item.setInfo('video', {'title': title})
        if args.get('positionMs', 0):
            item.setProperty('StartOffset', str(args['positionMs'] / 1000.0))
        self.player.connect_end_reason = None
        self.owned = True
        self.current_title = title
        self.last_sample = {'positionMs': int(args.get('positionMs', 0)), 'durationMs': None}
        self.player.play(url, item)

    def release_owned(self):
        self.owned = False

    def is_ordinary_playing(self):
        return self.player.isPlayingVideo() and not self.owned

    def stop_owned(self):
        if self.owned:
            self.player.stop()
            self.owned = False

    def sample(self):
        result = dict(self.last_sample)
        result['playing'] = self.player.isPlayingVideo()
        result['paused'] = xbmc.getCondVisibility('Player.Paused')
        if result['playing']:
            try:
                if self.player.getPlayingItem().getProperty('RoosterTV.Connect') != 'true':
                    result.update(playing=False, stopped=True)
                    return result
                result['positionMs'] = max(0, int(self.player.getTime() * 1000))
                duration = self.player.getTotalTime()
                result['durationMs'] = max(0, int(duration * 1000)) if duration > 0 else None
                self.last_sample = dict(result)
            except RuntimeError:
                pass
        result['naturalEnded'] = getattr(self.player, 'connect_end_reason', None) == 'ended'
        result['stopped'] = getattr(self.player, 'connect_end_reason', None) in ('stopped', 'error')
        return result

    def command(self, action, args):
        if action == 'setPlaying':
            if bool(args['playing']) == xbmc.getCondVisibility('Player.Paused'):
                self.player.pause()
        elif action == 'seekTo':
            self.player.seekTime(args['positionMs'] / 1000.0)
        elif action == 'stop':
            self.player.stop()
        elif action == 'showInfo':
            sample = self.sample()
            lines = []
            if nuvio.ADDON.getSetting('connect_info_title') != 'false':
                lines.append(getattr(self, 'current_title', 'Rooster TV Connect'))
            if nuvio.ADDON.getSetting('connect_info_time') != 'false':
                lines.append('Position: %s seconds' % (sample.get('positionMs', 0) // 1000))
                if sample.get('durationMs'):
                    lines.append('Duration: %s seconds' % (sample['durationMs'] // 1000))
            xbmcgui.Dialog().notification('Stream information', ' | '.join(lines) or 'Direct stream', time=7000)
        elif action == 'dismissInfo':
            xbmc.executebuiltin('Dialog.Close(playerprocessinfo)')

    def approve(self, prompt):
        if prompt.get('purpose') == 'profileUnlock':
            profile = prompt.get('profileId')
            if not profile:
                return False
            pin = xbmcgui.Dialog().input('Unlock requested profile', option=xbmcgui.ALPHANUM_HIDE_INPUT)
            result = nuvio.Backend().rpc('verify_profile_pin', {'p_profile_id': profile, 'p_pin': pin})
            result = result[0] if isinstance(result, list) and result else result
            return isinstance(result, dict) and result.get('unlocked') is True
        labels = {'hostSource': 'Allow this guest to use one item from your sources?',
                  'replacePlayback': 'Allow the requested item to replace current playback?',
                  'transferControl': 'Allow this device to control current playback?'}
        return prompt.get('purpose') in labels and xbmcgui.Dialog().yesno('Rooster TV Connect', labels[prompt['purpose']])


class KodiService:
    def __init__(self, player):
        self.adapter = KodiAdapter(player)
        self.receiver = Receiver(Api(), self.adapter, identity())
        self.retry_at = 0
        self.account_context = account_context()

    def tick(self):
        if now_ms() < self.retry_at:
            return
        current_account = account_context()
        if current_account != self.account_context:
            self.close()
            self.adapter.stop_owned()
            self.receiver = Receiver(Api(), self.adapter, identity())
            self.account_context = current_account
        enabled = nuvio.ADDON.getSetting('connect_enabled') != 'false'
        if not enabled:
            if self.receiver.credentials:
                self.close()
                self.adapter.stop_owned()
                self.receiver.credentials = self.receiver.active = None
            return
        try:
            self.receiver.tick()
            action = self.adapter.window.getProperty(WINDOW + 'Action')
            if action:
                self.adapter.window.clearProperty(WINDOW + 'Action')
                if action == 'pair':
                    result = self.receiver.call('challenges')
                    self.adapter.window.setProperty(WINDOW + 'PairCode', str(result.get('code', '')))
                elif action == 'clearGuest':
                    self.receiver.call('sessions/end', reason='profileSelected')
                    self.adapter.guest_gate(False)
            self.adapter.window.setProperty(WINDOW + 'Status', 'Ready')
        except (ConnectError, nuvio.NuvioError, ValueError, KeyError, TypeError, RuntimeError) as error:
            if not isinstance(error, ConnectError):
                error = ConnectError('UNAVAILABLE')
            self.receiver.disconnect()
            self.retry_at = now_ms() + 5000
            self.adapter.window.setProperty(WINDOW + 'Status', error.code)
            if error.code in ('AUTH_REQUIRED', 'NOT_ALLOWED', 'EXPIRED'):
                self.adapter.stop_owned()
                self.receiver.active = None
                self.receiver.credentials = None

    def close(self):
        if self.receiver.credentials:
            try:
                self.receiver.call('receivers/close')
            except ConnectError:
                pass


class Remote:
    def __init__(self):
        self.api = Api()
        self.install = identity()
        self.controller = self.install['installationId']
        backend = nuvio.Backend()
        self.token = backend.token() if backend.ready() else None
        self.signed_in = bool(self.token)
        self.guest = False
        self.receiver = self.snapshot = self.lease = None
        self.origin = None
        self.next_attempts = {}
        self.source_id = None
        self.origin_account = account_context()
        self.closed = threading.Event()
        self.lock = threading.RLock()

    def base(self, **values):
        return dict(receiverId=self.receiver['receiverId'], generation=self.snapshot['generation'],
                    controllerId=self.controller, **values)

    def request(self, route, **values):
        return self.api.request(route, self.token, self.base(**values))

    def refresh(self):
        query = '?controllerId=' + urllib.parse.quote(self.controller) if not self.guest else ''
        result = self.api.request('state/' + self.receiver['receiverId'] + query, self.token)
        self.snapshot = result.get('snapshot', result)

    def choose(self):
        labels, receivers = ['Pair with a TV code'], []
        if self.token:
            receivers = self.api.request('receivers?controllerId=' + self.controller, self.token).get('receivers', [])
            labels += [r.get('name', 'TV') for r in receivers]
        choice = xbmcgui.Dialog().select('Play on TV', labels)
        if choice < 0:
            return False
        if choice == 0:
            code = xbmcgui.Dialog().input('TV pairing code')
            if not code:
                return False
            grant = self.api.request('challenges/claim', self.token, dict(controllerId=self.controller,
                                    installationSecret=self.install['installationSecret'], code=code))
            self.token, self.guest = grant['grantToken'], True
            self.receiver = {'receiverId': grant['receiverId']}
        else:
            self.receiver = receivers[choice - 1]
        self.refresh()
        result = self.request('control/acquire', purpose='request')
        self.lease = result.get('lease')
        if not self.lease:
            raise ConnectError('LOCAL_DECISION_REQUIRED', 'Approve control on the TV and try again')
        threading.Thread(target=self.observe, daemon=True).start()
        return True

    def observe(self):
        while not self.closed.wait(2):
            try:
                with self.lock:
                    if account_context() != self.origin_account:
                        self.origin = None
                        return
                    self.refresh()
                    if self.lease.get('expiresAtMs', 0) - now_ms() < 25000:
                        result = self.request('control/renew', leaseId=self.lease['leaseId'])
                        self.lease = result.get('lease', self.lease)
                    current = self.snapshot.get('current') or {}
                    self.prepare_next(current)
                    intent = current.get('advanceIntent') or {}
                    if (self.origin == (current.get('sessionId'), nuvio.Backend().profile_id())
                            and current.get('naturalEnded') is True and not current.get('autoplaySuspended')
                            and nuvio.ADDON.getSetting('connect_autoplay') == 'true'
                            and intent.get('itemId') == current.get('itemId')
                            and intent.get('leaseId') == self.lease['leaseId']
                            and intent.get('expiresAtMs', 0) > now_ms() and not intent.get('confirmed')):
                        self.request('sessions/advance-confirm', leaseId=self.lease['leaseId'],
                                     sessionId=current['sessionId'], itemId=current['itemId'], intentId=intent['intentId'])
            except (ConnectError, nuvio.NuvioError, ValueError, KeyError, TypeError):
                self.origin = None

    def prepare_next(self, current):
        # Resolve only the authoritative successor; never increment episode numbers.
        content = current.get('content') or {}
        duration, position = current.get('durationMs') or 0, current.get('positionMs') or 0
        if (self.origin != (current.get('sessionId'), nuvio.Backend().profile_id())
                or current.get('autoplaySuspended') or self.closed.is_set()
                or nuvio.ADDON.getSetting('connect_autoplay') != 'true'
                or content.get('kind') != 'episode' or duration <= 0
                or position < duration // 2 or duration - position > 120000
                or (current.get('mode') == 'local' and self.guest)):
            return
        key = current['itemId']
        attempts, retry = self.next_attempts.get(key, (0, 0))
        if attempts >= 2 or now_ms() < retry or self.source_id is None:
            return
        self.next_attempts[key] = (attempts + 1, now_ms() + 20000)
        if len(self.next_attempts) > 8:
            self.next_attempts = {key: self.next_attempts[key]}
        source = account.vod_source(self.source_id) if self.source_id else None
        if self.source_id and not source:
            return
        vod = nuvio.Vod(source.get('url') if source else None)
        rows = vod.meta('series', content['catalogId']).get('videos') or []
        ordered = sorted((row for row in rows if isinstance(row.get('season'), int)
                          and isinstance(row.get('episode'), int)),
                         key=lambda row: (row['season'], row['episode']))
        index = next((i for i, row in enumerate(ordered)
                      if (row['season'], row['episode']) == (content['season'], content['episode'])), None)
        if index is None or index + 1 >= len(ordered):
            return
        row = ordered[index + 1]
        released = row.get('released') or row.get('firstAired')
        if released:
            try:
                date = datetime.datetime.fromisoformat(released.replace('Z', '+00:00'))
                if date.replace(tzinfo=date.tzinfo or datetime.timezone.utc).timestamp() * 1000 > now_ms():
                    return
            except (ValueError, TypeError):
                return
        if not row.get('id'):
            return
        successor = {'kind': 'episode', 'catalogId': content['catalogId'], 'videoId': row['id'],
                     'season': row['season'], 'episode': row['episode']}
        candidate = {'ref': request_id(), 'content': successor}
        if row.get('title'):
            candidate['preview'] = {'title': str(row['title'])[:160]}
        descriptor = None
        if current.get('mode') == 'handoff':
            url = vod.stream('series', row['id'])
            if not url:
                return
            descriptor = descriptor_from_url(url)
            validate_descriptor(descriptor, self.guest)
        self.refresh()
        latest = self.snapshot.get('current') or {}
        if (self.closed.is_set() or self.origin != (latest.get('sessionId'), nuvio.Backend().profile_id())
                or latest.get('itemId') != key or latest.get('autoplaySuspended')):
            return
        if descriptor:
            candidate['mediaRef'] = self.request('media/reference', content=successor, descriptor=descriptor)['mediaRef']
        self.request('sessions/next', leaseId=self.lease['leaseId'], sessionId=current['sessionId'],
                     itemId=key, next=candidate)
        self.next_attempts[key] = (2, now_ms())

    def send(self, local=False):
        if account_context() != self.origin_account:
            raise ConnectError('AUTH_REQUIRED', 'Reconnect after switching accounts')
        saved = nuvio._read_json(nuvio.profile_path('connect-current.json')) or nuvio._read_json(nuvio.profile_path('playback.json')) or {}
        content = content_from_playback(saved)
        with self.lock:
            self.refresh()
            origin_profile = nuvio.Backend().profile_id()
            values = dict(leaseId=self.lease['leaseId'], mode='local' if local else 'handoff', content=content,
                          occupancyRevision=self.snapshot.get('occupancyRevision', 0))
            if not local:
                descriptor = descriptor_from_url(saved.get('url', ''))
                validate_descriptor(descriptor, self.guest)
                values['mediaRef'] = self.request('media/reference', content=content, descriptor=descriptor)['mediaRef']
                values['positionMs'] = int(xbmc.Player().getTime() * 1000) if xbmc.Player().isPlayingVideo() else 0
            if self.signed_in and (not local or self.guest):
                values['profileId'] = origin_profile
            prepared = self.request('sessions/prepare', **values)
        deadline = time.monotonic() + 35
        while prepared.get('status') != 'prepared' and time.monotonic() < deadline:
            if xbmc.Monitor().waitForAbort(0.5):
                return
            with self.lock:
                self.refresh()
                pending = self.snapshot.get('pending') or {}
                if pending.get('pendingId') != prepared.get('pendingId'):
                    raise ConnectError('STALE_STATE')
                prepared['status'] = pending.get('status')
        with self.lock:
            if prepared.get('status') != 'prepared' or nuvio.Backend().profile_id() != origin_profile:
                self.request('sessions/cancel', leaseId=self.lease['leaseId'], pendingId=prepared['pendingId'])
                raise ConnectError('LOCAL_DECISION_REQUIRED')
            if not local and xbmc.Player().isPlayingVideo():
                xbmc.Player().stop()
                for _ in range(20):
                    if not xbmc.Player().isPlayingVideo():
                        break
                    xbmc.sleep(100)
                else:
                    raise ConnectError('UNAVAILABLE', 'Local player did not release the stream')
            self.refresh()
            result = self.request('sessions/commit', leaseId=self.lease['leaseId'], pendingId=prepared['pendingId'],
                                  stateRevision=self.snapshot.get('stateRevision', 0))
            self.origin = (result['sessionId'], origin_profile)
            self.source_id = saved.get('connect_source')
            self.next_attempts.clear()

    def command(self, action, args):
        with self.lock:
            self.refresh()
            if self.lease.get('kind') != 'interactive':
                acquired = self.request('control/acquire', purpose='interactive')
                if not acquired.get('lease'):
                    raise ConnectError('LOCAL_DECISION_REQUIRED', 'Approve remote control on the TV, then try again')
                self.lease = acquired['lease']
                self.refresh()
            current = self.snapshot.get('current') or {}
            self.request('commands', leaseId=self.lease['leaseId'], commandId=request_id(), action=action, args=args,
                         expectedSessionId=current.get('sessionId'), expectedItemId=current.get('itemId'))

    def close(self):
        self.closed.set()
        with self.lock:
            if self.receiver and self.lease:
                try:
                    self.request('control/release', leaseId=self.lease['leaseId'])
                except ConnectError:
                    pass
            self.token = None


def show_connect():
    dialog = xbmcgui.Dialog()
    window = xbmcgui.Window(10000)
    choice = dialog.select('Rooster TV Connect', ['Receiver status', 'Show guest pairing code', 'TV remote / Play on TV', 'Choose household profile'])
    if choice == 0:
        dialog.ok('Rooster TV Connect', window.getProperty(WINDOW + 'Status') or 'Receiver starting')
    elif choice == 1:
        window.clearProperty(WINDOW + 'PairCode')
        window.setProperty(WINDOW + 'Action', 'pair')
        for _ in range(50):
            code = window.getProperty(WINDOW + 'PairCode')
            if code:
                dialog.ok('Pair a guest phone', 'TV code: ' + code + '\nThis code expires shortly.')
                window.clearProperty(WINDOW + 'PairCode')
                break
            xbmc.sleep(200)
    elif choice == 3:
        backend = nuvio.Backend()
        rows = profiles.Profile(backend).request('/profiles')['profiles']
        index = dialog.select('Choose profile', [row['name'] for row in rows])
        if index < 0:
            return
        row = rows[index]
        if row.get('pinEnabled'):
            pin = dialog.input('Profile PIN', option=xbmcgui.ALPHANUM_HIDE_INPUT)
            answer = backend.rpc('verify_profile_pin', {'p_profile_id': row['profileIndex'], 'p_pin': pin})
            answer = answer[0] if isinstance(answer, list) and answer else answer
            if not isinstance(answer, dict) or answer.get('unlocked') is not True:
                return
        nuvio.ADDON.setSetting('profile_id', str(row['profileIndex']))
        window.setProperty(WINDOW + 'Action', 'clearGuest')
    elif choice == 2:
        remote = Remote()
        try:
            if not remote.choose():
                return
            while True:
                action = dialog.select('RoosterTV Remote', ['Send current stream', 'Play using TV sources', 'Play', 'Pause', 'Seek', 'Stop', 'Stream information', 'Disconnect'])
                if action in (-1, 7):
                    break
                if action in (0, 1):
                    remote.send(local=action == 1)
                elif action in (2, 3):
                    remote.command('setPlaying', {'playing': action == 2})
                elif action == 4:
                    seconds = dialog.input('Seek to seconds', type=xbmcgui.INPUT_NUMERIC)
                    if seconds.isdigit():
                        remote.command('seekTo', {'positionMs': int(seconds) * 1000})
                elif action == 5:
                    remote.command('stop', {})
                elif action == 6:
                    remote.command('showInfo', {})
        finally:
            remote.close()

