# -*- coding: utf-8 -*-
"""The account Live TV sources and Xtream catalogs.

The backend keeps the provider login. This module asks the backend for the
source list, the channel list, the movies and the shows. It also asks for a
short-lived stream link when a title starts to play.
"""

import hashlib
import re
import urllib.parse

from resources.lib import nuvio
from resources.lib import m3u
from resources.lib.nuvio import NuvioError

CLOUD_PATH = '/functions/v1/livetv-cloud/v1'
# Live HLS goes through the RoosterTV edge proxy. It sends the provider request
# from the server, so a provider block on the player does not stop a channel.
HLS_PROXY = 'https://api.roostertv.app/api/livetv/hls'
SOURCES_TTL = 300
CHANNELS_TTL = 600
CATALOG_TTL = 600

EPISODE_RE = re.compile(r'(?i)\bS(\d{1,2})\s*[ ._-]?E(\d{1,3})\b')
VODSTACK_URL_RE = re.compile(r'(?:/manifest\.json|\.json)(?:$|[?#])', re.I)
EPISODE_RE_X = re.compile(r'(?i)\b(\d{1,2})x(\d{1,3})\b')
YEAR_RE = re.compile(r'\((\d{4})\)')
VIDEO_EXT = ('mp4', 'mkv', 'avi', 'mov', 'm4v', 'webm', 'wmv', 'flv', 'mpg', 'mpeg')


class Account(object):
    def __init__(self):
        self.backend = nuvio.Backend()
        if not self.backend.ready():
            raise NuvioError('Add your account in Settings first.')

    def api(self, path, timeout=60):
        return nuvio.fetch(self.backend.url + CLOUD_PATH + path,
                           headers={'apikey': self.backend.key,
                                    'Authorization': 'Bearer ' + self.backend.token()},
                           timeout=timeout)

    def _stamp(self, value):
        return '%s|%s|%s' % (self.backend.url, self.backend.profile, value)

    def sources(self, refresh=False):
        identity = hashlib.sha256(self.backend.token().encode('utf-8')).hexdigest()
        stamp = self._stamp('sources:' + identity)
        cached = None if refresh else nuvio.cache_get('account_sources', SOURCES_TTL, stamp)
        if cached is not None:
            return cached
        answer = self.api('/playlists', timeout=12)
        rows = answer.get('playlists') if isinstance(answer, dict) else None
        if not isinstance(rows, list):
            raise NuvioError('Could not read the account playlists.')
        rows = [row for row in rows if isinstance(row, dict) and row.get('id')]
        nuvio.cache_put('account_sources', rows, stamp)
        return rows

    def add_playlist(self, data):
        answer = nuvio.fetch(self.backend.url + CLOUD_PATH + '/playlists',
                             headers={'apikey': self.backend.key,
                                      'Authorization': 'Bearer ' + self.backend.token()},
                             data=data)
        if not isinstance(answer, dict) or not answer.get('playlist'):
            raise NuvioError('Could not save the playlist.')
        nuvio.cache_put('account_sources', None)

    def source(self, want):
        """The first enabled source that can supply live TV or on demand."""
        rows = [row for row in self.sources() if row.get('enabled') is not False]
        if want == 'vod':
            for row in rows:
                if row.get('importVod') is not False and row.get('type') == 'xtream':
                    return row
            for row in rows:
                if row.get('importVod') is not False and row.get('type') == 'm3u':
                    return row
            return None
        for row in rows:
            if want == 'live' and row.get('importLive') is False:
                continue
            return row
        return None

    def source_by_id(self, source_id):
        for row in self.sources():
            if row.get('id') == source_id:
                return row
        return None

    def catalog(self, source_id, kind, action='', **extra):
        query = {'playlistId': source_id, 'kind': kind}
        if action:
            query['action'] = action
        for key, value in extra.items():
            if value not in (None, ''):
                query[key] = value
        return self.api('/catalog?' + urllib.parse.urlencode(query))

    def stream_url(self, source_id, kind, ident, ext):
        query = urllib.parse.urlencode({
            'playlistId': source_id,
            'kind': kind,
            'id': ident,
            'ext': ext or ('m3u8' if kind == 'live' else 'mp4'),
        })
        answer = self.api('/stream-ticket?' + query)
        ticket = answer.get('ticket') if isinstance(answer, dict) else ''
        if not ticket:
            raise NuvioError('The backend did not send a stream link. Try again.')
        ticket = urllib.parse.quote(str(ticket), safe='')
        if kind == 'live':
            return HLS_PROXY + '?ticket=' + ticket
        return '%s%s/stream?ticket=%s' % (self.backend.url, CLOUD_PATH, ticket)


def _vodstack_id(url):
    return 'vodstack:' + hashlib.sha1((url or '').encode('utf-8')).hexdigest()[:16]


def vod_sources(account=None, include_manual=True):
    """Every on-demand source in the account: playlists and VODStack add-ons."""
    account = account or Account()
    rows = []
    for source in account.sources():
        if source.get('enabled') is False or source.get('importVod') is False:
            continue
        kind = source.get('type') or ''
        source_id = source.get('id') or ''
        if kind not in ('xtream', 'm3u') or not source_id:
            continue
        rows.append({
            'id': source_id,
            'name': source.get('name') or ('Xtream' if kind == 'xtream' else 'M3U'),
            'type': kind,
            'source': source,
            'url': '',
        })
    try:
        addons = account.backend.vodstack_addons()
    except NuvioError:
        addons = []
    for addon in addons:
        url = str(addon.get('url') or '').strip()
        if not url or not VODSTACK_URL_RE.search(url):
            continue
        rows.append({
            'id': _vodstack_id(url),
            'name': addon.get('name') or urllib.parse.urlsplit(url).netloc or 'VODStack',
            'type': 'vodstack',
            'source': None,
            'url': url,
        })
    if include_manual:
        url = nuvio.setting('addon_url')
        if url and not any(row.get('url') == url for row in rows):
            rows.append({
                'id': _vodstack_id(url),
                'name': 'VODStack',
                'type': 'vodstack',
                'source': None,
                'url': url,
            })
    return rows


def vod_source(source_id='', account=None, include_manual=True):
    """One on-demand source by id, or the first source."""
    rows = vod_sources(account, include_manual=include_manual)
    if source_id:
        for row in rows:
            if row.get('id') == source_id:
                return row
        return None
    return rows[0] if rows else None


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def live_channels(account=None):
    """The channels of the account's first live TV source."""
    account = account or Account()
    source = account.source('live')
    if not source:
        raise NuvioError('Your account has no live TV source. Add one in the RoosterTV app '
                         'or the web account.')
    source_id = source.get('id') or ''
    stamp = account._stamp('live|' + source_id)
    cached = nuvio.cache_get('account_live', CHANNELS_TTL, stamp)
    if cached is not None:
        return [dict(row, favorite_source_id=source.get('favoriteSourceId') or '') for row in cached]
    if source.get('type') == 'm3u':
        rows = [row for row in _m3u_rows(account, source) if _m3u_kind(row) == 'live']
    else:
        rows = _xtream_channels(account, source_id)
    nuvio.cache_put('account_live', rows, stamp)
    return [dict(row, favorite_source_id=source.get('favoriteSourceId') or '') for row in rows]


def _xtream_channels(account, source_id):
    categories = account.catalog(source_id, 'live', 'get_live_categories')
    streams = account.catalog(source_id, 'live', 'get_live_streams')
    names = {}
    if isinstance(categories, list):
        for row in categories:
            if isinstance(row, dict):
                names[str(row.get('category_id'))] = row.get('category_name') or ''
    rows = []
    for stream in streams if isinstance(streams, list) else []:
        if not isinstance(stream, dict):
            continue
        ident = str(stream.get('stream_id') or '')
        if not ident:
            continue
        rows.append({
            'name': stream.get('name') or 'Channel',
            'group': names.get(str(stream.get('category_id'))) or 'Uncategorized',
            'logo': stream.get('stream_icon') or '',
            'tvg_id': stream.get('epg_channel_id') or '',
            'stream_id': ident,
            'source_id': source_id,
            'content_id': 'xtream:%s:live:%s' % (source_id, ident),
        })
    return rows


def _m3u_text(account, source_id):
    answer = account.catalog(source_id, 'm3u')
    if isinstance(answer, dict):
        return answer.get('text') or ''
    return answer if isinstance(answer, str) else ''


def _m3u_rows(account, source):
    source_id = source.get('id') or ''
    stamp = account._stamp('m3u|' + source_id)
    cached = nuvio.cache_get('account_m3u', CATALOG_TTL, stamp)
    if cached is None:
        cached = nuvio.parse_playlist(_m3u_text(account, source_id))
        nuvio.cache_put('account_m3u', cached, stamp)
    return [dict(row, source_id=source_id,
                 content_id=m3u.live_content_id_from(source_id, None, row.get('url') or ''))
            for row in cached]


def _entry_id(url):
    return hashlib.sha1((url or '').encode('utf-8')).hexdigest()[:16]


def _ext(url):
    path = urllib.parse.urlsplit(url or '').path
    tail = path.rsplit('/', 1)[-1]
    return tail.rsplit('.', 1)[-1].lower() if '.' in tail else ''


def _episode(name):
    match = EPISODE_RE.search(name or '') or EPISODE_RE_X.search(name or '')
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _show_name(name):
    match = EPISODE_RE.search(name or '') or EPISODE_RE_X.search(name or '')
    if not match:
        return (name or '').strip()
    return (name or '')[:match.start()].strip(' .-_:') or 'TV Show'


def _year(name):
    match = YEAR_RE.search(name or '')
    return match.group(1) if match else ''


def _m3u_kind(entry):
    url = entry.get('url') or ''
    path = urllib.parse.urlsplit(url).path.lower()
    ext = _ext(url)
    if '/movie/' in path:
        return 'movie'
    if '/series/' in path:
        return 'series'
    if '/live/' in path or ext in ('m3u8', 'ts', 'm3u'):
        return 'live'
    if ext in VIDEO_EXT:
        return 'series' if _episode(entry.get('name') or '') else 'movie'
    group = (entry.get('group') or '').lower()
    if any(word in group for word in ('movie', 'film', 'vod', 'cinema')):
        return 'movie'
    if any(word in group for word in ('series', 'show', 'episode', 'tv show')):
        return 'series'
    if _episode(entry.get('name') or ''):
        return 'series'
    return 'live'


def _m3u_movies(account, source):
    rows = []
    for entry in _m3u_rows(account, source):
        if _m3u_kind(entry) != 'movie':
            continue
        url = entry.get('url') or ''
        if not url:
            continue
        name = entry.get('name') or 'Movie'
        rows.append({
            'id': _entry_id(url),
            'name': name,
            'poster': entry.get('logo') or '',
            'group_id': entry.get('group') or '',
            'ext': _ext(url) or 'mp4',
            'year': _year(name),
            'url': url,
        })
    return rows


def _m3u_series(account, source):
    shows = {}
    for entry in _m3u_rows(account, source):
        if _m3u_kind(entry) != 'series':
            continue
        parts = _episode(entry.get('name') or '')
        url = entry.get('url') or ''
        if not parts or not url:
            continue
        name = _show_name(entry.get('name') or '')
        group = entry.get('group') or ''
        key = (group, name.lower())
        row = shows.get(key)
        if row is None:
            row = {
                'id': _entry_id('series|%s|%s' % key),
                'name': name,
                'poster': entry.get('logo') or '',
                'group_id': group,
                'ext': '',
                'year': _year(name),
                'videos': [],
            }
            shows[key] = row
        season, episode = parts
        row['videos'].append({
            'id': _entry_id(url),
            'season': season,
            'episode': episode,
            'title': entry.get('name') or 'Episode %d' % episode,
            'plot': '',
            'poster': entry.get('logo') or '',
            'ext': _ext(url) or 'mp4',
            'url': url,
        })
    for row in shows.values():
        row['videos'].sort(key=lambda video: (video.get('season') or 0,
                                              video.get('episode') or 0))
    return list(shows.values())


def m3u_url(source, ident, account=None):
    account = account or Account()
    for entry in _m3u_rows(account, source):
        if _entry_id(entry.get('url') or '') == ident:
            return entry.get('url') or ''
    return ''


def live_url(channel, account=None):
    """The playable link of an account channel."""
    if channel.get('url'):
        return channel['url']
    account = account or Account()
    source_id = channel.get('source_id') or ''
    ident = channel.get('stream_id') or ''
    if not source_id or not ident:
        return ''
    return account.stream_url(source_id, 'live', ident, 'm3u8')


def categories(media_type, account=None, source=None):
    account = account or Account()
    source = source or account.source('vod')
    if not source:
        return []
    if source.get('type') == 'm3u':
        rows = (_m3u_movies(account, source) if media_type == 'movie'
                else _m3u_series(account, source))
        groups = []
        for row in rows:
            group = row.get('group_id') or 'Other'
            if group not in groups:
                groups.append(group)
        return [(group, group) for group in groups]
    if source.get('type') != 'xtream':
        return []
    kind = 'vod' if media_type == 'movie' else 'series'
    action = 'get_vod_categories' if kind == 'vod' else 'get_series_categories'
    rows = account.catalog(source.get('id') or '', kind, action)
    result = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        ident = str(row.get('category_id') or '')
        if ident:
            result.append((ident, row.get('category_name') or 'Other'))
    return result


def _cached_rows(account, kind, action, source_id, parser):
    stamp = account._stamp('catalog|%s|%s' % (source_id, action))
    cached = nuvio.cache_get('account_' + action, CATALOG_TTL, stamp)
    if cached is not None:
        return cached
    rows = parser(account.catalog(source_id, kind, action))
    nuvio.cache_put('account_' + action, rows, stamp)
    return rows


def items(media_type, category_id='', account=None, source=None):
    """Movies or shows of one category, or of the whole list."""
    account = account or Account()
    source = source or account.source('vod')
    if not source:
        return []
    if source.get('type') not in ('xtream', 'm3u'):
        return []
    source_id = source.get('id') or ''
    if source.get('type') == 'm3u':
        rows = (_m3u_movies(account, source) if media_type == 'movie'
                else _m3u_series(account, source))
        if category_id:
            rows = [row for row in rows if row.get('group_id') == category_id]
        return rows
    if media_type == 'movie':
        def parse(answer):
            rows = []
            for row in answer if isinstance(answer, list) else []:
                if not isinstance(row, dict):
                    continue
                ident = str(row.get('stream_id') or '')
                if not ident:
                    continue
                rows.append({
                    'id': ident,
                    'name': row.get('name') or row.get('title') or 'Movie',
                    'poster': row.get('stream_icon') or '',
                    'group_id': str(row.get('category_id') or ''),
                    'ext': row.get('container_extension') or 'mp4',
                    'year': row.get('year') or '',
                })
            return rows
        rows = _cached_rows(account, 'vod', 'get_vod_streams', source_id, parse)
    else:
        def parse(answer):
            rows = []
            for row in answer if isinstance(answer, list) else []:
                if not isinstance(row, dict):
                    continue
                ident = str(row.get('series_id') or '')
                if not ident:
                    continue
                rows.append({
                    'id': ident,
                    'name': row.get('name') or 'TV Show',
                    'poster': row.get('cover') or '',
                    'group_id': str(row.get('category_id') or ''),
                    'ext': '',
                    'year': (row.get('releaseDate') or '')[:4],
                })
            return rows
        rows = _cached_rows(account, 'series', 'get_series', source_id, parse)
    if category_id:
        rows = [row for row in rows if row.get('group_id') == category_id]
    return rows


def episodes(series_id, account=None, source=None):
    account = account or Account()
    source = source or account.source('vod')
    if not source:
        return []
    if source.get('type') == 'm3u':
        for row in _m3u_series(account, source):
            if row.get('id') == series_id:
                return row.get('videos') or []
        return []
    if source.get('type') != 'xtream':
        return []
    answer = account.catalog(source.get('id') or '', 'series', 'get_series_info',
                             series_id=series_id)
    raw = answer.get('episodes') if isinstance(answer, dict) else None
    rows = []
    for season_key, group in (raw or {}).items():
        for index, episode in enumerate(group if isinstance(group, list) else []):
            if not isinstance(episode, dict):
                continue
            ident = str(episode.get('id') or '')
            if not ident:
                continue
            info = episode.get('info') if isinstance(episode.get('info'), dict) else {}
            rows.append({
                'id': ident,
                'season': _int(episode.get('season') or season_key, 1),
                'episode': _int(episode.get('episode_num'), index + 1),
                'title': episode.get('title') or 'Episode %d' % (index + 1),
                'plot': info.get('plot') or '',
                'poster': info.get('movie_image') or '',
                'ext': episode.get('container_extension') or info.get('container_extension') or 'mp4',
            })
    rows.sort(key=lambda row: (row.get('season') or 0, row.get('episode') or 0))
    return rows
