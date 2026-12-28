# -*- coding: utf-8 -*-
"""Settings, HTTP, backend client, VODStack client and M3U playlist reader."""

import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request

import xbmc
import xbmcaddon
import xbmcvfs

from resources.lib import m3u

ADDON_ID = 'plugin.video.roostertv'
ADDON = xbmcaddon.Addon(ADDON_ID)
DEFAULT_AGENT = 'VLC/3.0.20 LibVLC/3.0.20'
DEFAULT_BACKEND_URL = 'https://api.roostertv.app'
DEFAULT_PUBLISHABLE_KEY = ('eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.'
                            'eyJpc3MiOiJzdXBhYmFzZSIsInJlZiI6InVxZGp6ZmhpcnZoa3lvaGhneXFmIiwicm9sZSI6ImFub24iLCJpYXQiOjE3OTY1OTQ4NDYsImV4cCI6MjExMjE3MDg0Nn0.'
                            'CltQkWAuVsGbXN8M37ugICsv5bDxUxLRJ383I73Dk0M')
PAGE = 100

_MEMO = {}


class NuvioError(Exception):
    """An error that the menu shows to the user in plain text."""


def setting(name, default=''):
    try:
        value = ADDON.getSettingString(name)
    except Exception:
        value = ''
    value = (value or '').strip()
    return value or default


def user_agent():
    return setting('user_agent', DEFAULT_AGENT)


def profile_path(*parts):
    try:
        root = xbmcvfs.translatePath(ADDON.getAddonInfo('profile'))
    except Exception:
        root = ADDON.getAddonInfo('profile')
    try:
        if not xbmcvfs.exists(root):
            xbmcvfs.mkdirs(root)
    except Exception:
        pass
    return os.path.join(root, *parts)


def _read_json(path):
    try:
        with open(path, 'r', encoding='utf-8') as handle:
            return json.load(handle)
    except Exception:
        return None


def _write_json(path, data):
    try:
        with open(path, 'w', encoding='utf-8') as handle:
            json.dump(data, handle)
    except Exception:
        pass


def cache_get(key, max_age, stamp=None):
    data = _read_json(profile_path('cache_%s.json' % key))
    if not data:
        return None
    if max_age is not None and time.time() - float(data.get('saved_at') or 0) > max_age:
        return None
    if stamp is not None and data.get('stamp') != stamp:
        return None
    return data.get('value')


def cache_put(key, value, stamp=None):
    _write_json(profile_path('cache_%s.json' % key),
                {'saved_at': time.time(), 'stamp': stamp, 'value': value})


def _clean(url):
    """Drop the query string, so passwords in links never reach a message."""
    try:
        parts = urllib.parse.urlsplit(url)
        return parts.scheme + '://' + parts.netloc + parts.path
    except Exception:
        return url


def fetch(url, headers=None, data=None, timeout=30, raw=False):
    request_headers = {'User-Agent': user_agent(), 'Accept': 'application/json, */*'}
    if headers:
        request_headers.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode('utf-8')
        request_headers.setdefault('Content-Type', 'application/json')
    request = urllib.request.Request(url, data=body, headers=request_headers,
                                     method='POST' if body is not None else 'GET')
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as error:
        detail = ''
        try:
            detail = error.read().decode('utf-8', 'replace')[:200]
        except Exception:
            pass
        raise NuvioError('HTTP %s from %s. %s' % (error.code, _clean(url), detail))
    except Exception as error:
        raise NuvioError('Cannot reach %s. %s' % (_clean(url), error))
    if raw:
        return payload
    text = payload.decode('utf-8', 'replace')
    if not text.strip():
        return None
    try:
        return json.loads(text)
    except ValueError:
        return text


def is_media_addon(url):
    try:
        link = urllib.parse.urlsplit(url)
        return (link.scheme in ('http', 'https') and bool(link.hostname)
                and link.hostname not in ('v3-cinemeta.strem.io', 'cinemeta-v3.strem.io', 'opensubtitles-v3.strem.io'))
    except ValueError:
        return False


class Backend(object):
    """Self-host backend: sign-in, watch progress and library items."""

    def __init__(self):
        self.url = DEFAULT_BACKEND_URL
        self.key = DEFAULT_PUBLISHABLE_KEY
        self.profile = setting('profile_id', '1')

    def configured(self):
        return bool(self.url and self.key and setting('email'))

    def ready(self):
        if self.url and self.key:
            session = self._read_session()
            if session.get('access_token') or session.get('refresh_token'):
                return True
        return bool(self.configured() and ADDON.getSettingString('password'))

    def _read_session(self):
        return _read_json(profile_path('session.json')) or {}

    def _save_session(self, payload):
        _write_json(profile_path('session.json'), payload)

    def _sign_in(self, grant='password', refresh_token=None):
        if grant == 'refresh_token':
            payload = {'refresh_token': refresh_token}
        else:
            email = setting('email')
            password = ADDON.getSettingString('password')
            if not email or not password:
                raise NuvioError('Your sign-in expired. Sign in with a code in the add-on, '
                                 'or add your email and password in Settings.')
            payload = {'email': email, 'password': password}
        answer = fetch(self.url + '/auth/v1/token?grant_type=' + grant,
                       headers={'apikey': self.key}, data=payload)
        if not isinstance(answer, dict) or not answer.get('access_token'):
            raise NuvioError('Sign-in failed. Check the email, the password and the backend URL.')
        self._save_session({
            'access_token': answer['access_token'],
            'refresh_token': answer.get('refresh_token') or '',
            'expires_at': time.time() + int(answer.get('expires_in') or 3600),
        })
        return answer['access_token']

    def token(self):
        session = self._read_session()
        if session.get('access_token') and float(session.get('expires_at') or 0) > time.time() + 120:
            return session['access_token']
        if session.get('refresh_token'):
            try:
                return self._sign_in('refresh_token', session['refresh_token'])
            except NuvioError:
                pass
        return self._sign_in()

    def profile_id(self):
        try:
            value = int(self.profile)
        except (TypeError, ValueError):
            value = 1
        return value if 1 <= value <= 2147483647 else 1

    def rpc(self, name, payload, timeout=20):
        url = '%s/rest/v1/rpc/%s' % (self.url, name)
        return fetch(url, headers={'apikey': self.key,
                                   'Authorization': 'Bearer ' + self.token()},
                     data=payload, timeout=timeout)

    def push_progress(self, entry):
        self.rpc('sync_push_watch_progress', {
            'p_entries': [entry],
            'p_profile_id': self.profile_id(),
        })

    def add_favourite(self, content_id, name, poster=''):
        item = {
            'content_id': content_id,
            'content_type': 'tv',
            'name': name or '',
            'poster': poster or None,
            'poster_shape': 'LANDSCAPE',
            'background': None,
            'description': None,
            'release_info': None,
            'imdb_rating': None,
            'genres': [],
            'addon_base_url': None,
            'added_at': int(time.time() * 1000),
        }
        self.rpc('sync_push_library_items', {
            'p_items': [item],
            'p_profile_id': self.profile_id(),
            'p_origin_client_id': 'kodi',
        })

    def remove_favourite(self, content_id):
        self.rpc('sync_delete_library_items', {
            'p_keys': [{'content_id': content_id, 'content_type': 'tv'}],
            'p_profile_id': self.profile_id(),
            'p_origin_client_id': 'kodi',
        })

    def media_addons(self):
        profile = self.profile_id()
        if profile != 1:
            profiles = self.rpc('sync_pull_profiles', {})
            if not isinstance(profiles, list):
                raise NuvioError('Cannot read the account profiles.')
            if any(str(p.get('profile_index')) == str(profile) and p.get('uses_primary_addons')
                   for p in profiles if isinstance(p, dict)):
                profile = 1
        return self.select('addons', {
            'select': 'url,name,enabled,sort_order', 'profile_id': 'eq.' + str(profile),
            'order': 'sort_order.asc',
        })

    def select(self, table, params):
        url = '%s/rest/v1/%s?%s' % (self.url, table, urllib.parse.urlencode(params))
        rows = fetch(url, headers={'apikey': self.key,
                                   'Authorization': 'Bearer ' + self.token()})
        if not isinstance(rows, list):
            raise NuvioError('Unexpected answer from the backend.')
        return rows

    def provider_credentials(self):
        rows = self.rpc('sync_pull_provider_credentials', {'p_profile_id': self.profile_id()})
        return rows if isinstance(rows, list) else []

    def tmdb_key(self):
        """The TMDB key the account saved in the web Integrations tab."""
        stamp = self.url + '|' + str(self.profile_id())
        cached = cache_get('tmdb_key', 900, stamp)
        if cached:
            return cached
        key = ''
        try:
            for row in self.provider_credentials():
                if not isinstance(row, dict):
                    continue
                if str(row.get('provider') or '').lower() != 'tmdb':
                    continue
                data = row.get('credential_json')
                if isinstance(data, str):
                    try:
                        data = json.loads(data)
                    except ValueError:
                        data = {}
                if isinstance(data, dict):
                    key = str(data.get('api_key') or '').strip()
                break
        except NuvioError:
            key = ''
        if key:
            cache_put('tmdb_key', key, stamp)
        return key

    def add_to_library(self, content_id, content_type, name, poster='', background='',
                       release_info=''):
        item = {
            'content_id': content_id,
            'content_type': content_type,
            'name': name or '',
            'poster': poster or None,
            'poster_shape': 'POSTER',
            'background': background or None,
            'description': None,
            'release_info': release_info or None,
            'imdb_rating': None,
            'genres': [],
            'addon_base_url': None,
            'added_at': int(time.time() * 1000),
        }
        self.rpc('sync_push_library_items', {
            'p_items': [item],
            'p_profile_id': self.profile_id(),
            'p_origin_client_id': 'kodi',
        })

    def remove_from_library(self, content_id, content_type):
        self.rpc('sync_delete_library_items', {
            'p_keys': [{'content_id': content_id, 'content_type': content_type}],
            'p_profile_id': self.profile_id(),
            'p_origin_client_id': 'kodi',
        })

    def watch_progress(self):
        params = {
            'select': 'content_id,content_type,season,episode,position,duration,last_watched',
            'order': 'last_watched.desc',
            'limit': '80',
        }
        if self.profile:
            params['profile_id'] = 'eq.' + self.profile
        return self.select('watch_progress', params)

    def favourites(self):
        params = {
            'select': 'content_id,name,poster,background,added_at',
            'content_type': 'eq.tv',
            'order': 'added_at.desc',
            'limit': '500',
        }
        if self.profile:
            params['profile_id'] = 'eq.' + self.profile
        return self.select('library_items', params)

    def vodstack_addons(self):
        return [row for row in self.media_addons()
                if isinstance(row, dict) and row.get('enabled') is not False
                and is_media_addon(str(row.get('url') or '').strip())]

    def library_index(self):
        cached = cache_get('library', 300, self.url + '|' + self.profile)
        if cached is not None:
            return cached
        params = {
            'select': 'content_id,name,poster,background,release_info',
            'content_type': 'in.(movie,series,tv)',
            'limit': '2000',
        }
        if self.profile:
            params['profile_id'] = 'eq.' + self.profile
        index = {}
        for row in self.select('library_items', params):
            content_id = row.get('content_id')
            if content_id and content_id not in index:
                index[content_id] = row
        cache_put('library', index, self.url + '|' + self.profile)
        return index


def addon_url():
    """Keep local overrides on this Kodi box. Never persist account manifests here."""
    local = setting('addon_url')
    backend = Backend()
    if local or not backend.ready():
        return local
    rows = backend.media_addons()
    for row in rows:
        if isinstance(row, dict) and row.get('enabled') is not False:
            url = str(row.get('url') or row.get('base_url') or '').strip()
            if is_media_addon(url):
                return url
    return ''


class Vod(object):
    """VODStack addon: manifest, catalogs, search and streams."""

    def __init__(self, raw=None):
        raw = raw or addon_url()
        if not raw:
            raise NuvioError('Add your VODStack addon link in Settings.')
        self.base = re.sub(r'/manifest\.json.*$', '', raw.rstrip('/'))
        self.manifest_url = self.base + '/manifest.json'
        self._manifest = None

    def manifest(self):
        if self._manifest is None:
            answer = fetch(self.manifest_url)
            self._manifest = answer if isinstance(answer, dict) else {}
        return self._manifest

    def catalogs(self):
        rows = []
        for catalog in self.manifest().get('catalogs') or []:
            if not isinstance(catalog, dict) or not catalog.get('id'):
                continue
            extra = catalog.get('extra') or []
            if any(isinstance(item, dict) and item.get('name') == 'search' for item in extra):
                continue
            rows.append({
                'type': catalog.get('type') or 'movie',
                'id': catalog.get('id'),
                'name': catalog.get('name') or catalog.get('id'),
            })
        return rows

    def catalog(self, media_type, catalog_id, skip=0):
        url = '%s/catalog/%s/%s.json' % (self.base, media_type,
                                         urllib.parse.quote(catalog_id, safe=''))
        if skip:
            url += '?skip=%d' % skip
        answer = fetch(url)
        return (answer or {}).get('metas') or [] if isinstance(answer, dict) else []

    def search(self, media_type, query):
        query = (query or '').strip()
        if not query:
            return []
        # The backend splits the last path part on a literal "=", so keep it and quote only the text.
        path = 'search=' + urllib.parse.quote(query, safe='')
        url = '%s/catalog/%s/vodstack_search/%s.json' % (self.base, media_type, path)
        answer = fetch(url)
        return (answer or {}).get('metas') or [] if isinstance(answer, dict) else []

    def meta(self, media_type, ident):
        url = '%s/meta/%s/%s.json' % (self.base, media_type,
                                      urllib.parse.quote(ident, safe=':'))
        answer = fetch(url)
        if isinstance(answer, dict):
            meta = answer.get('meta')
            if isinstance(meta, dict):
                return meta
            return answer
        return {}

    def streams(self, media_type, item_id, season=None, episode=None):
        ident = item_id
        if season is not None and episode is not None and str(item_id).startswith('tt'):
            ident = '%s:%s:%s' % (item_id, season, episode)
        url = '%s/stream/%s/%s.json' % (self.base, media_type,
                                        urllib.parse.quote(ident, safe=':'))
        answer = fetch(url)
        streams = (answer or {}).get('streams') or [] if isinstance(answer, dict) else []
        return [stream for stream in streams if isinstance(stream, dict) and stream.get('url')]

    def stream(self, media_type, item_id, season=None, episode=None):
        streams = self.streams(media_type, item_id, season, episode)
        return streams[0]['url'] if streams else ''


ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)="([^"]*)"')


def parse_playlist(text):
    channels = []
    pending = None
    # Scan one line at a time without allocating a second playlist.
    for match in re.finditer(r'[^\r\n]+', text or ''):
        if match.end() - match.start() > 65536:
            pending = None
            continue
        line = match.group()
        line = line.strip()
        if not line:
            continue
        if line.startswith('#EXTINF'):
            attrs = dict(ATTR_RE.findall(line))
            name = line.rsplit(',', 1)[-1].strip() if ',' in line else ''
            pending = {
                'name': name or attrs.get('tvg-name') or 'Channel',
                'group': (attrs.get('group-title') or '').strip(),
                'logo': (attrs.get('tvg-logo') or '').strip(),
                'tvg_id': (attrs.get('tvg-id') or '').strip(),
            }
            continue
        if line.startswith('#EXTGRP:'):
            if pending is not None:
                pending['group'] = line.split(':', 1)[1].strip()
            continue
        if line.startswith('#'):
            continue
        if pending is not None:
            pending['url'] = line
            channels.append(pending)
            pending = None
    return channels


def playlist(force=False):
    url = setting('m3u_url')
    if not url:
        raise NuvioError('Add your live TV playlist link in Settings.')
    if not force and _MEMO.get('playlist_url') == url:
        return _MEMO['playlist']
    try:
        minutes = int(setting('cache_minutes', '15'))
    except ValueError:
        minutes = 15
    channels = None if force else cache_get('playlist', max(minutes, 0) * 60, url)
    if channels is None:
        payload = fetch(url, raw=True, timeout=90)
        text = payload.decode('utf-8', 'replace') if isinstance(payload, bytes) else (payload or '')
        channels = parse_playlist(text)
        if not channels:
            raise NuvioError('The playlist has no channels. Check the link.')
        cache_put('playlist', channels, url)
    _MEMO['playlist_url'] = url
    _MEMO['playlist'] = channels
    return channels


def stream_id(url):
    tail = (url or '').split('?', 1)[0].rstrip('/').split('/')[-1]
    match = re.match(r'^(\d+)', tail)
    return match.group(1) if match else ''


def live_content_id(channel_url):
    """The app's content id for a live channel, or '' when it cannot be built."""
    try:
        return m3u.live_content_id(setting('m3u_url'), channel_url)
    except Exception:
        return ''


def live_id_builders(playlist_url):
    """Return (key, login), parsed once for a whole channel list."""
    try:
        raw = (playlist_url or '').strip()
        if not raw:
            return '', None
        return m3u.playlist_key(raw), m3u.playlist_login(raw)
    except Exception:
        return '', None


def channel_index(channels):
    """Map a content id, provider stream id or tvg-id to the channel position."""
    index = {}
    key, login = live_id_builders(setting('m3u_url'))
    for position, channel in enumerate(channels or []):
        channel_url = channel.get('url') or ''
        content_id = channel.get('content_id') or ''
        if content_id and content_id not in index:
            index[content_id] = position
        sid = channel.get('stream_id') or stream_id(channel_url)
        if sid and sid not in index:
            index[sid] = position
        tvg_id = channel.get('tvg_id') or ''
        if tvg_id and tvg_id not in index:
            index[tvg_id] = position
        content_id = m3u.live_content_id_from(key, login, channel_url) if key else ''
        if content_id and content_id not in index:
            index[content_id] = position
    return index
