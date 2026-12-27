"""Protocol policy checks; runs without Kodi or network access."""
import importlib.util
import pathlib
import unittest

spec = importlib.util.spec_from_file_location('connect', pathlib.Path(__file__).parent / 'plugin.video.roostertv/resources/lib/connect.py')
connect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(connect)

class Adapter:
    def __init__(self):
        self.sample_value = {'playing': True, 'positionMs': 1000, 'durationMs': 100000}
        self.gate = False
        self.activated = []
        self.plays = []
        self.ordinary = False
    def account_token(self): return 'account'
    def version(self): return 'test'
    def name(self): return 'Kodi'
    def profile_id(self): return 7
    def guest_gate(self, value): self.gate = value
    def is_guest_gate(self): return self.gate
    def verify_profile(self, value): pass
    def activate_profile(self, value): self.activated.append(value)
    def exact_source(self, value): return descriptor()
    def stop_owned(self): pass
    def release_owned(self): pass
    def is_ordinary_playing(self): return self.ordinary
    def approve(self, prompt): return False
    def play(self, descriptor, args): self.plays.append(args)
    def sample(self): return self.sample_value
    def command(self, action, args): pass


def descriptor():
    return {'kind': 'hls', 'url': 'https://example.com/a.m3u8', 'expiresAtMs': 999999}


class Api:
    def __init__(self):
        self.calls = []
        self.current = {'sessionId': 'session', 'itemId': 'item', 'naturalEnded': False}
        self.fail_events = False
    def request(self, route, token=None, body=None):
        self.calls.append((route, body))
        if route == 'receivers/open': return {'receiverId': 'receiver', 'generation': 'generation', 'receiverToken': 'token'}
        if route == 'inbox/wait': return {'commands': []}
        if route.startswith('state/'): return {'snapshot': {'current': self.current}}
        if route == 'media/redeem': return {'descriptor': descriptor(), 'mediaAccessId': 'access'}
        if route == 'events':
            if self.fail_events: raise connect.ConnectError('UNAVAILABLE')
            if body['event'] == 'ended': self.current['naturalEnded'] = True
        return {}


class Tests(unittest.TestCase):
    def setUp(self):
        self.now = 10000
        self.api, self.adapter = Api(), Adapter()
        self.receiver = connect.Receiver(self.api, self.adapter, {}, lambda: self.now)
        self.receiver.register()
        self.args = {'sessionId': 'session', 'itemId': 'item', 'mode': 'handoff',
                     'ownerKind': 'member', 'profileId': 7, 'transferRef': 'transfer',
                     'content': {'kind': 'movie', 'catalogId': 'tt1', 'videoId': 'tt1'}}
    def open(self): self.receiver.open_item(self.args)
    def test_descriptor_requires_expiry(self):
        value = descriptor(); del value['expiresAtMs']
        with self.assertRaises(connect.ConnectError): connect.validate_descriptor(value)
    def test_descriptor_rejects_private_and_pipe(self):
        for url in ('https://127.0.0.1/movie', 'http://example.com/movie', 'https://example.com/a|x=y'):
            with self.assertRaises(connect.ConnectError): connect.validate_descriptor(dict(descriptor(), url=url), clock=lambda: 1)
    def test_guest_credentials_rejected(self):
        with self.assertRaises(connect.ConnectError): connect.validate_descriptor(dict(descriptor(), headers={'Authorization':'secret'}), True, lambda: 1)
    def test_local_occupancy_requires_approval(self):
        self.adapter.ordinary = True
        with self.assertRaises(connect.ConnectError): self.open()
        self.assertFalse(self.adapter.plays)
    def test_first_frame_waits_for_history_ack(self):
        self.open(); self.api.fail_events = True
        with self.assertRaises(connect.ConnectError): self.receiver.tick()
        self.assertFalse(self.adapter.activated)
    def test_profile_kept_after_success(self):
        self.open(); self.receiver.tick()
        self.assertEqual([7], self.adapter.activated)
    def test_guest_does_not_activate_host_profile(self):
        self.args['ownerKind'] = 'guest'; self.open(); self.receiver.tick()
        self.assertFalse(self.adapter.activated)
    def test_disconnect_keeps_current_without_successor(self):
        self.open(); self.receiver.disconnect()
        self.assertIsNotNone(self.receiver.active)
        self.adapter.sample_value = {'naturalEnded':True, 'positionMs':100000, 'durationMs':100000}
        self.receiver.tick()
        self.assertIsNone(self.receiver.active)
        self.assertFalse(any(route.startswith('sessions/advance') for route, _ in self.api.calls))
    def test_late_successor_gets_countdown_window(self):
        self.open(); self.adapter.sample_value = {'naturalEnded':True, 'positionMs':100000}
        self.receiver.tick()
        self.assertIsNotNone(self.receiver.active)
        self.now += 15001; self.receiver.tick()
        self.assertIsNone(self.receiver.active)
    def test_stopped_never_advances(self):
        self.open(); self.adapter.sample_value = {'stopped':True, 'positionMs':50000}
        self.receiver.tick()
        self.assertFalse(any(route.startswith('sessions/advance') for route, _ in self.api.calls))
        final = next(body['final'] for route, body in self.api.calls if route == 'sessions/end')
        self.assertEqual(self.now, final['observedAtMs'])
    def test_guest_personal_stream_keeps_auto_next_window(self):
        self.args.update(ownerKind='guest', sourceMode='phone')
        self.open(); self.adapter.sample_value = {'naturalEnded': True, 'positionMs': 100000}
        self.receiver.tick()
        self.assertIsNotNone(self.receiver.active)
    def test_guest_host_source_never_auto_advances(self):
        self.args.update(ownerKind='guest', sourceMode='host', mode='local')
        self.open(); self.adapter.sample_value = {'naturalEnded': True, 'positionMs': 100000}
        self.receiver.tick()
        self.assertIsNone(self.receiver.active)
        self.assertFalse(any(route.startswith('sessions/advance') for route, _ in self.api.calls))
    def test_confirmation_requires_natural_end(self):
        intent={'confirmed':True,'itemId':'item','expiresAtMs':20000}
        self.assertFalse(connect.can_advance(self.api.current,intent,'item',lambda:self.now))
        self.api.current['naturalEnded']=True
        self.assertTrue(connect.can_advance(self.api.current,intent,'item',lambda:self.now))
        self.api.current['autoplaySuspended']=True
        self.assertFalse(connect.can_advance(self.api.current,intent,'item',lambda:self.now))
    def test_duplicate_command_is_not_replayed(self):
        command={'commandId':'cmd','action':'openItem','args':self.args,'expiresAtMs':20000}
        self.receiver.execute(command); self.receiver.execute(command)
        self.assertEqual(1,len(self.adapter.plays))

if __name__ == '__main__': unittest.main()
