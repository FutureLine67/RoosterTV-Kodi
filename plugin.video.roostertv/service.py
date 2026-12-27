# -*- coding: utf-8 -*-
"""Background service: send watch progress to the RoosterTV backend.

The plugin writes playback.json when it starts a movie or an episode.
This service watches the player, keeps the last position, and sends it
on pause, on stop and every five minutes. Live channels are never sent.
"""

import json
import os
import sys
import time

import xbmc
import xbmcaddon
import xbmcvfs

ADDON_ID = 'plugin.video.roostertv'
ADDON = xbmcaddon.Addon(ADDON_ID)
ADDON_PATH = os.path.dirname(os.path.abspath(__file__))
if ADDON_PATH not in sys.path:
    sys.path.insert(0, ADDON_PATH)

from resources.lib import nuvio
from resources.lib.settings_sync import SettingsSync
from resources.lib.connect_kodi import KodiService
from resources.lib.nuvio import NuvioError

POLL_SECONDS = 3
CHECKPOINT_SECONDS = 300
MIN_POSITION_MS = 30000


def playback_path():
    try:
        root = xbmcvfs.translatePath(ADDON.getAddonInfo('profile'))
    except Exception:
        root = ADDON.getAddonInfo('profile')
    return os.path.join(root, 'playback.json')


def load_playback():
    try:
        with open(playback_path(), 'r', encoding='utf-8') as handle:
            data = json.load(handle)
    except Exception:
        return None
    if not isinstance(data, dict) or not data.get('content_id') or data.get('live'):
        return None
    if not data.get('url'):
        return None
    return data


def plain_url(url):
    return (url or '').split('|', 1)[0]


def same_stream(playing, saved):
    playing = plain_url(playing)
    saved = plain_url(saved)
    if not playing or not saved:
        return False
    return playing == saved or playing.startswith(saved) or saved.startswith(playing)


def number(getter):
    try:
        value = float(getter())
    except Exception:
        return 0.0
    return value if value > 0 else 0.0


def send_progress(item, sample):
    if not nuvio.ADDON.getSettingBool('write_progress'):
        return
    if not item or not sample:
        return
    position = int(sample.get('position') or 0)
    duration = int(sample.get('duration') or 0)
    if position < MIN_POSITION_MS or duration <= 0:
        return
    if duration - position <= 15000:
        position = duration
    if position > duration:
        position = duration
    season = item.get('season')
    episode = item.get('episode')
    content_id = item.get('content_id') or ''
    if not content_id:
        return
    key = content_id
    if season is not None and episode is not None:
        key = '%s_s%se%s' % (content_id, season, episode)
    entry = {
        'content_id': content_id,
        'content_type': item.get('content_type') or 'movie',
        'video_id': '',
        'season': season,
        'episode': episode,
        'position': position,
        'duration': duration,
        'last_watched': int(time.time() * 1000),
        'progress_key': key,
    }
    try:
        backend = nuvio.Backend()
        backend.profile = item.get('_owner_profile', backend.profile)
        backend.push_progress(entry)
        xbmc.log('RoosterTV sync: progress saved for %s' % content_id, xbmc.LOGINFO)
    except NuvioError as error:
        xbmc.log('RoosterTV sync: progress not saved. %s' % error, xbmc.LOGWARNING)
    except Exception as error:
        xbmc.log('RoosterTV sync: progress not saved. %s' % error, xbmc.LOGWARNING)


class LiveBufferPlayer(xbmc.Player):
    connect_end_reason = None

    def onPlayBackEnded(self):
        self.connect_end_reason = "ended"

    def onPlayBackStopped(self):
        self.connect_end_reason = "stopped"

    def onPlayBackError(self):
        self.connect_end_reason = "error"

    def onAVStarted(self):
        # Only pre-roll live items our add-on resolved. Never toggle other players.
        try:
            seconds = min(15, int(ADDON.getSetting('live_buffer') or 0))
            if seconds <= 0 or self.getPlayingItem().getProperty('RoosterTV.Live') != 'true':
                return
            source = self.getPlayingFile()
            if xbmc.getCondVisibility('Player.Paused'):
                return
            self.pause()
            monitor = xbmc.Monitor()
            for _ in range(seconds * 4):
                if monitor.waitForAbort(0.25) or not self.isPlayingVideo() or self.getPlayingFile() != source:
                    return
                if not xbmc.getCondVisibility('Player.Paused'):
                    return
            if self.getPlayingItem().getProperty('RoosterTV.Live') == 'true':
                self.pause()
        except (RuntimeError, ValueError, AttributeError):
            return


def run():
    monitor = xbmc.Monitor()
    player = LiveBufferPlayer()
    connect = KodiService(player)
    item = None
    sample = None
    playing = False
    paused = False
    sent_at = 0.0
    last_sent = ''
    preferences_due = 0.0
    while not monitor.abortRequested():
        connect.tick()
        try:
            active = player.isPlayingVideo()
        except Exception:
            active = False
        if not active and time.monotonic() >= preferences_due:
            preferences_due = time.monotonic() + 300
            try:
                SettingsSync().sync()
            except NuvioError as error:
                xbmc.log('RoosterTV preferences: %s' % error, xbmc.LOGWARNING)
        if active:
            try:
                playing_file = player.getPlayingFile()
            except Exception:
                playing_file = ''
            saved = None if connect.adapter.owned else load_playback()
            if not saved or not same_stream(playing_file, saved.get('url')):
                if playing:
                    send_progress(item, sample)
                item = None
                sample = None
                playing = False
                paused = False
            else:
                if not playing:
                    item = dict(saved, _owner_profile=nuvio.Backend().profile_id())
                    sample = None
                    playing = True
                    paused = False
                    sent_at = time.time()
                position = int(number(player.getTime) * 1000)
                duration = int(number(player.getTotalTime) * 1000)
                if duration <= 0:
                    try:
                        duration = int(item.get('duration') or 0)
                    except (TypeError, ValueError):
                        duration = 0
                if position > 0 or duration > 0:
                    sample = {'position': position, 'duration': duration}
                try:
                    is_paused = not player.isPlaying()
                except Exception:
                    is_paused = False
                if is_paused and not paused:
                    paused = True
                    send_progress(item, sample)
                    sent_at = time.time()
                elif not is_paused:
                    paused = False
                    if sample and time.time() - sent_at >= CHECKPOINT_SECONDS:
                        stamp = '%s|%s' % (item.get('content_id'), sample.get('position'))
                        if stamp != last_sent:
                            send_progress(item, sample)
                            last_sent = stamp
                            sent_at = time.time()
        elif playing:
            send_progress(item, sample)
            item = None
            sample = None
            playing = False
            paused = False
        if monitor.waitForAbort(POLL_SECONDS):
            break
    if playing:
        send_progress(item, sample)
    connect.close()


if __name__ == '__main__':
    try:
        run()
    except Exception as error:
        xbmc.log('RoosterTV sync service stopped: %s' % error, xbmc.LOGERROR)
