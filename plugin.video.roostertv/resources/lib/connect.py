"""Bounded Connect protocol client. Media never passes through this service."""
import ipaddress
import json
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from collections import deque


def now_ms():
    return int(time.time() * 1000)


def request_id():
    return 'kodi-' + uuid.uuid4().hex


class ConnectError(Exception):
    def __init__(self, code, message='Connect request failed'):
        super().__init__(message)
        self.code = code


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ConnectError('NOT_ALLOWED', 'Unexpected service redirect')


class Api:
    def __init__(self, origin='https://api.roostertv.app'):
        self.base = origin.rstrip('/') + '/api/connect/v1/'

    def request(self, route, token=None, body=None):
        payload = None
        if body is not None:
            body = dict(body, v=1)
            body.setdefault('requestId', request_id())
            payload = json.dumps(body, separators=(',', ':')).encode('utf-8')
            if len(payload) > 32768:
                raise ConnectError('INVALID_REQUEST', 'Request too large')
        headers = {'Content-Type': 'application/json', 'Cache-Control': 'no-store'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        request = urllib.request.Request(self.base + route, payload, headers)
        try:
            with urllib.request.build_opener(NoRedirect()).open(request, timeout=8) as response:
                data = response.read(262145)
        except urllib.error.HTTPError as error:
            data = error.read(32768)
        except ConnectError:
            raise
        except Exception:
            raise ConnectError('UNAVAILABLE', 'Connect service is unavailable')
        try:
            if len(data) > 262144:
                raise ValueError()
            envelope = json.loads(data)
        except (ValueError, TypeError):
            raise ConnectError('UNAVAILABLE', 'Invalid service response')
        if envelope.get('ok') is not True:
            error = envelope.get('error') or {}
            raise ConnectError(error.get('code', 'UNAVAILABLE'), 'Connect could not complete this action')
        return envelope.get('result') or {}


def validate_descriptor(value, guest=False, clock=now_ms):
    if not isinstance(value, dict) or value.get('kind') not in ('hls', 'file'):
        raise ConnectError('UNSUPPORTED_MEDIA')
    url = value.get('url', '')
    if not isinstance(url, str) or len(url) > 2048 or any(ord(c) < 32 for c in url):
        raise ConnectError('UNSUPPORTED_MEDIA')
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        raise ConnectError('UNSUPPORTED_MEDIA')
    host = parts.hostname or ''
    if parts.scheme != 'https' or not host or parts.username or parts.password or '|' in url:
        raise ConnectError('UNSUPPORTED_MEDIA')
    if host.lower() == 'localhost' or host.lower().endswith('.local'):
        raise ConnectError('UNSUPPORTED_MEDIA')
    try:
        if not ipaddress.ip_address(host).is_global:
            raise ConnectError('UNSUPPORTED_MEDIA')
    except ValueError:
        pass
    if not isinstance(value.get('expiresAtMs'), int) or value['expiresAtMs'] <= clock():
        raise ConnectError('EXPIRED')
    headers = value.get('headers') or {}
    if not isinstance(headers, dict) or len(headers) > 8:
        raise ConnectError('UNSUPPORTED_MEDIA')
    for name, entry in headers.items():
        if not isinstance(name, str):
            raise ConnectError('UNSUPPORTED_MEDIA')
        if name not in ('Authorization', 'Referer', 'User-Agent') and not name.startswith('X-'):
            raise ConnectError('UNSUPPORTED_MEDIA')
        if guest and (name in ('Authorization', 'Referer') or name.startswith('X-')):
            raise ConnectError('UNSUPPORTED_MEDIA')
        if not isinstance(entry, str) or len(entry) > 2048 or any(ord(c) < 32 for c in entry):
            raise ConnectError('UNSUPPORTED_MEDIA')
    return dict(value, headers=headers)


def can_advance(current, intent, item_id, clock=now_ms):
    return bool(current and intent and current.get('itemId') == item_id
                and current.get('naturalEnded') is True
                and not current.get('autoplaySuspended')
                and intent.get('confirmed') is True
                and intent.get('itemId') == item_id
                and intent.get('expiresAtMs', 0) > clock())


class Receiver:
    def __init__(self, api, adapter, identity, clock=now_ms):
        self.api, self.adapter, self.identity, self.clock = api, adapter, identity, clock
        self.credentials = None
        self.active = None
        self.cursor = 0
        self.receipts = {}
        self.events = deque()
        self.prompts = set()
        self.heartbeat_at = 0
        self.refresh_at = 0
        self.sample_at = 0
        self.snapshot = {}
        self.next_at = None
        self.advance_intent = None
        self.suspended = False

    def body(self, **values):
        return dict(receiverId=self.credentials['receiverId'],
                    generation=self.credentials['generation'], **values)

    def call(self, route, **values):
        return self.api.request(route, self.credentials['receiverToken'], self.body(**values))

    def register(self):
        self.credentials = self.api.request('receivers/open', self.adapter.account_token(), dict(
            self.identity, buildId='kodi-' + self.adapter.version(), platform='kodi', product='kodi',
            edition='full', name=self.adapter.name(), foreground=True,
            capabilities={'actions': ['setPlaying', 'seekTo', 'stop', 'showInfo', 'dismissInfo', 'cancelNext'],
                          'navigation': [], 'handoffKinds': ['handoff', 'local'],
                          'exactLookupKinds': ['live-channel', 'episode', 'movie'],
                          'streamInfoFields': ['title', 'position', 'duration'], 'engines': ['kodi']}))
        self.cursor = 0
        self.receipts.clear()
        self.adapter.guest_gate(bool(self.credentials.get('guestGate')))

    def event(self, name, state, sample):
        if not self.active:
            return
        self.active['eventSeq'] = self.active.get('eventSeq', 0) + 1
        event = self.body(sessionId=self.active['sessionId'], itemId=self.active['itemId'],
                          eventSeq=self.active['eventSeq'], observedAtMs=self.clock(), event=name,
                          state=state, positionMs=max(0, int(sample.get('positionMs', 0))),
                          durationMs=sample.get('durationMs'), seekable=not self.active.get('live', False))
        if self.active.get('ownerKind') == 'member' and self.active.get('mode') == 'local':
            event['profileId'] = self.adapter.profile_id()
        if len(self.events) >= 128:
            for old in list(self.events):
                if old['event'] in ('playing', 'paused'):
                    self.events.remove(old)
                    break
            else:
                raise ConnectError('UNAVAILABLE', 'History delivery must recover before another item')
        self.events.append(event)

    def flush_events(self):
        while self.events:
            self.api.request('events', self.credentials['receiverToken'], self.events[0])
            self.events.popleft()

    def open_item(self, args):
        if not all(args.get(k) for k in ('sessionId', 'itemId', 'content')):
            raise ConnectError('INVALID_REQUEST')
        guest = args.get('ownerKind') == 'guest'
        if self.adapter.is_guest_gate() and not guest:
            raise ConnectError('LOCAL_DECISION_REQUIRED')
        if args.get('mode') == 'local':
            descriptor = self.adapter.exact_source(args['content'])
            access = None
        else:
            redeemed = self.call('media/redeem', sessionId=args['sessionId'], itemId=args['itemId'],
                                 transferRef=args['transferRef'])
            descriptor, access = redeemed.get('descriptor'), redeemed.get('mediaAccessId')
        descriptor = validate_descriptor(descriptor, guest, self.clock)
        if not guest and args.get('profileId'):
            self.adapter.verify_profile(args['profileId'])
        if self.adapter.is_ordinary_playing() and not self.adapter.approve({'purpose': 'replacePlayback'}):
            raise ConnectError('LOCAL_DECISION_REQUIRED')
        self.adapter.stop_owned()
        self.active = dict(args, mediaAccessId=access, eventSeq=0, confirmed=False,
                           live=args['content'].get('kind') == 'live')
        self.next_at = self.advance_intent = None
        self.suspended = False
        self.refresh_at = self.clock() + 30000
        self.adapter.play(descriptor, args)

    def execute(self, command):
        command_id = command.get('commandId')
        if command_id in self.receipts:
            return self.receipts[command_id]
        receipt = {'commandId': command_id, 'status': 'applied'}
        try:
            if command.get('expiresAtMs', 0) <= self.clock():
                raise ConnectError('EXPIRED')
            action, args = command.get('action'), command.get('args') or {}
            if action == 'openItem':
                self.open_item(args)
            else:
                if not self.active or command.get('expectedSessionId') != self.active['sessionId'] or command.get('expectedItemId') != self.active['itemId']:
                    raise ConnectError('STALE_STATE')
                if action == 'cancelNext':
                    self.suspended = True
                    self.next_at = None
                    self.event('nextDismissed', 'paused' if self.adapter.sample().get('paused') else 'playing', self.adapter.sample())
                elif action in ('setPlaying', 'seekTo', 'stop', 'showInfo', 'dismissInfo'):
                    self.adapter.command(action, args)
                else:
                    raise ConnectError('NOT_ALLOWED')
        except (KeyError, TypeError, ValueError, RuntimeError):
            receipt.update(status='failed', error={'code': 'UNAVAILABLE', 'message': 'Player action failed'})
        except ConnectError as error:
            receipt.update(status='rejected', error={'code': error.code, 'message': 'Action unavailable'})
        self.receipts[command_id] = receipt
        if len(self.receipts) > 64:
            del self.receipts[next(iter(self.receipts))]
        return receipt

    def end(self, reason, sample):
        if not self.active:
            return
        self.flush_events()
        self.call('sessions/end', sessionId=self.active['sessionId'], itemId=self.active['itemId'], reason=reason,
                  final={'positionMs': sample.get('positionMs', 0), 'durationMs': sample.get('durationMs'),
                         'state': 'ended', 'observedAtMs': self.clock()})
        if self.active.get('ownerKind') == 'guest':
            self.adapter.guest_gate(True)
        self.active = None
        self.adapter.release_owned()
        self.next_at = self.advance_intent = None

    def tick(self):
        if not self.credentials:
            self.register()
        if self.clock() >= self.heartbeat_at:
            self.call('receivers/heartbeat', foreground=True, cursor=self.cursor)
            self.heartbeat_at = self.clock() + 15000
        result = self.call('inbox/wait', cursor=self.cursor, waitMs=0)
        receipts = []
        for command in result.get('commands', []):
            receipts.append(self.execute(command))
            self.cursor = max(self.cursor, command['seq'])
        if receipts:
            self.call('inbox/ack', cursor=self.cursor, results=receipts)
        for prompt in result.get('prompts', []):
            key = prompt.get('promptNonce')
            if key in self.prompts or prompt.get('expiresAtMs', 0) <= self.clock():
                continue
            approved = self.adapter.approve(prompt)
            self.call('decisions', pendingId=prompt['pendingId'], purpose=prompt['purpose'],
                      decision='approve' if approved else 'decline', occupancyRevision=prompt['occupancyRevision'], promptNonce=key)
            self.prompts.add(key)
            if len(self.prompts) > 64:
                self.prompts = {key}
        self.snapshot = self.api.request('state/' + self.credentials['receiverId'], self.credentials['receiverToken'])
        self.snapshot = self.snapshot.get('snapshot', self.snapshot)
        self.adapter.guest_gate(bool(self.snapshot.get('guestGate')) or bool(self.active and self.active.get('ownerKind') == 'guest'))
        current = self.snapshot.get('current') or {}
        if self.active and current.get('itemId') != self.active['itemId']:
            self.adapter.stop_owned()
            self.active = None
        if not self.active:
            return
        if current.get('autoplaySuspended'):
            self.suspended = True
            self.next_at = None
        sample = self.adapter.sample()
        if sample.get('naturalEnded') and not self.active.get('ended'):
            self.event('ended', 'ended', sample)
            self.flush_events()
            self.active['ended'] = True
            self.next_at = self.clock() + 15000
        elif sample.get('playing') and not self.active.get('confirmed') and sample.get('positionMs', 0) > 100:
            self.event('firstFrame', 'playing', sample)
            self.flush_events()
            self.active['confirmed'] = True
            if self.active.get('ownerKind') == 'member' and self.active.get('mode') == 'handoff':
                self.adapter.activate_profile(self.active.get('profileId'))
        elif sample.get('stopped') and not self.active.get('ended'):
            self.event('stopped', 'ended', sample)
            self.end('stopped', sample)
            return
        elif sample.get('playing') and self.clock() >= self.sample_at:
            self.event('paused' if sample.get('paused') else 'playing', 'paused' if sample.get('paused') else 'playing', sample)
            self.sample_at = self.clock() + 30000
        self.flush_events()
        if self.active.get('ended'):
            successor = current.get('next')
            if self.suspended or self.active.get('sourceMode') == 'host' or (self.active.get('ownerKind') == 'guest' and self.active.get('mode') != 'handoff'):
                self.end('ended', sample)
                return
            if self.next_at and self.clock() >= self.next_at:
                if not successor:
                    self.end('ended', sample)
                    return
                if not self.advance_intent:
                    self.advance_intent = self.call('sessions/advance-intent', sessionId=self.active['sessionId'],
                                                   itemId=self.active['itemId'], nextRef=successor['ref'])
                intent = current.get('advanceIntent') or {}
                if can_advance(current, intent, self.active['itemId'], self.clock) and intent.get('intentId') == self.advance_intent.get('intentId'):
                    result = self.call('sessions/advance', sessionId=self.active['sessionId'], itemId=self.active['itemId'],
                                       nextRef=successor['ref'], successor={'content': successor['content'], 'positionMs': 0}, intentId=intent['intentId'])
                    self.open_item(dict(self.active, itemId=result['itemId'], transferRef=result['transferRef'],
                                        content=successor['content'], preview=successor.get('preview'), next=None, mode=self.active['mode']))
                elif self.advance_intent.get('expiresAtMs', 0) <= self.clock():
                    self.end('ended', sample)
        elif self.active.get('mediaAccessId') and self.clock() >= self.refresh_at:
            refreshed = self.call('media/refresh', sessionId=self.active['sessionId'], itemId=self.active['itemId'], mediaAccessId=self.active['mediaAccessId'])
            validate_descriptor(refreshed['descriptor'], self.active.get('ownerKind') == 'guest', self.clock)
            self.refresh_at = self.clock() + 30000

    def disconnect(self):
        self.suspended = True
        self.next_at = None
        self.advance_intent = None

