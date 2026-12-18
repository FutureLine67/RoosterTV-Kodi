"""Exercise the real plugin menu with Kodi and its network replaced at the edges."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).parent / 'plugin.video.roostertv'))
with patch.dict(sys.modules, {name: MagicMock() for name in
                             ('xbmc', 'xbmcplugin', 'xbmcgui', 'xbmcaddon', 'xbmcvfs')}), \
        patch.object(sys, 'argv', ['plugin://test', '1']):
    from resources.lib import menu, nuvio, login, account



class AccountEditorTests(unittest.TestCase):
    def setUp(self):
        self.backend = MagicMock(profile='9')
        self.backend.profile_id.return_value = 9
        self.backend.token.return_value = 'fixture'
        self.editor = menu.profiles.Profile(self.backend)

    def test_user_must_be_authenticated(self):
        self.backend.ready.return_value = False
        with self.assertRaises(nuvio.NuvioError):
            menu.profiles.Profile(self.backend)

    def test_profile_scope(self):
        with patch.object(self.editor,'request', return_value={'profiles':[{'profileIndex':1}]}):
            with self.assertRaises(nuvio.NuvioError):
                self.editor.row()

    def test_select_icon(self):
        with patch.object(self.editor,'request') as api, patch.object(menu.profiles,'xbmcgui') as gui:
            api.side_effect = [{'profiles':[{'profileIndex':9,'name':'Sample','pinEnabled':False}]},
                               {'avatars':[{'id':'avatar_rooster_love','url':'/icon.png','displayName':'Love'}]},{}]
            gui.Dialog.return_value.select.side_effect = [1,0]
            self.editor.edit()
            api.assert_called_with('/profiles/9','PATCH',{'avatarId':'avatar_rooster_love'})

    def test_multipart_upload_no_local_path(self):
        with patch.object(menu.profiles,'xbmcvfs') as vfs, patch.object(self.editor,'request') as api:
            file = vfs.File.return_value
            file.size.return_value = 24
            file.readBytes.return_value = b'\x89PNG\r\n\x1a\n' + b'x'*16
            self.editor.upload('pictures/localname.png')
            self.assertEqual(api.call_args.args[:2],('/profiles/9/avatar','POST'))
            self.assertNotIn(b'localname',api.call_args.args[2])
            self.assertIn(b'name="avatar"',api.call_args.args[2])
            file.size.return_value = 2000000
            with self.assertRaises(nuvio.NuvioError):
                self.editor.upload('too-large.png')
            api.assert_called_once()

    def test_parse_mixed_line_endings_and_overlong_input(self):
        rows = nuvio.parse_playlist('#EXTM3U\r\n#EXTINF:1,x\n'+'x'*70000+'\n#EXTINF:1,Y\rhttps://fixture/y')
        self.assertEqual([row['name'] for row in rows], ['Y'])

class OpeningTests(unittest.TestCase):
    def test_interactive_launch_does_not_wait_for_video(self):
        with patch.object(menu, 'xbmc') as kodi, patch.object(menu, 'xbmcgui') as gui, \
                patch.object(menu, 'show_root') as root, \
                patch.object(sys, 'argv', ['plugin://test', '1', '']):
            kodi.getCondVisibility.return_value = True
            player = kodi.Player.return_value
            player.isPlaying.return_value = False
            gui.Window.return_value.getProperty.return_value = ''
            menu.run()
            player.play.assert_called_once()
            self.assertTrue(Path(player.play.call_args.args[0]).is_file())
            kodi.Monitor.assert_not_called()
            player.stop.assert_not_called()
            root.assert_called_once()

    def test_opening_skips_widgets_playback_and_quick_reentry(self):
        with patch.object(menu, 'xbmc') as kodi, patch.object(menu, 'xbmcgui') as gui:
            for visible, playing, previous in [(False, False, ''), (True, True, ''),
                                               (True, False, str(menu.time.monotonic()))]:
                kodi.getCondVisibility.return_value = visible
                kodi.Player.return_value.isPlaying.return_value = playing
                gui.Window.return_value.getProperty.return_value = previous
                menu.play_opening()
                kodi.Player.return_value.play.assert_not_called()


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.settings = {}
        self.linked = False
        self.playlists = []
        self.addons = []
        self.seen = []
        self.requests = []

        def fetch(url, **kwargs):
            self.assertTrue(url.startswith('https://roostertv-api.nolanslab.cc/'))
            self.requests.append((url, kwargs))
            if url.endswith('/playlists'):
                if 'data' in kwargs:
                    self.playlists = [{'id': 'added', 'enabled': True}]
                    return {'playlist': self.playlists[0]}
                return {'playlists': self.playlists}
            if '/rest/v1/addons?' in url:
                return self.addons
            self.fail(url)

        for obj, key, replacement in [
            (nuvio, 'setting', lambda key, default='': self.settings.get(key, default)),
            (nuvio.Backend, 'ready', lambda backend: self.linked),
            (nuvio.Backend, 'token', lambda backend: 'session'),
            (nuvio, 'fetch', fetch), (nuvio, 'cache_put', MagicMock()),
            (menu, 'add_folder', lambda label, props, **kwargs: self.seen.append(props['action'])),
        ]:
            change = patch.object(obj, key, replacement)
            change.start()
            self.addCleanup(change.stop)

    def test_guest(self):
        menu.show_root()
        self.assertIn('local_m3u', self.seen)
        self.assertNotIn('groups', self.seen)
        self.assertNotIn('add_xtream', self.seen)
        self.assertFalse(self.requests)
        for key in ('m3u_url', 'addon_url'):
            self.settings = {key: 'https://source.test/'}
            self.assertTrue(menu.has_media_source())
        self.assertFalse(self.requests)

    def test_empty_then_add(self):
        self.linked = True
        self.playlists = [{'id': 'disabled', 'enabled': False}]
        menu.show_root()
        self.assertIn('add_xtream', self.seen)
        self.assertNotIn('groups', self.seen)
        self.assertEqual(nuvio.Backend().url, login._backend_url())
        account.Account().add_playlist({'name': 'News', 'type': 'm3u', 'url': 'https://source.test/'})
        menu.show_root()
        self.assertIn('groups', self.seen)

    def test_metadata_only(self):
        self.linked = True
        self.addons = [{'url': 'https://v3-cinemeta.strem.io/manifest.json'}]
        self.assertFalse(menu.has_media_source())

    def test_account_addon(self):
        self.linked = True
        self.addons = [{'url': 'https://source.test/manifest.json'}]
        self.assertTrue(menu.has_media_source())
        self.assertEqual(nuvio.Vod().base, 'https://source.test')

    def test_combined_catalogs_and_credits(self):
        self.linked = True
        self.playlists = [{'type': 'xtream', 'id': 'provider', 'enabled': True}]
        self.addons = [{'url': 'https://media.test/manifest.json'},
                       {'url': 'https://disabled.test/manifest.json', 'enabled': False}]
        self.settings['addon_url'] = 'https://manual.test/manifest.json'
        self.settings['profile_id'] = '12'
        self.assertEqual(nuvio.Backend().profile_id(), 12)
        self.settings['profile_id'] = '1'
        menu.show_root()
        for action in ['about', 'sports', 'local', 'sources']:
            self.assertIn(action, self.seen)
        sources = account.vod_sources()
        self.assertEqual([x['type'] for x in sources], ['xtream', 'vodstack', 'vodstack'])
        self.assertEqual(nuvio.Vod(sources[1]['url']).base, 'https://media.test')
        menu.show_catalogs('movie')
        self.assertEqual(self.seen.count('vod_source'), 3)

    def test_outage_is_not_an_empty_account(self):
        self.linked = True
        self.playlists = None
        with self.assertRaises(nuvio.NuvioError):
            menu.has_media_source()
        with patch.object(menu, 'note_folder') as notice:
            menu.show_root()
            self.assertIn('Could not check', notice.call_args.args[0])


if __name__ == '__main__':
    unittest.main()
