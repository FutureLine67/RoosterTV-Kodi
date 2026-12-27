import importlib
import sys
import unittest
from unittest.mock import MagicMock, patch
import test_sources

with patch.dict(sys.modules, {name: MagicMock() for name in ('xbmc', 'xbmcgui', 'xbmcplugin', 'xbmcaddon', 'xbmcvfs')}):
    kodi = importlib.import_module('resources.lib.connect_kodi')

class Api:
    def __init__(self): self.calls=[]; self.revision=1
    def request(self, route, token=None, body=None):
        self.calls.append((route,body))
        if route.startswith('state/'):
            return {'generation':'generation','occupancyRevision':1,'stateRevision':self.revision}
        if route == 'media/reference': return {'mediaRef':'media'}
        if route == 'sessions/prepare':
            self.revision=2
            return {'status':'prepared','pendingId':'pending'}
        if route == 'sessions/commit': return {'sessionId':'session','itemId':'item'}
        return {}

class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.backend=MagicMock()
        self.backend.profile_id.return_value=4
        self.backend.token.return_value='token'
        self.patches=[patch.object(kodi,'identity',return_value={'installationId':'installation','installationSecret':'secret'}),
                      patch.object(kodi.nuvio,'Backend',return_value=self.backend),
                      patch.object(kodi.nuvio,'_read_json',return_value={'content_id':'tt1','url':'https://example.com/movie.mp4','connect_source':''}),
                      patch.object(kodi,'xbmc')]
        for p in self.patches: p.start(); self.addCleanup(p.stop)
        kodi.xbmc.Player.return_value.isPlayingVideo.return_value=False
        self.remote=kodi.Remote(); self.remote.api=Api()
        self.remote.receiver={'receiverId':'receiver'}
        self.remote.snapshot={'generation':'generation'}
        self.remote.lease={'leaseId':'lease','kind':'interactive'}
    def prepare(self): return next(b for r,b in self.remote.api.calls if r=='sessions/prepare')
    def test_member_handoff_binds_profile_and_refreshes_revision(self):
        self.remote.send()
        self.assertEqual(4,self.prepare()['profileId'])
        commit=next(b for r,b in self.remote.api.calls if r=='sessions/commit')
        self.assertEqual(2,commit['stateRevision'])
        self.assertEqual(('session',4),self.remote.origin)
    def test_tv_source_has_no_phone_profile_or_media(self):
        self.remote.send(local=True)
        self.assertNotIn('profileId',self.prepare())
        self.assertNotIn('mediaRef',self.prepare())
        self.assertFalse(any(r=='media/reference' for r,b in self.remote.api.calls))
    def test_signed_guest_tv_source_records_guest_profile(self):
        self.remote.guest=True
        self.remote.send(local=True)
        self.assertEqual(4,self.prepare()['profileId'])
    def test_unsigned_guest_has_no_host_profile(self):
        self.remote.guest=True; self.remote.signed_in=False
        self.remote.send()
        self.assertNotIn('profileId',self.prepare())
    def test_profile_change_blocks_commit(self):
        self.backend.profile_id.side_effect=[4,5]
        with self.assertRaises(kodi.ConnectError): self.remote.send()
        self.assertFalse(any(r=='sessions/commit' for r,b in self.remote.api.calls))
    def test_live_identity(self):
        self.assertEqual({'kind':'live','stationId':'station'},kodi.content_from_playback({'live':True,'station_id':'station'}))

if __name__=='__main__': unittest.main()
