# -*- coding: utf-8 -*-
"""Login-free M3U identity, ported from the TV app (M3uIdentity.kt).

RoosterTV builds a live channel content id as:

    xtream:<playlist key>:live:<stream id>

The playlist key and the stream id never contain the provider login.
This module makes the same ids as the app, so favourites made here
sync back to the phone and the TV.
"""

import re

CREDENTIAL_PARAMS = ('username', 'user', 'password', 'pass', 'passwd', 'pwd')
USERNAME_PARAMS = ('username', 'user')
PASSWORD_PARAMS = ('password', 'pass', 'passwd', 'pwd')
XTREAM_KINDS = ('live', 'movie', 'series', 'timeshift')

_DIGITS = re.compile(r'^[0-9]+$')
_UNSET = object()


class Parts(object):
    def __init__(self, prefix, user_info, authority, path, query, fragment):
        self.prefix = prefix
        self.user_info = user_info
        self.authority = authority
        self.path = path
        self.query = query
        self.fragment = fragment


class Param(object):
    def __init__(self, name, value, raw):
        self.name = name
        self.value = value
        self.raw = raw


def _split(url):
    text = (url or '').strip()
    sep = text.find('://')
    prefix = ''
    rest = text
    if sep > 0 and not any(char in text[:sep] for char in '/?#'):
        prefix = text[:sep + 3]
        rest = text[sep + 3:]
    end = len(rest)
    for char in '/?#':
        at = rest.find(char)
        if at >= 0 and at < end:
            end = at
    authority = rest[:end]
    tail = rest[end:]
    user_info = None
    at = authority.rfind('@')
    if prefix and at > 0:
        user_info = authority[:at]
        authority = authority[at + 1:]
    hash_at = tail.find('#')
    fragment = tail[hash_at:] if hash_at >= 0 else ''
    if hash_at >= 0:
        tail = tail[:hash_at]
    question = tail.find('?')
    path = tail[:question] if question >= 0 else tail
    query = tail[question + 1:] if question >= 0 else None
    return Parts(prefix, user_info, authority, path, query, fragment)


def _params(query):
    if query is None:
        return []
    rows = []
    for chunk in query.split('&'):
        eq = chunk.find('=')
        name = chunk[:eq] if eq >= 0 else chunk
        value = chunk[eq + 1:] if eq >= 0 else ''
        rows.append(Param(name, value, chunk))
    return rows


def login_of(playlist_url):
    """Return (username, password) from the playlist URL, or None."""
    parts = _split(playlist_url)
    rows = _params(parts.query)

    def first(names):
        for name in names:
            for row in rows:
                if row.name.lower() == name and row.value:
                    return row.value
        return None

    user = first(USERNAME_PARAMS)
    password = first(PASSWORD_PARAMS)
    if user is None and password is None and parts.user_info is not None:
        info = parts.user_info
        colon = info.find(':')
        user = info[:colon] if colon >= 0 else info
        user = user or None
        password = info[colon + 1:] if colon >= 0 else ''
        password = password or None
    if user is None and password is None:
        return None
    return (user, password)


def _strip_path_login(path, login):
    segments = path.split('/')
    user = login[0] if login else None
    password = login[1] if login else None
    known = user is not None and password is not None
    if len(segments) >= 5 and segments[0] == '' and segments[1].lower() in XTREAM_KINDS:
        stem = segments[-1].split('.')[0]
        stream_id_shape = len(segments) == 5 and bool(_DIGITS.match(stem or ''))
        if (known and segments[2] == user and segments[3] == password) or stream_id_shape:
            return '/'.join(segments[:2] + segments[4:])
    if known and len(segments) >= 4 and segments[0] == '' and segments[1] == user and segments[2] == password:
        return '/'.join(segments[:1] + segments[3:])
    return path


def login_free(url, login=_UNSET):
    """Return the URL with the provider login removed and every other byte the same."""
    if login is _UNSET:
        login = login_of(url)
    parts = _split(url)
    path = _strip_path_login(parts.path, login)
    query = ''
    if parts.query is not None:
        rows = _params(parts.query)
        kept = [row for row in rows if row.name.lower() not in CREDENTIAL_PARAMS]
        if len(kept) == len(rows):
            query = '?' + parts.query
        elif kept:
            query = '?' + '&'.join(row.raw for row in kept)
    return parts.prefix + parts.authority + path + query + parts.fragment


def _with_http_scheme(raw):
    lower = raw.lower()
    if lower.startswith('http://') or lower.startswith('https://'):
        return raw
    return 'http://' + raw


def _fnv32(text):
    data = (text or '').encode('utf-16-le')
    value = 0x811C9DC5
    for index in range(0, len(data), 2):
        unit = data[index] | (data[index + 1] << 8)
        value = ((value ^ unit) * 0x01000193) & 0xFFFFFFFF
    return value


def playlist_key(url):
    """The permanent key of an M3U link playlist, or None for a blank URL."""
    raw = (url or '').strip()
    if not raw:
        return None
    full = _with_http_scheme(raw)
    login = login_of(full)
    suffix = ''
    if login and login[0]:
        suffix = '|u' + format(_fnv32(login[0]), '08x')
    return 'm3u|' + login_free(full, login) + suffix


def item_sid(stream_url, login):
    """The 31-bit stream id of a channel, free of the provider login."""
    return _fnv32(login_free(stream_url, login)) & 0x7FFFFFFF


def live_content_id_from(key, login, stream_url):
    if not key or not stream_url:
        return ''
    return 'xtream:%s:live:%d' % (key, item_sid(stream_url, login))


def playlist_login(playlist_url):
    raw = (playlist_url or '').strip()
    if not raw:
        return None
    return login_of(_with_http_scheme(raw))


def live_content_id(playlist_url, stream_url):
    """The content id the RoosterTV app uses for this live channel, or ''."""
    return live_content_id_from(playlist_key(playlist_url),
                                playlist_login(playlist_url), stream_url)
