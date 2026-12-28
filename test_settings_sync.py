"""Revision, account and profile boundaries for Kodi preference sync."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.error import HTTPError
import test_sources
import sys
with patch.dict(sys.modules, {name: Mock() for name in ('xbmc','xbmcplugin','xbmcgui','xbmcaddon','xbmcvfs')}):
    from resources.lib import settings_sync as sync


class PreferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.backend = Mock(url='https://api.roostertv.app', key='public')
        self.backend.profile_id.return_value = 1
        self.backend.token.return_value = 'fixture-user'
        self.editor = sync.SettingsSync(self.backend)
        self.local = dict(sync.DEFAULTS)
        self.local_patch = patch.object(sync, 'local_settings', return_value=self.local)
        self.local_patch.start();self.addCleanup(self.local_patch.stop)
        self.applied = patch.object(sync, 'apply_settings').start()
        self.addCleanup(patch.stopall)
        patch.object(sync.nuvio, 'profile_path', side_effect=lambda n: str(Path(self.tmp.name)/n)).start()
        patch.object(sync.nuvio, '_read_json', side_effect=lambda p: json.loads(Path(p).read_text()) if Path(p).exists() else None).start()
        patch.object(sync.nuvio, '_write_json', side_effect=lambda p,v: Path(p).write_text(json.dumps(v))).start()

    def slot(self, settings):
        return {'t':'str','v':json.dumps({'schemaVersion':1,'settings':settings})}

    def test_backend_requests_identify_roostertv_instead_of_python(self):
        from io import BytesIO
        from contextlib import closing
        def response(request, timeout):
            self.assertEqual(request.get_header('User-agent'), 'RoosterTV-Kodi/1.10.5')
            self.assertEqual(request.full_url, self.backend.url + sync.ROUTE)
            self.assertEqual(timeout, 25)
            return closing(BytesIO(b'{"revision": 1, "data": {}}'))
        with patch.object(sync.urllib.request, 'urlopen', side_effect=response):
            self.assertEqual(self.editor.request('GET')['revision'], 1)
            self.assertEqual(self.editor.request('PUT', {'data': {}, 'baseRevision': 0})['revision'], 1)

    def test_guest_never_requests_or_reads_local_preferences(self):
        self.backend.ready.return_value = False
        self.editor.request = Mock()
        self.assertTrue(self.editor.sync()['guest'])
        self.editor.request.assert_not_called()
        sync.local_settings.assert_not_called()

    def test_first_remote_pull_does_not_write(self):
        remote = dict(self.local, skip_opening=True)
        self.editor.request = Mock(return_value={'revision':8,'data':{'kodi_settings':self.slot(remote)}})
        result=self.editor.sync()
        self.assertFalse(result['saved'])
        self.editor.request.assert_called_once_with('GET')
        self.applied.assert_called_once_with(remote)

    def test_profile_slot_preserves_other_settings_and_credentials(self):
        self.backend.profile_id.return_value = 9
        data={'playlists':{'t':'str','v':'credential fixture'},'kodi_settings':self.slot(dict(self.local,skip_opening=True))}
        self.editor.request=Mock(side_effect=[{'revision':7,'data':copy.deepcopy(data)}, {'revision':8}])
        self.editor.sync()
        call=self.editor.request.call_args_list[1].args
        self.assertEqual(call[0],'PUT')
        payload=call[1]
        self.assertEqual(payload['baseRevision'],7)
        self.assertEqual(payload['data']['playlists'],data['playlists'])
        self.assertEqual(payload['data']['kodi_settings'],data['kodi_settings'])
        self.assertEqual(set(json.loads(payload['data']['kodi_settings_9']['v'])['settings']),set(sync.DEFAULTS))

    def test_retries_refetch_and_merge_after_revision_conflict(self):
        self.editor.request=Mock(side_effect=[{'revision':1,'data':{}},HTTPError('fixture',409,'conflict',{},None),{'revision':2,'data':{'new_source':{'t':'str','v':'new'}}},{'revision':3}])
        self.editor.sync()
        retry=self.editor.request.call_args_list[-1].args[1]
        self.assertEqual(retry['baseRevision'],2)
        self.assertEqual(retry['data']['new_source']['v'],'new')

    def test_conflict_exhaustion_keeps_local_and_no_baseline(self):
        self.editor.request=Mock(side_effect=sum(([{'revision':i,'data':{}},HTTPError('fixture',409,'conflict',{},None)] for i in range(3)),[]))
        with self.assertRaises(sync.nuvio.NuvioError):self.editor.sync()
        self.applied.assert_not_called()
        self.assertEqual(list(Path(self.tmp.name).glob('*.json')),[])

    def test_independent_local_and_remote_changes_merge(self):
        local=dict(self.local,skip_opening=True)
        remote=dict(self.local,cache_minutes=30)
        self.assertEqual(sync.merge_settings(self.local,local,remote),dict(local,cache_minutes=30))

    def test_same_field_conflict_preserves_changes(self):
        with self.assertRaises(sync.nuvio.NuvioError):
            sync.merge_settings(self.local,dict(self.local,cache_minutes=20),dict(self.local,cache_minutes=30))

    def test_backend_domain_move_preserves_existing_local_baseline_namespace(self):
        self.backend.url='https://roostertv-api.nolanslab.cc'
        legacy=self.editor.identity()
        self.backend.url='https://api.roostertv.app'
        self.assertEqual(legacy,self.editor.identity())

    def test_account_identity_isolated_and_profile_isolated(self):
        first=self.editor.identity()[0]
        self.backend.token.return_value='another-user'
        self.assertNotEqual(first,self.editor.identity()[0])
        self.backend.token.return_value='fixture-user';self.backend.profile_id.return_value=2
        self.assertNotEqual(first,self.editor.identity()[0])

    def test_invalid_remote_does_not_apply_or_write(self):
        self.editor.request=Mock(return_value={'revision':2,'data':{'kodi_settings':self.slot(dict(self.local,live_buffer=99))}})
        with self.assertRaises(sync.nuvio.NuvioError):self.editor.sync()
        self.applied.assert_not_called();self.editor.request.assert_called_once_with('GET')

    def test_local_edit_during_request_is_preserved(self):
        self.editor.request=Mock(return_value={'revision':2,'data':{'kodi_settings':self.slot(self.local)}})
        sync.local_settings.side_effect=[dict(self.local),dict(self.local,cache_minutes=20)]
        with self.assertRaises(sync.nuvio.NuvioError):self.editor.sync()
        self.applied.assert_not_called()
        self.editor.request.assert_called_once_with('GET')

    def test_reject_sensitive_unknown_settings_and_header_injection(self):
        for value in (dict(self.local,password='no'),dict(self.local,user_agent='agent\r\nCookie: no'),dict(self.local,user_agent='x'*301)):
            with self.assertRaises(sync.nuvio.NuvioError):sync.validate(value)


if __name__=='__main__':unittest.main()
