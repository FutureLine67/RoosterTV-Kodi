# -*- coding: utf-8 -*-
"""Match a VODStack title to the content id the account already uses.

The apps save a title as tt<number> (IMDb) or tmdb:<number>. VODStack can use
a file id instead. This module uses the ids VODStack sends, or asks TMDB with
the key the web Integrations tab saved to the account.
"""

import re
import urllib.parse

from resources.lib import nuvio

BASE = 'https://api.themoviedb.org/3'
IMDB_RE = re.compile(r'^tt\d+$')
TMDB_RE = re.compile(r'^tmdb:\d+$')
YEAR_RE = re.compile(r'^\d{4}$')


def canonical(ident):
    ident = (ident or '').strip()
    if IMDB_RE.match(ident) or TMDB_RE.match(ident):
        return ident
    return ''


def id_from_fields(imdb='', tmdb_id=''):
    imdb = (imdb or '').strip()
    if IMDB_RE.match(imdb):
        return imdb
    tmdb_id = str(tmdb_id or '').strip()
    if tmdb_id.isdigit():
        return 'tmdb:' + tmdb_id
    return ''


def _read_cache():
    data = nuvio._read_json(nuvio.profile_path('tmdb_map.json'))
    return data if isinstance(data, dict) else {}


def _write_cache(data):
    if len(data) > 500:
        for key in list(data)[:len(data) - 500]:
            data.pop(key, None)
    nuvio._write_json(nuvio.profile_path('tmdb_map.json'), data)


def _call(api_key, path, params):
    query = {'api_key': api_key, 'language': 'en-US'}
    query.update(params)
    return nuvio.fetch(BASE + path + '?' + urllib.parse.urlencode(query), timeout=20)


def _search(api_key, name, year, media_type, exact=False):
    movie = media_type == 'movie'
    path = '/search/movie' if movie else '/search/tv'
    params = {'query': name, 'include_adult': 'false'}
    if YEAR_RE.match(year or ''):
        params['year' if movie else 'first_air_date_year'] = year
    answer = _call(api_key, path, params)
    rows = answer.get('results') if isinstance(answer, dict) else None
    if not isinstance(rows, list) or not rows:
        return ''
    best = rows[0]
    wanted = name.strip().lower()
    if exact:
        matches = [row for row in rows if isinstance(row, dict) and any(
            str(row.get(key) or '').strip().lower() == wanted
            for key in ('title', 'name', 'original_title', 'original_name'))]
        if len(matches) != 1:
            return ''
        best = matches[0]
        rows = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title = (row.get('title') or row.get('name') or '').strip().lower()
        if title == wanted:
            best = row
            break
    ident = best.get('id') if isinstance(best, dict) else ''
    if not ident:
        return ''
    kind = 'movie' if movie else 'tv'
    extra = _call(api_key, '/%s/%s/external_ids' % (kind, ident), {})
    imdb = extra.get('imdb_id') if isinstance(extra, dict) else ''
    if IMDB_RE.match(imdb or ''):
        return imdb
    return 'tmdb:%s' % ident


def resolve(ident, name, year='', media_type='movie', imdb='', tmdb_id='', exact=False):
    """The account content id for a title, or '' when it cannot be found."""
    given = id_from_fields(imdb, tmdb_id)
    if given:
        return given
    current = canonical(ident)
    if current:
        return current
    ident = (ident or '').strip()
    if not ident or not name:
        return ''
    map_key = '%s|%s' % (media_type, ident)
    if exact:
        map_key = 'exact|' + map_key
    cache = _read_cache()
    saved = cache.get(map_key)
    if saved:
        return saved
    try:
        api_key = nuvio.Backend().tmdb_key()
    except nuvio.NuvioError:
        api_key = ''
    if not api_key:
        return ''
    try:
        found = _search(api_key, name.strip(), (year or '').strip(), media_type, exact=exact)
    except Exception:
        found = ''
    if found:
        cache[map_key] = found
        _write_cache(cache)
    return found
