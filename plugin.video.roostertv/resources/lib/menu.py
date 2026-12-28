# -*- coding: utf-8 -*-
"""Menus, lists and playback for the RoosterTV Kodi add-on."""

import json
import os
import sys
import time
import urllib.parse

import xbmc
import xbmcplugin
import xbmcgui

from resources.lib import account
from resources.lib import favorite_sync
from resources.lib import library
from resources.lib import login
from resources.lib import nuvio
from resources.lib import sports
from resources.lib import profiles
from resources.lib.settings_sync import SettingsSync
from resources.lib import tmdb
from resources.lib.nuvio import NuvioError

ADDON = nuvio.ADDON
HANDLE = int(sys.argv[1]) if len(sys.argv) > 1 else -1
BASE = sys.argv[0] if sys.argv else 'plugin://plugin.video.roostertv/'

_ENDED = False


def url_for(**params):
    clean = dict((key, value) for key, value in params.items() if value not in (None, ''))
    return BASE + '?' + urllib.parse.urlencode(clean)


def finish(succeeded=True):
    global _ENDED
    if _ENDED:
        return
    _ENDED = True
    try:
        xbmcplugin.endOfDirectory(HANDLE, succeeded=succeeded, cacheToDisc=False)
    except Exception:
        pass


def note(message):
    xbmcgui.Dialog().notification('RoosterTV', message, xbmcgui.NOTIFICATION_INFO, 4000)


def signed_in():
    try:
        return nuvio.Backend().ready()
    except Exception:
        return False


def live_channels():
    """Channels of the signed-in account, else the playlist from Settings."""
    playlist_url = nuvio.setting('m3u_url')
    if signed_in():
        service = account.Account()
        try:
            source = service.source('live')
        except NuvioError:
            if playlist_url:
                return nuvio.playlist()
            raise
        if source:
            return account.live_channels(service)
        if not playlist_url:
            raise NuvioError('Your account has no live TV source. Add one in the RoosterTV app '
                             'or the web account.')
    return nuvio.playlist()


def add_folder(label, params, art=None, info=None, context=None):
    item = xbmcgui.ListItem(label=label, offscreen=True)
    if art:
        item.setArt(art)
    if info:
        item.setInfo('video', info)
    if context:
        item.addContextMenuItems(context)
    xbmcplugin.addDirectoryItem(HANDLE, url_for(**params), item, True)


def add_play(label, params, art=None, info=None, context=None):
    item = xbmcgui.ListItem(label=label, offscreen=True)
    if art:
        item.setArt(art)
    if info:
        item.setInfo('video', info)
    if context:
        item.addContextMenuItems(context)
    item.setProperty('IsPlayable', 'true')
    xbmcplugin.addDirectoryItem(HANDLE, url_for(**params), item, False)


def reaction(emotion):
    return os.path.normpath(os.path.join(os.path.dirname(__file__), '..', 'reactions', 'rooster_' + emotion + '.png'))


def note_folder(message):
    item = xbmcgui.ListItem(label=message, offscreen=True)
    lower = message.lower()
    emotion = ('sleepy' if 'maintenance' in lower or '503' in lower else
               'nervous' if any(x in lower for x in ('network', 'connect', 'reach', 'could not', 'timeout')) else
               'sad' if 'yet' in lower or 'empty' in lower else
               'dizzy' if 'wrong' in lower or 'error' in lower else 'confused')
    item.setArt({'icon': reaction(emotion), 'thumb': reaction(emotion)})
    xbmcplugin.addDirectoryItem(HANDLE, url_for(action='noop'), item, False)
    if emotion in ('dizzy', 'nervous', 'sleepy'):
        add_folder('Try again', {'action': 'root'})


def finish_setup(message):
    note_folder(message)
    add_folder('Open Settings', {'action': 'settings'})
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def fail(message):
    xbmcgui.Dialog().notification('RoosterTV', message, reaction('shocked'), 5000)
    try:
        xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem(offscreen=True))
    except Exception:
        pass


def save_playback(progress, url, duration):
    data = dict(progress)
    data['url'] = url
    data['duration'] = int(duration or 0)
    data['live'] = False
    try:
        with open(nuvio.profile_path('playback.json'), 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
    except Exception:
        pass


def clear_playback():
    try:
        os.remove(nuvio.profile_path('playback.json'))
    except Exception:
        pass


def resolve(url, label, art=None, live=False, resume=0, duration=0, progress=None):
    if not url:
        fail('This stream has no address.')
        return
    if live:
        clear_playback()
    elif progress:
        save_playback(progress, url, duration)
    agent = nuvio.user_agent()
    if agent and '|' not in url:
        url = url + '|User-Agent=' + urllib.parse.quote(agent, safe='')
    item = xbmcgui.ListItem(label=label or 'Stream', path=url)
    if art:
        item.setArt({'thumb': art, 'icon': art})
    item.setInfo('video', {'title': label or ''})
    item.setContentLookup(False)
    if live:
        item.setProperty('IsLive', 'true')
        item.setProperty('RoosterTV.Live', 'true')
    # The backend stores milliseconds. Kodi wants seconds.
    if resume and resume > 0:
        seconds = int(resume / 1000)
        item.setProperty('StartOffset', str(seconds))
        item.setProperty('ResumeTime', str(seconds))
    if duration and duration > 0:
        item.setProperty('TotalTime', str(int(duration / 1000)))
    xbmcplugin.setResolvedUrl(HANDLE, True, item)


def _int(value):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def _int_or_none(value):
    if value is None or value == '':
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- live TV

def favourite_key(channel):
    if channel.get('content_id'):
        return channel['content_id']
    return nuvio.live_content_id(channel.get('url') or '')


def channel_favourite_id(channel, saved):
    key = favourite_key(channel)
    if key and key in saved:
        return key
    sid = channel.get('stream_id') or nuvio.stream_id(channel.get('url') or '')
    if sid:
        for content_id in saved:
            if content_id.endswith(':live:' + sid):
                return content_id
    return ''


def favourite_map(channels=None):
    backend = nuvio.Backend()
    if not backend.ready():
        return {}
    try:
        rows = backend.favourites()
    except NuvioError:
        rows = []
    saved = dict((row.get('content_id'), row) for row in rows if row.get('content_id'))
    if channels:
        states = favorite_sync.reconcile(channels, rows)
        for channel in channels:
            content_id = channel.get('content_id') or ''
            if not content_id or content_id not in states:
                continue
            if states[content_id]:
                saved[content_id] = {'content_id': content_id, 'name': channel.get('name'),
                                     'poster': channel.get('logo')}
            else:
                saved.pop(content_id, None)
    return saved


def favourite_context(channel, position, saved):
    if channel_favourite_id(channel, saved):
        return [('Remove from favourites', 'RunPlugin(%s)' % url_for(
            action='fav_remove_id', id=channel_favourite_id(channel, saved)))]
    return [('Add to favourites', 'RunPlugin(%s)' % url_for(action='fav_add', i=position))]


def add_channel_play(position, channels, label=None, saved=None):
    try:
        channel = channels[position]
    except (NuvioError, IndexError, TypeError):
        return
    saved = favourite_map(channels) if saved is None else saved
    text = label or channel.get('name') or 'Channel'
    logo = channel.get('logo') or ''
    if channel_favourite_id(channel, saved):
        text = '\u2605 ' + text
    add_play(text, {'action': 'play_channel', 'i': position},
             art={'thumb': logo, 'icon': logo},
             info={'title': text, 'plot': channel.get('group') or ''},
             context=favourite_context(channel, position, saved))


def show_groups():
    if not signed_in() and not nuvio.setting('m3u_url'):
        finish_setup('Sign in to your account, or add your live TV playlist link in Settings first.')
        return
    progress = xbmcgui.DialogProgressBG()
    progress.create('RoosterTV', 'Loading IPTV channels…')
    try:
        channels = live_channels()
    finally:
        progress.close()
    if not channels:
        note_folder('No channels found. Check your IPTV source.')
        add_folder('Retry', {'action': 'groups'})
    groups = {}
    for position, channel in enumerate(channels):
        name = channel.get('group') or 'No group'
        groups.setdefault(name, []).append(position)
    for name in sorted(groups, key=lambda text: text.lower()):
        add_folder('%s (%d)' % (name, len(groups[name])),
                   {'action': 'channels', 'group': name})
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def show_channels(group):
    channels = live_channels()
    saved = favourite_map(channels)
    shown = 0
    for position, channel in enumerate(channels):
        name = channel.get('group') or 'No group'
        if name == group:
            add_channel_play(position, channels, saved=saved)
            shown += 1
    if not shown:
        note_folder('This group is empty now.')
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def show_sports():
    if not signed_in() and not nuvio.setting('m3u_url'):
        finish_setup('Sign in to your account, or add your live TV playlist link in Settings first.')
        return
    try:
        rows = sports.events()
    except NuvioError as error:
        note_folder(str(error))
        finish()
        return
    if not rows:
        note_folder('No games on now or soon.')
        finish()
        return
    for event in rows:
        add_folder(sports.event_label(event),
                   {'action': 'sports_game', 'id': event.get('id') or '',
                    'league': event.get('league_id') or ''},
                   art={'thumb': event.get('thumb') or ''},
                   info={'title': event.get('title') or '', 'plot': sports.event_plot(event)})
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def show_sports_game(event_id, league_id):
    if not signed_in() and not nuvio.setting('m3u_url'):
        finish_setup('Sign in to your account, or add your live TV playlist link in Settings first.')
        return
    try:
        event = sports.find_event(event_id, league_id)
        channels = live_channels()
    except NuvioError as error:
        note_folder(str(error))
        finish()
        return
    shown = 0
    for channel, _score in sports.match_channels(event, channels):
        sid = (channel.get('content_id') or channel.get('stream_id')
               or nuvio.stream_id(channel.get('url') or '') or channel.get('tvg_id') or '')
        if not sid:
            continue
        name = channel.get('name') or 'Channel'
        logo = channel.get('logo') or ''
        add_play(name, {'action': 'play_channel_id', 'id': sid},
                 art={'thumb': logo, 'icon': logo},
                 info={'title': name, 'plot': sports.event_plot(event)})
        shown += 1
    if not shown:
        note_folder('No channel in your playlist matches this game.')
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def find_channel():
    if not signed_in() and not nuvio.setting('m3u_url'):
        finish_setup('Sign in to your account, or add your live TV playlist link in Settings first.')
        return
    query = xbmcgui.Dialog().input('Find a channel')
    if not query:
        finish()
        return
    needle = query.lower()
    channels = live_channels()
    saved = favourite_map(channels)
    shown = 0
    for position, channel in enumerate(channels):
        if needle in (channel.get('name') or '').lower():
            add_channel_play(position, channels, saved=saved)
            shown += 1
            if shown >= 300:
                break
    if not shown:
        note_folder('No channel matches "%s".' % query)
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def play_channel_entry(channel):
    try:
        url = account.live_url(channel) if channel.get('source_id') else (channel.get('url') or '')
    except NuvioError as error:
        fail(str(error))
        return
    if not url:
        fail('This channel has no stream link.')
        return
    resolve(url, channel.get('name') or 'Channel',
            art=channel.get('logo') or '', live=True)


def play_channel(index):
    try:
        channels = live_channels()
        channel = channels[int(index)]
    except (NuvioError, TypeError, ValueError, IndexError):
        fail('This channel is not in your playlist any more.')
        return
    play_channel_entry(channel)


def play_channel_id(sid):
    channels = live_channels()
    position = nuvio.channel_index(channels).get(sid)
    if position is None:
        fail('This channel is not in your playlist.')
        return
    play_channel_entry(channels[position])


# ------------------------------------------------------- favourites and progress

def show_favourites():
    backend = nuvio.Backend()
    if not backend.ready():
        finish_setup('Sign in with code first.')
        return
    try:
        rows = backend.favourites()
    except NuvioError:
        rows = []
    channels = []
    if signed_in() or nuvio.setting('m3u_url'):
        try:
            channels = live_channels()
        except NuvioError:
            channels = []
    profile_favorites = favorite_sync.reconcile(channels, rows) if channels else {}
    known = {row.get('content_id') for row in rows}
    rows = [row for row in rows if profile_favorites.get(row.get('content_id')) is not False]
    rows.extend({'content_id': channel.get('content_id'), 'name': channel.get('name'),
                 'poster': channel.get('logo')}
                for channel in channels
                if profile_favorites.get(channel.get('content_id')) is True
                and channel.get('content_id') not in known)
    index = nuvio.channel_index(channels)
    names = {}
    for position, channel in enumerate(channels):
        name = (channel.get('name') or '').strip().lower()
        if name and name not in names:
            names[name] = position
    shown = 0
    for row in rows:
        content_id = row.get('content_id') or ''
        if ':live:' not in content_id:
            continue
        key = content_id.rsplit(':live:', 1)[-1]
        label = row.get('name') or key
        poster = row.get('poster') or ''
        art = {'thumb': poster, 'icon': poster}
        context = [('Remove from favourites', 'RunPlugin(%s)' % url_for(
            action='fav_remove_id', id=content_id))]
        position = index.get(key)
        if position is None:
            position = names.get((row.get('name') or '').strip().lower())
        if position is None:
            add_play(label, {'action': 'play_channel_id', 'id': key}, art=art,
                     info={'title': label}, context=context)
        else:
            add_play(label, {'action': 'play_channel', 'i': position}, art=art,
                     info={'title': label}, context=context)
        shown += 1
    if not shown:
        note_folder('No favourite channels yet.')
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def read_titles():
    data = nuvio._read_json(nuvio.profile_path('titles.json'))
    return data if isinstance(data, dict) else {}


def remember_title(content_id, label):
    name = (label or '').strip()
    if name.startswith('[') and '] ' in name:
        name = name.split('] ', 1)[1].strip()
    if not content_id or not name:
        return
    data = read_titles()
    data[content_id] = name
    if len(data) > 200:
        for key in list(data)[:len(data) - 200]:
            data.pop(key, None)
    nuvio._write_json(nuvio.profile_path('titles.json'), data)


def show_continue():
    backend = nuvio.Backend()
    if not backend.ready():
        finish_setup('Sign in with code first.')
        return
    progress = backend.watch_progress()
    library = {}
    try:
        library = backend.library_index()
    except NuvioError:
        library = {}
    titles = read_titles()
    shown = 0
    for row in progress:
        position = _int(row.get('position'))
        duration = _int(row.get('duration'))
        if duration and position and position >= duration * 0.95:
            continue
        content_id = row.get('content_id') or ''
        if not content_id:
            continue
        meta = library.get(content_id) or {}
        title = meta.get('name') or titles.get(content_id) or content_id
        label = title
        season = row.get('season')
        episode = row.get('episode')
        if season is not None and episode is not None:
            label = '%s S%sE%s' % (label, season, episode)
        percent = int(100 * position / duration) if duration and position else 0
        if percent:
            label = '[%d%%] %s' % (percent, label)
        poster = meta.get('poster') or ''
        art = {'thumb': poster, 'icon': poster}
        add_play(label, {
            'action': 'play',
            'id': content_id,
            'type': row.get('content_type') or 'movie',
            'label': label,
            'title': title,
            'position': position,
            'duration': duration,
            'season': season,
            'episode': episode,
        }, art=art, info={'title': label})
        shown += 1
    if not shown:
        note_folder('Nothing to continue yet.')
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


# ------------------------------------------------------------------ VOD

def add_meta(meta, media_type, source_id=''):
    if not isinstance(meta, dict):
        return
    ident = meta.get('id') or ''
    if not ident:
        return
    name = meta.get('name') or ident
    poster = meta.get('poster') or ''
    art = {'poster': poster, 'thumb': poster, 'icon': poster,
           'fanart': meta.get('background') or ''}
    info = {
        'title': name,
        'plot': meta.get('description') or '',
        'mediatype': 'movie' if media_type == 'movie' else 'tvshow',
    }
    year = (meta.get('releaseInfo') or '')[:4]
    if year.isdigit():
        info['year'] = int(year)
    ids = meta.get('ids') if isinstance(meta.get('ids'), dict) else {}
    imdb = meta.get('imdb_id') or meta.get('imdbId') or ids.get('imdb') or ''
    tmdb_id = meta.get('tmdb_id') or meta.get('tmdbId') or ids.get('tmdb') or ''
    params = {'action': 'play', 'id': ident, 'type': media_type, 'label': name,
              'source': source_id}
    if year.isdigit():
        params['year'] = year
    if imdb:
        params['imdb'] = imdb
    if tmdb_id:
        params['tmdb'] = tmdb_id
    context = None
    if signed_in():
        shared = {'id': ident, 'type': media_type, 'label': name,
                  'year': year if year.isdigit() else '', 'poster': poster,
                  'background': meta.get('background') or ''}
        if imdb:
            shared['imdb'] = imdb
        if tmdb_id:
            shared['tmdb'] = tmdb_id
        context = [('Add to library', 'RunPlugin(%s)' % url_for(action='lib_add', **shared)),
                   ('Remove from library', 'RunPlugin(%s)' % url_for(action='lib_remove', **shared))]
    add_play(name, params, art=art, info=info, context=context)


def source_label(source):
    name = source.get('name') or 'Source'
    kind = {'xtream': 'Xtream', 'm3u': 'M3U', 'vodstack': 'VODStack'}.get(source.get('type') or '', '')
    if kind and kind.lower() not in name.lower():
        return '%s (%s)' % (name, kind)
    return name


def show_catalogs(media_type):
    if signed_in():
        try:
            sources = account.vod_sources()
        except NuvioError as error:
            note_folder(str(error))
            finish()
            return
        if not sources:
            note_folder('Your account has no movie or show source. '
                        'Add an Xtream or VODStack source in the RoosterTV app.')
            finish()
            return
        if len(sources) == 1:
            show_vod_source(media_type, sources[0].get('id') or '')
            return
        for source in sources:
            add_folder(source_label(source),
                       {'action': 'vod_source', 'type': media_type,
                        'source': source.get('id') or ''})
        xbmcplugin.setContent(HANDLE, 'videos')
        finish()
        return
    if nuvio.addon_url():
        vod = nuvio.Vod()
        catalogs = [row for row in vod.catalogs() if row.get('type') == media_type]
        for catalog in catalogs:
            add_folder(catalog.get('name') or catalog.get('id'),
                       {'action': 'list', 'type': media_type, 'catalog': catalog.get('id')})
        if not catalogs:
            note_folder('This add-on link has no %s rows.'
                        % ('movie' if media_type == 'movie' else 'series'))
        xbmcplugin.setContent(HANDLE, 'movies' if media_type == 'movie' else 'tvshows')
        finish()
        return
    finish_setup('Sign in to your account first, or add a VODStack addon link in Settings.')


def show_vod_source(media_type, source_id):
    try:
        source = account.vod_source(source_id)
    except NuvioError:
        source = None
    if not source:
        note_folder('This source is not in your account any more.')
        finish()
        return
    if source.get('type') == 'vodstack':
        try:
            vod = nuvio.Vod(source.get('url'))
            catalogs = [row for row in vod.catalogs() if row.get('type') == media_type]
        except NuvioError as error:
            note_folder(str(error))
            finish()
            return
        for catalog in catalogs:
            add_folder(catalog.get('name') or catalog.get('id'),
                       {'action': 'list', 'type': media_type, 'catalog': catalog.get('id'),
                        'source': source.get('id') or ''})
        if not catalogs:
            note_folder('This add-on has no %s rows.'
                        % ('movie' if media_type == 'movie' else 'series'))
        xbmcplugin.setContent(HANDLE, 'movies' if media_type == 'movie' else 'tvshows')
        finish()
        return
    show_account_categories(media_type, source)


def show_list(media_type, catalog_id, skip, source_id=''):
    url = ''
    if source_id:
        source = account.vod_source(source_id)
        url = source.get('url') if source else ''
        if not url:
            note_folder('This source is not in your account any more.')
            finish()
            return
    if not url and not nuvio.setting('addon_url'):
        finish_setup('Add your VODStack addon link in Settings first.')
        return
    vod = nuvio.Vod(url or None)
    metas = vod.catalog(media_type, catalog_id, skip)
    for meta in metas:
        add_meta(meta, media_type, source_id)
    if len(metas) >= nuvio.PAGE:
        add_folder('Next page', {'action': 'list', 'type': media_type,
                                 'catalog': catalog_id, 'skip': skip + len(metas),
                                 'source': source_id})
    if not metas and not skip:
        note_folder('This row is empty.')
    xbmcplugin.setContent(HANDLE, 'movies' if media_type == 'movie' else 'tvshows')
    finish()


def show_account_categories(media_type, source):
    groups = account.categories(media_type, source=source)
    if not groups:
        show_account_list(media_type, '')
        return
    for ident, name in groups:
        add_folder(name, {'action': 'account_list', 'type': media_type, 'category': ident,
                          'source': source.get('id') or ''})
    if not groups:
        note_folder('Your account has no %s list.'
                    % ('movie' if media_type == 'movie' else 'series'))
    xbmcplugin.setContent(HANDLE, 'movies' if media_type == 'movie' else 'tvshows')
    finish()


def show_account_list(media_type, category_id, source_id=''):
    try:
        service = account.Account()
        source = service.source_by_id(source_id) if source_id else service.source('vod')
    except NuvioError:
        source = None
    rows = account.items(media_type, category_id, source=source) if source else []
    for row in rows:
        name = row.get('name') or 'Title'
        poster = row.get('poster') or ''
        art = {'poster': poster, 'thumb': poster, 'icon': poster}
        info = {'title': name, 'mediatype': 'movie' if media_type == 'movie' else 'tvshow'}
        year = (row.get('year') or '')[:4]
        if year.isdigit():
            info['year'] = int(year)
        if media_type == 'movie':
            add_play(name, {'action': 'account_play', 'kind': 'movie',
                            'id': row.get('id'), 'ext': row.get('ext') or 'mp4',
                            'source': source.get('id') or '', 'label': name, 'year': year},
                     art=art, info=info)
        else:
            add_folder(name, {'action': 'account_series', 'id': row.get('id'),
                              'source': source.get('id') or '', 'title': name, 'year': year},
                       art=art, info=info)
    if not rows:
        note_folder('This row is empty.')
    xbmcplugin.setContent(HANDLE, 'movies' if media_type == 'movie' else 'tvshows')
    finish()


def show_account_series(series_id, source_id='', title='', year=''):
    try:
        service = account.Account()
        source = service.source_by_id(source_id) if source_id else service.source('vod')
    except NuvioError:
        source = None
    rows = account.episodes(series_id, source=source) if source else []
    for row in rows:
        label = 'S%02dE%02d - %s' % (row.get('season') or 0, row.get('episode') or 0,
                                     row.get('title') or 'Episode')
        poster = row.get('poster') or ''
        add_play(label, {'action': 'account_play', 'kind': 'series',
                         'id': row.get('id'), 'ext': row.get('ext') or 'mp4',
                         'source': source.get('id') or '', 'label': label, 'series_id': series_id,
                         'title': title, 'year': year, 'season': row.get('season'), 'episode': row.get('episode')},
                 art={'thumb': poster, 'icon': poster},
                 info={'title': label, 'plot': row.get('plot') or '',
                       'season': row.get('season'), 'episode': row.get('episode')})
    if not rows:
        note_folder('This show has no episodes.')
    xbmcplugin.setContent(HANDLE, 'episodes')
    finish()


def play_account(kind, ident, ext, label, source_id='', metadata=None):
    try:
        service = account.Account()
        source = service.source_by_id(source_id) if source_id else service.source('vod')
        if not source or source.get('enabled') is False or source.get('importVod') is False:
            raise NuvioError('Your account has no enabled on demand source.')
        if source.get('type') == 'm3u':
            url = account.m3u_url(source, ident, service)
        else:
            url = service.stream_url(source.get('id') or '', kind, ident, ext)
        if not url:
            raise NuvioError('This title is not in the saved playlist. Update the Kodi library again.')
    except NuvioError as error:
        fail(str(error))
        return
    metadata = metadata or {}
    parent = metadata.get('series_id') if kind == 'series' else ident
    title = metadata.get('title') if kind == 'series' else label
    season, episode = metadata.get('season'), metadata.get('episode')
    content_id = ''
    if parent and title and (kind == 'movie' or (str(season).isdigit() and str(episode).isdigit())):
        content_id = tmdb.resolve('%s:%s' % (source.get('id') or '', parent),
                                  account._show_name(title), metadata.get('year') or '', kind, exact=True)
    if content_id:
        remember_title(content_id, title)
    progress = {'content_id': content_id, 'content_type': kind,
                'season': int(season) if kind == 'series' else None,
                'episode': int(episode) if kind == 'series' else None} if content_id else None
    resolve(url, label or 'Stream', progress=progress)


def search_vod():
    if signed_in():
        try:
            sources = [row for row in account.vod_sources()
                       if row.get('type') == 'vodstack']
        except NuvioError as error:
            note_folder(str(error))
            finish()
            return
        if not sources:
            note_folder('Your account has no VODStack add-on. '
                        'Add one in the RoosterTV app.')
            finish()
            return
    else:
        if not nuvio.setting('addon_url'):
            finish_setup('Sign in to your account first, or add a VODStack addon link in Settings.')
            return
        sources = [{'id': '', 'name': 'VODStack', 'url': nuvio.setting('addon_url')}]
    query = xbmcgui.Dialog().input('Search movies and series')
    if not query:
        finish()
        return
    seen = set()
    found = 0
    last_error = None
    for source in sources:
        try:
            vod = nuvio.Vod(source.get('url'))
            rows = []
            for media_type in ('movie', 'series'):
                rows.extend((media_type, meta) for meta in vod.search(media_type, query))
        except NuvioError as error:
            last_error = error
            continue
        for media_type, meta in rows:
            ident = meta.get('id') if isinstance(meta, dict) else ''
            key = (media_type, ident)
            if not ident or key in seen:
                continue
            seen.add(key)
            add_meta(meta, media_type, source.get('id') or '')
            found += 1
    if not found:
        note_folder(str(last_error) if last_error else 'Nothing found for "%s".' % query)
    finish()


def update_library():
    if not signed_in() and not nuvio.addon_url():
        finish_setup('Sign in to your account, or add your VODStack addon link in Settings first.')
        return
    result = library.sync()
    if result is None:
        note('Library update stopped.')
        finish()
        return
    movies, shows, skipped = result
    message = 'Added %d movies and %d shows.' % (movies, shows)
    if skipped:
        message += ' %d shows have no episode list.' % skipped
    note(message + ' Kodi scans now.')
    show_root()


# ----------------------------------------------------------------- playback

def playlist_vod_streams(media_type, content_id, title, season, episode):
    if not content_id or not title or title == content_id:
        return []
    if media_type == 'series' and (season is None or episode is None):
        return []
    service = account.Account()
    try:
        sources = service.sources()
    except NuvioError:
        return []
    matches = []
    for source in sources:
        if source.get('enabled') is False or source.get('importVod') is False:
            continue
        source_id = source.get('id') or ''
        try:
            rows = account.items(media_type, account=service, source=source)
            for row in rows:
                name = account._show_name(row.get('name') or '')
                if name.casefold() != title.casefold():
                    continue
                parent = row.get('id') or ''
                if tmdb.resolve('%s:%s' % (source_id, parent), name,
                                row.get('year') or '', media_type, exact=True) != content_id:
                    continue
                parts = [row] if media_type == 'movie' else [
                    part for part in account.episodes(parent, account=service, source=source)
                    if (part.get('season'), part.get('episode')) == (season, episode)
                ]
                for part in parts:
                    ident = part.get('id') or ''
                    if source.get('type') == 'm3u':
                        url = account.m3u_url(source, ident, service)
                    else:
                        url = service.stream_url(source_id, media_type, ident, part.get('ext') or 'mp4')
                    if url:
                        matches.append({'url': url, 'name': source.get('name') or 'Playlist',
                                        'title': '%s · %s' % (source.get('name') or 'Playlist', row['name'])})
        except NuvioError:
            continue
    return matches


def play_vod_stream(media_type, ident, label, season=None, episode=None,
                    resume=0, duration=0, progress_id='', source_id=''):
    url = ''
    if source_id:
        source = account.vod_source(source_id)
        url = source.get('url') if source else ''
        if not url:
            fail('This add-on is not in your account any more.')
            return
    vod = nuvio.Vod(url or None)
    url = vod.stream(media_type, ident, season, episode)
    if not url:
        fail('No stream found for this title.')
        return
    device = xbmc.getLanguage(xbmc.ISO_639_1).lower().split('-')[0]
    aliases = {'eng': 'en', 'fra': 'fr', 'fre': 'fr', 'spa': 'es',
               'deu': 'de', 'ger': 'de', 'ita': 'it', 'pol': 'pl', 'por': 'pt'}

    def language(stream):
        code = str(stream.get('audioLanguage') or '').lower().split('-')[0]
        return aliases.get(code, code)

    streams.sort(key=lambda stream: not (device and language(stream) == device))
    pick = 0
    if len(streams) > 1 or not device or language(streams[0]) != device:
        options = []
        for stream in streams:
            title = stream.get('title') or stream.get('name') or label
            audio = language(stream)
            options.append('%s · %s' % (title, '%s audio' % audio.upper() if audio else 'Audio language unknown'))
        pick = xbmcgui.Dialog().select('Choose a source', options)
        if pick < 0:
            xbmcplugin.setResolvedUrl(HANDLE, False, xbmcgui.ListItem())
            return
    url = streams[pick]['url']
    progress = {
        'content_id': progress_id or ident,
        'content_type': media_type,
        'season': season,
        'episode': episode,
    }
    resolve(url, label, resume=resume, duration=duration, progress=progress)


def play_item(params):
    content_id = params.get('id') or ''
    label = params.get('label') or content_id
    if not content_id:
        fail('This item has no id.')
        return
    if ':live:' in content_id:
        play_channel_id(content_id.rsplit(':live:', 1)[-1])
        return
    title = params.get('title') or label
    remember_title(content_id, title)
    media_type = params.get('type') or 'movie'
    if media_type not in ('movie', 'series'):
        media_type = 'movie'
    progress_id = tmdb.resolve(content_id, title, params.get('year') or '', media_type,
                               params.get('imdb') or '', params.get('tmdb') or '')
    play_vod_stream(media_type, content_id, label,
                    _int_or_none(params.get('season')),
                    _int_or_none(params.get('episode')),
                    _int(params.get('position')),
                    _int(params.get('duration')),
                    progress_id, params.get('source') or '')


# -------------------------------------------------------------------- root

def code_login():
    try:
        login.sign_in()
    except NuvioError as error:
        note(str(error))
        return
    if not signed_in():
        note('The sign-in finished, but the session did not save. Try again.')
        return
    note('Signed in to your account.')
    show_root()


def show_home_shortcuts():
    icon = ADDON.getAddonInfo('icon')
    wanted = [
        ('RoosterTV Continue Watching', url_for(action='continue')),
        ('RoosterTV Sports', url_for(action='sports')),
    ]
    existing = set()
    try:
        answer = json.loads(xbmc.executeJSONRPC(json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'method': 'Favourites.GetFavourites',
            'params': {'type': 'media'},
        })))
        for row in (answer.get('result') or {}).get('favourites') or []:
            if row.get('path'):
                existing.add(row['path'])
    except Exception:
        pass
    added = 0
    for title, path in wanted:
        if path in existing:
            continue
        try:
            answer = json.loads(xbmc.executeJSONRPC(json.dumps({
                'jsonrpc': '2.0', 'id': 2, 'method': 'Favourites.AddFavourite',
                'params': {'title': title, 'type': 'media', 'path': path, 'thumbnail': icon},
            })))
            if 'error' not in answer:
                added += 1
        except Exception:
            pass
    if added:
        note('Added %d Kodi favourites.' % added)
    elif existing:
        note('The Kodi favourites are already there.')
    else:
        note('Kodi did not add the favourites.')
    xbmcgui.Dialog().ok('Home shortcuts',
                        'Use a skin with a custom main menu.',
                        'Choose Add-on > Video add-ons > RoosterTV,',
                        'or choose Favourites. Pick Continue Watching or Sports.')
    show_root()


def show_local(edit=False):
    import re
    backend = nuvio.Backend()
    if not backend.ready():
        finish_setup('Sign in to RoosterTV to open Local.')
        return
    profile = str(backend.profile)
    if not re.fullmatch('[1-9][0-9]{0,9}', profile) or int(profile) > 2147483647:
        note_folder('Select a profile in Settings.')
        finish()
        return
    url = 'https://webapp.roostertv.app/api/local-channels?profile=' + profile
    headers = {'Authorization': 'Bearer ' + backend.token()}
    if edit:
        zip_code = xbmcgui.Dialog().input('Save ZIP for this profile', type=xbmcgui.INPUT_NUMERIC)
        if zip_code:
            if not re.fullmatch('[0-9]{5}', zip_code):
                note('Enter a five-digit ZIP.')
            else:
                import urllib.request
                headers['Content-Type'] = 'application/json'
                headers['User-Agent'] = nuvio.user_agent()
                request = urllib.request.Request(url, data=json.dumps({'zip': zip_code}).encode(),
                                                 headers=headers, method='PUT')
                try:
                    with urllib.request.urlopen(request, timeout=25) as response:
                        data = json.load(response)
                    if not data.get('saved'):
                        note('The ZIP was not saved. Please retry.')
                except (OSError, ValueError):
                    note('Could not update the ZIP.')
    market = nuvio.fetch(url, headers=headers)
    add_folder('Edit ZIP · ' + (market.get('zip') or 'Not set'), {'action': 'local_edit'})
    if market.get('stations'):
        channels = live_channels()
        available = []
        for index, channel in enumerate(channels):
            text = ((channel.get('name') or '') + ' ' + (channel.get('tvg_id') or '')).upper()
            available.append((index, channel, text, set(re.findall('[A-Z0-9]+', text))))
        for station in market['stations']:
            call = station.get('callsign', '').upper().split('-')[0]
            city = station.get('location', '').split(',')[0].upper()
            network = station.get('network', '').upper()
            label = '{}  {} · {}'.format(station.get('channel', ''), network, call)
            found = False
            for index, channel, text, words in available:
                exact = len(call) >= 3 and call in words
                affiliate = network in words or (' ' in network and network in text)
                if not (exact or (affiliate and city and len(city) > 2 and city in text)):
                    continue
                found = True
                logo = channel.get('logo') or ''
                add_play(label + '  |  ' + channel.get('name', ''), {'action': 'play_channel', 'i': index},
                         art={'thumb': logo, 'icon': logo})
            if not found:
                note_folder(label + '  |  No matching feed')
    else:
        note_folder('No starred local channels · Star channels on the account dashboard')
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def send_feedback():
    dialog = xbmcgui.Dialog()
    choices = ['Bug', 'Suggestion']
    index = dialog.select('Suggestions & Bugs', choices)
    if index < 0:
        return
    text = dialog.input('Private report (8–2000 characters, no credentials or links)').strip()
    if not text:
        return
    if not 8 <= len(text) <= 2000:
        note('Please enter 8 to 2000 characters.')
        return
    if not dialog.yesno('RoosterTV', 'Queue this private GitHub issue for hourly delivery?'):
        return
    try:
        token = nuvio.Backend().token()
        nuvio.fetch('https://api.roostertv.app/api/feedback',
                    headers={'Authorization': 'Bearer ' + token},
                    data={'platform': 'Kodi', 'message': text, 'kind': choices[index]})
        note('Queued for hourly delivery.')
    except NuvioError:
        note('Could not send. Check your sign-in and remove private details.')


def play_opening():
    """Play only on entry to the add-on, never for a widget or an active stream."""
    try:
        if nuvio.setting('skip_opening') == 'true' or not xbmc.getCondVisibility('Window.IsActive(videos)'):
            return
        player = xbmc.Player()
        if player.isPlaying():
            return
        window = xbmcgui.Window(10000)
        key = 'plugin.video.roostertv.opening'
        now = time.monotonic()
        previous = float(window.getProperty(key) or 0)
        if previous and 0 <= now - previous < 30:
            return
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rooster-tv-opening.mp4')
        path = os.path.normpath(path)
        if not os.path.isfile(path):
            return
        window.setProperty(key, str(now))
        item = xbmcgui.ListItem(label='RoosterTV', path=path)
        item.setContentLookup(False)
        item.setMimeType('video/mp4')
        # Let Kodi finish the silent clip while show_root loads the directory.
        player.play(path, item, windowed=False)
    except Exception as exc:
        xbmc.log('RoosterTV opening unavailable: %s' % exc, xbmc.LOGDEBUG)


def has_media_source():
    if nuvio.setting('m3u_url') or nuvio.setting('addon_url'):
        return True
    if not signed_in():
        return False
    playlists = account.Account().sources(refresh=True)
    if any(p.get('enabled') is not False and
           (p.get('importLive') is not False or p.get('importVod') is not False)
           for p in playlists):
        return True
    return bool(nuvio.addon_url())


def show_sources(unavailable=False):
    linked = signed_in()
    xbmcplugin.setPluginCategory(HANDLE, 'Add a source')
    if unavailable:
        note_folder('Could not check account sources. Check the connection or sign in again.')
    if linked:
        add_folder('Add IPTV playlist to account (M3U)', {'action': 'add_m3u'})
        add_folder('Add IPTV provider to account (Xtream)', {'action': 'add_xtream'})
    add_folder('Add a local IPTV playlist', {'action': 'local_m3u'})
    add_folder('Add a local VODStack add-on', {'action': 'local_vod'})
    add_folder('Sign in with code', {'action': 'codelogin'})
    if signed_in():
        add_folder('Account', {'action': 'account'})
    add_folder('Settings', {'action': 'settings'})
    add_folder('Check for Updates', {'action': 'updates'})
    add_folder('About Me', {'action': 'about'})
    if linked:
        add_folder('Check account sources again', {'action': 'root'})
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def add_source(action):
    dialog = xbmcgui.Dialog()
    if action in ('local_m3u', 'local_vod'):
        key = 'm3u_url' if action == 'local_m3u' else 'addon_url'
        link = dialog.input('M3U playlist URL' if key == 'm3u_url' else 'VODStack manifest URL').strip()
        if link:
            if link.lower().startswith(('https://', 'http://')):
                ADDON.setSettingString(key, link)
            else:
                note('Enter an HTTP or HTTPS address.')
        return show_root()
    if not signed_in():
        return show_sources()
    name = dialog.input('Playlist name').strip()
    if not name:
        return show_sources()
    if action == 'add_m3u':
        data = {'name': name, 'type': 'm3u', 'url': dialog.input('M3U playlist URL').strip()}
    else:
        server = dialog.input('Xtream server URL').strip()
        if not server:
            return show_sources()
        username = dialog.input('Xtream username').strip()
        if not username:
            return show_sources()
        password = dialog.input('Xtream password', option=xbmcgui.ALPHANUM_HIDE_INPUT)
        data = {'name': name, 'type': 'xtream', 'server': server,
                'username': username, 'password': password}
    if not all(data.values()):
        return show_sources()
    try:
        progress = xbmcgui.DialogProgress()
        progress.create('RoosterTV', 'Saving your IPTV source…')
        try:
            account.Account().add_playlist(data)
        finally:
            progress.close()
    except NuvioError:
        note('Playlist could not be saved. Check the details and try again.')
        return show_sources()
    show_root()


def show_root():
    try:
        if not has_media_source():
            return show_sources()
    except NuvioError:
        return show_sources(unavailable=True)
    add_folder('Content & Discovery', {'action': 'sources'})
    add_folder('Local', {'action': 'local'})
    if signed_in():
        add_folder('Account', {'action': 'account'})
    add_folder('Settings', {'action': 'settings'})
    add_folder('Check for Updates', {'action': 'updates'})
    add_folder('About Me', {'action': 'about'})
    add_folder('Feedback', {'action': 'feedback'})
    add_folder('Sign in with code', {'action': 'codelogin'})
    add_folder('Continue watching', {'action': 'continue'})
    add_folder('Favourite channels', {'action': 'favourites'})
    add_folder('Live TV', {'action': 'groups'})
    add_folder('Sports', {'action': 'sports'})
    add_folder('Home shortcuts', {'action': 'shortcuts'})
    add_folder('Find a channel', {'action': 'find'})
    add_folder('Movies', {'action': 'catalogs', 'type': 'movie'})
    add_folder('Series', {'action': 'catalogs', 'type': 'series'})
    add_folder('Search movies and series', {'action': 'search'})
    add_folder('Update Kodi library', {'action': 'library'})
    xbmcplugin.setContent(HANDLE, 'videos')
    finish()


def library_change(params, remove=False):
    backend = nuvio.Backend()
    if not backend.ready():
        note('Add your account in Settings first.')
        return
    media_type = params.get('type') or 'movie'
    if media_type not in ('movie', 'series'):
        media_type = 'movie'
    label = params.get('label') or params.get('id') or 'Title'
    content_id = tmdb.resolve(params.get('id') or '', label, params.get('year') or '',
                              media_type, params.get('imdb') or '', params.get('tmdb') or '')
    if not content_id:
        note('No TMDB match for this title. Add the key in the web Integrations tab first.')
        return
    if remove:
        backend.remove_from_library(content_id, media_type)
        note('Removed from your library.')
    else:
        backend.add_to_library(content_id, media_type, label,
                               params.get('poster') or '', params.get('background') or '',
                               params.get('year') or '')
        note('Added to your library.')


def toggle_favourite(index=None, content_id=''):
    backend = nuvio.Backend()
    if not backend.ready():
        note('Add your account in Settings first.')
        return
    if content_id:
        try:
            channels = live_channels()
        except NuvioError:
            channels = []
        channel = next((row for row in channels if favourite_key(row) == content_id), None)
        queued = channel is not None and favorite_sync.enqueue(channels, channel, False)
        try:
            backend.remove_favourite(content_id)
        except NuvioError:
            if not queued:
                raise
        note('Removed from favourites.')
        xbmc.executebuiltin('Container.Refresh')
        return
    try:
        channel = live_channels()[int(index)]
    except (NuvioError, TypeError, ValueError, IndexError):
        note('This channel is not in your playlist any more.')
        return
    key = favourite_key(channel)
    if not key:
        note('Cannot add this channel to favourites.')
        return
    queued = favorite_sync.enqueue(channels, channel, True)
    try:
        backend.add_favourite(key, channel.get('name') or 'Channel', channel.get('logo') or '')
    except NuvioError:
        if not queued:
            raise
    note('Added to favourites.')
    xbmc.executebuiltin('Container.Refresh')


def send_feedback():
    dialog = xbmcgui.Dialog()
    choices = ['Bug', 'Suggestion']
    index = dialog.select('Suggestions & Bugs', choices)
    if index < 0:
        return
    text = dialog.input('Private report (8–2000 characters, no credentials or links)').strip()
    if not text:
        return
    if not 8 <= len(text) <= 2000:
        note('Please enter 8 to 2000 characters.')
        return
    if not dialog.yesno('RoosterTV', 'Queue this private GitHub issue for hourly delivery?'):
        return
    try:
        token = nuvio.Backend().token()
        nuvio.fetch('https://roostertv.nolanslab.cc/api/feedback',
                    headers={'Authorization': 'Bearer ' + token},
                    data={'platform': 'Kodi', 'message': text, 'kind': choices[index]})
        note('Queued for hourly delivery.')
    except NuvioError:
        note('Could not send. Check your sign-in and remove private details.')


def open_settings():
    ADDON.openSettings()
    xbmc.executebuiltin('Container.Refresh')


def play_opening():
    """Play only on entry to the add-on, never for a widget or an active stream."""
    try:
        if not xbmc.getCondVisibility('Window.IsActive(videos)'):
            return
        player = xbmc.Player()
        if player.isPlaying():
            return
        window = xbmcgui.Window(10000)
        key = 'plugin.video.roostertv.opening'
        now = time.monotonic()
        previous = float(window.getProperty(key) or 0)
        if previous and 0 <= now - previous < 30:
            return
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'rooster-tv-opening.mp4')
        path = os.path.normpath(path)
        if not os.path.isfile(path):
            return
        window.setProperty(key, str(now))
        item = xbmcgui.ListItem(label='RoosterTV', path=path)
        item.setContentLookup(False)
        item.setMimeType('video/mp4')
        player.play(path, item, windowed=False)
        # Bound the startup wait and never stop a channel selected during playback.
        monitor = xbmc.Monitor()
        started = False
        while time.monotonic() - now < 6 and not monitor.waitForAbort(0.1):
            if player.isPlayingVideo():
                if player.getPlayingFile() != path:
                    return
                started = True
            elif started or time.monotonic() - now > 2:
                return
        if started and player.isPlayingVideo() and player.getPlayingFile() == path:
            player.stop()
    except Exception as exc:
        xbmc.log('RoosterTV opening unavailable: %s' % exc, xbmc.LOGDEBUG)


def run():
    params = {}
    if len(sys.argv) > 2 and sys.argv[2]:
        params = dict(urllib.parse.parse_qsl(sys.argv[2][1:]))
    action = params.get('action') or 'root'
    playback_actions = ('play', 'account_play', 'play_channel', 'play_channel_id')
    notify_actions = ('fav_add', 'fav_remove_id', 'lib_add', 'lib_remove', 'codelogin')
    try:
        if action == 'root':
            if not params:
                play_opening()
            show_root()
        elif action == 'account':
            add_folder('Profile & Sync', {'action': 'sync'})
            finish()
        elif action in ('sync', 'profile', 'sync_now'):
            if action == 'sync_now':
                SettingsSync().sync()
                account.Account().sources(refresh=True)
                xbmcgui.Dialog().notification('RoosterTV', 'Profile, sources and Kodi preferences synced.')
            profile = profiles.Profile(nuvio.Backend())
            if action == 'profile':
                profile.edit()
            row = profile.row()
            icon = row.get('avatarUrl')
            if not icon and row.get('avatarId'):
                icon = next((a['url'] for a in profile.request('/avatars')['avatars'] if a['id'] == row['avatarId']), None)
            add_folder('Profile Settings · ' + row['name'], {'action': 'profile'}, art={'thumb': icon} if icon else {})
            add_folder('Sync now', {'action': 'sync_now'})
            finish()
        elif action == 'updates':
            latest = nuvio.fetch(profiles.SITE + '/downloads/kodi/info')['version'].lstrip('v')
            version = ADDON.getAddonInfo('version')
            if tuple(map(int, latest.split('.'))) > tuple(map(int, version.split('.'))):
                if xbmcgui.Dialog().yesno('RoosterTV ' + latest, 'Check for updates from installed Kodi repositories?'):
                    xbmc.executebuiltin('UpdateAddonRepos')
            else:
                xbmcgui.Dialog().ok('RoosterTV', 'You are using the latest version.')
            show_root()
        elif action == 'sources':
            show_sources()
        elif action in ('add_m3u', 'add_xtream', 'local_m3u', 'local_vod'):
            add_source(action)
        elif action in ('local', 'local_edit'):
            show_local(action == 'local_edit')
        elif action == 'groups':
            show_groups()
        elif action == 'channels':
            show_channels(params.get('group') or 'No group')
        elif action == 'sports':
            show_sports()
        elif action == 'sports_game':
            show_sports_game(params.get('id') or '', params.get('league') or '')
        elif action == 'shortcuts':
            show_home_shortcuts()
        elif action == 'find':
            find_channel()
        elif action == 'favourites':
            show_favourites()
        elif action == 'continue':
            show_continue()
        elif action == 'catalogs':
            show_catalogs(params.get('type') or 'movie')
        elif action == 'list':
            show_list(params.get('type') or 'movie',
                      params.get('catalog') or '', _int(params.get('skip')),
                      params.get('source') or '')
        elif action == 'vod_source':
            show_vod_source(params.get('type') or 'movie', params.get('source') or '')
        elif action == 'search':
            search_vod()
        elif action == 'library':
            update_library()
        elif action == 'account_list':
            show_account_list(params.get('type') or 'movie', params.get('category') or '',
                              params.get('source') or '')
        elif action == 'account_series':
            show_account_series(params.get('id') or '', params.get('source') or '',
                                params.get('title') or '', params.get('year') or '')
        elif action == 'account_play':
            play_account(params.get('kind') or 'movie', params.get('id') or '',
                         params.get('ext') or 'mp4', params.get('label') or '',
                         params.get('source') or '', params)
        elif action == 'play':
            play_item(params)
        elif action == 'play_channel':
            play_channel(params.get('i'))
        elif action == 'play_channel_id':
            play_channel_id(params.get('id') or '')
        elif action == 'fav_add':
            toggle_favourite(params.get('i'))
        elif action == 'fav_remove_id':
            toggle_favourite(None, params.get('id') or '')
        elif action == 'lib_add':
            library_change(params)
        elif action == 'lib_remove':
            library_change(params, remove=True)
        elif action == 'codelogin':
            code_login()
        elif action == 'feedback':
            send_feedback()
        elif action == 'about':
            xbmcgui.Dialog().textviewer(
                'About Me | RoosterTV for Kodi',
                '[B]Special thanks to Nuvio[/B]\n'
                'NuvioMedia, Tapframe and the Nuvio contributors built the foundation for '
                'the RoosterTV family of apps. Explore their work at https://nuvio.tv.\n\n'
                'I maintain RoosterTV as FutureLine67. This Kodi add-on brings your '
                'RoosterTV sources and library to Kodi. Thanks to the Kodi community '
                'for the player and add-on platform.\n\n'
                'Projects and credits: https://roostertv.app/about.html')
            finish()
        elif action == 'settings':
            open_settings()
        elif action == 'noop':
            note_folder('Nothing here.')
            finish()
        else:
            show_root()
    except NuvioError as error:
        xbmc.log('RoosterTV add-on: %s' % error, xbmc.LOGWARNING)
        if action in playback_actions:
            fail(str(error))
        elif action in notify_actions:
            note(str(error))
        else:
            note_folder(str(error))
            add_folder('Open Settings', {'action': 'settings'})
            finish()
    except Exception as error:
        xbmc.log('RoosterTV add-on error: %s' % error, xbmc.LOGERROR)
        if action in playback_actions:
            fail('Something went wrong. %s' % error)
        elif action in notify_actions:
            note('Something went wrong. %s' % error)
        else:
            note_folder('Something went wrong. %s' % error)
            add_folder('Open Settings', {'action': 'settings'})
            finish()
