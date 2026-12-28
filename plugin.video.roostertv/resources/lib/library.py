# -*- coding: utf-8 -*-
"""Write VOD items to the Kodi video library as strm and nfo files."""

import json
import os
import re
import shutil
import urllib.parse
import xml.sax.saxutils as sax

import xbmc
import xbmcgui

from resources.lib import account
from resources.lib import nuvio
from resources.lib.nuvio import NuvioError

BASE = 'plugin://%s/' % nuvio.ADDON_ID
PAGE = nuvio.PAGE
MAX_PER_CATALOG = 5000


def _text(value):
    return '' if value is None else str(value)


def _safe(text, limit=90):
    text = re.sub(r'[\\/:*?"<>|\x00-\x1f]', '', _text(text))
    text = re.sub(r'\s+', ' ', text).strip(' .')
    return text[:limit].rstrip(' .') or 'Item'


def _int(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def _year(meta):
    match = re.match(r'^\s*(\d{4})', _text(meta.get('releaseInfo')))
    if match:
        return match.group(1)
    year = _text(meta.get('year'))
    return year[:4] if year[:4].isdigit() else ''


def _genres(meta):
    rows = meta.get('genres')
    if not isinstance(rows, list):
        return []
    return [_text(row) for row in rows if _text(row)]


def _imdb(content_id):
    return content_id if re.match(r'^tt\d+$', content_id or '') else ''


def _play_url(params):
    clean = dict((key, value) for key, value in params.items()
                 if value not in (None, ''))
    return BASE + '?' + urllib.parse.urlencode(clean)


def _write(path, text):
    with open(path, 'w', encoding='utf-8') as handle:
        handle.write(text)


def _tag(name, value, attrs=''):
    value = _text(value)
    if not value:
        return ''
    return '<%s%s>%s</%s>' % (name, attrs, sax.escape(value), name)


def _fanart(url):
    url = _text(url)
    if not url:
        return ''
    return '<fanart><thumb>%s</thumb></fanart>' % sax.escape(url)


def _nfo(path, root, lines, imdb=''):
    body = [line for line in lines if line]
    if imdb:
        body.insert(0, _tag('uniqueid', imdb, ' type="imdb" default="true"'))
    text = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<%s>\n%s\n</%s>\n' % (root, '\n'.join(body), root))
    _write(path, text)


def movie(meta, folder, account_source='', vodstack_source=''):
    content_id = _text(meta.get('id'))
    name = _text(meta.get('name')) or content_id
    year = _year(meta)
    stem = ('%s (%s) [%s]' % (name, year, content_id) if year
            else '%s [%s]' % (name, content_id))
    base = _safe(stem, 90)
    if account_source:
        play = {'action': 'account_play', 'kind': 'movie', 'id': content_id,
                'ext': _text(meta.get('ext')) or 'mp4', 'source': account_source,
                'label': name}
    elif vodstack_source:
        play = {'action': 'play', 'id': content_id, 'type': 'movie', 'label': name,
                'source': vodstack_source}
    else:
        play = {'action': 'play', 'id': content_id, 'type': 'movie', 'label': name}
    _write(os.path.join(folder, base + '.strm'), _play_url(play) + '\n')
    lines = [
        _tag('title', name),
        _tag('year', year),
        _tag('plot', meta.get('description')),
        _tag('thumb', meta.get('poster'), ' aspect="poster"'),
        _tag('rating', meta.get('imdbRating')),
        _fanart(meta.get('background')),
    ] + [_tag('genre', genre) for genre in _genres(meta)]
    _nfo(os.path.join(folder, base + '.nfo'), 'movie', lines, _imdb(content_id))


def _videos(vod, meta):
    rows = meta.get('videos')
    if isinstance(rows, list) and rows:
        return [row for row in rows if isinstance(row, dict)]
    if vod is None:
        return []
    content_id = _text(meta.get('id'))
    if not content_id:
        return []
    try:
        full = vod.meta('series', content_id)
    except NuvioError:
        return []
    rows = full.get('videos')
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def show(meta, vod, folder, account_source='', vodstack_source=''):
    content_id = _text(meta.get('id'))
    name = _text(meta.get('name')) or content_id
    videos = _videos(vod, meta)
    if not videos:
        return 0
    year = _year(meta)
    stem = ('%s (%s) [%s]' % (name, year, content_id) if year
            else '%s [%s]' % (name, content_id))
    show_dir = os.path.join(folder, _safe(stem, 70))
    os.makedirs(show_dir, exist_ok=True)
    lines = [
        _tag('title', name),
        _tag('year', year),
        _tag('plot', meta.get('description')),
        _tag('thumb', meta.get('poster'), ' aspect="poster"'),
        _tag('rating', meta.get('imdbRating')),
        _fanart(meta.get('background')),
    ] + [_tag('genre', genre) for genre in _genres(meta)]
    _nfo(os.path.join(show_dir, 'tvshow.nfo'), 'tvshow', lines, _imdb(content_id))
    count = 0
    for video in videos:
        season = _int(video.get('season'), 0)
        episode = _int(video.get('episode'), 0)
        if episode <= 0:
            continue
        title = (_text(video.get('title')) or _text(video.get('name'))
                 or 'Episode %d' % episode)
        season_dir = os.path.join(show_dir, 'Season %02d' % season)
        os.makedirs(season_dir, exist_ok=True)
        stem = 'S%02dE%02d' % (season, episode)
        label = '%s S%02dE%02d' % (name, season, episode)
        if account_source:
            play = {'action': 'account_play', 'kind': 'series', 'id': video.get('id'),
                    'ext': _text(video.get('ext')) or 'mp4', 'source': account_source,
                    'label': label}
        elif vodstack_source:
            play = {'action': 'play', 'id': content_id, 'type': 'series',
                    'label': label, 'season': season, 'episode': episode,
                    'source': vodstack_source}
        else:
            play = {'action': 'play', 'id': content_id, 'type': 'series',
                    'label': label, 'season': season, 'episode': episode}
        _write(os.path.join(season_dir, stem + '.strm'), _play_url(play) + '\n')
        episode_lines = [
            _tag('title', title),
            _tag('season', season),
            _tag('episode', episode),
            _tag('plot', video.get('overview') or video.get('description')
                 or meta.get('description')),
            _tag('thumb', video.get('thumbnail') or meta.get('poster')),
            _tag('aired', video.get('released')),
        ]
        _nfo(os.path.join(season_dir, stem + '.nfo'), 'episodedetails',
             episode_lines)
        count += 1
    if not count:
        shutil.rmtree(show_dir, ignore_errors=True)
    return count


def _collect(vod, media_type, dialog):
    found = {}
    last_error = None
    catalogs = [row for row in vod.catalogs() if row.get('type') == media_type]
    for number, catalog in enumerate(catalogs):
        skip = 0
        while True:
            if dialog.iscanceled():
                return None
            dialog.update(5, 'Reading %s lists: %d of %d' %
                          (media_type, number + 1, len(catalogs)))
            try:
                page = vod.catalog(media_type, catalog.get('id'), skip)
            except NuvioError as error:
                last_error = error
                break
            for meta in page:
                if not isinstance(meta, dict):
                    continue
                content_id = _text(meta.get('id'))
                if content_id and content_id not in found:
                    found[content_id] = meta
            if len(page) < PAGE or skip >= MAX_PER_CATALOG:
                break
            skip += len(page)
    if not found and last_error is not None:
        raise last_error
    return found


def _reset(root):
    try:
        shutil.rmtree(root)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    os.makedirs(root, exist_ok=True)


def _scan(root):
    request = {
        'jsonrpc': '2.0',
        'id': 1,
        'method': 'VideoLibrary.Scan',
        'params': {'directory': root, 'showdialogs': False},
    }
    xbmc.executeJSONRPC(json.dumps(request))


def _account_rows(service, sources, dialog):
    movies = {}
    shows = {}
    for number, source in enumerate(sources):
        if dialog.iscanceled():
            return None, None
        dialog.update(5, 'Reading playlist %d of %d' % (number + 1, len(sources)))
        source_id = source.get('id') or ''
        for row in account.items('movie', source=source):
            row['source_id'] = source_id
            movies[(source_id, row.get('id'))] = row
        for row in account.items('series', source=source):
            row['source_id'] = source_id
            row['videos'] = account.episodes(row.get('id'), source=source)
            shows[(source_id, row.get('id'))] = row
    return movies, shows


def _sync_all(service, sources, vodstacks):
    root = nuvio.profile_path('library')
    dialog = xbmcgui.DialogProgress()
    dialog.create('RoosterTV', 'Reading your account sources...')
    try:
        movies = {}
        shows = {}
        if sources:
            account_movies, account_shows = _account_rows(service, sources, dialog)
            if account_movies is None:
                return None
            movies.update(account_movies)
            shows.update(account_shows)
        total_sources = max(len(sources) + len(vodstacks), 1)
        for number, source in enumerate(vodstacks, len(sources)):
            if dialog.iscanceled():
                return None
            dialog.update(5, 'Reading add-on %d of %d' % (number + 1, total_sources))
            source_id = source.get('id') or ''
            try:
                vod = nuvio.Vod(source.get('url'))
                addon_movies = _collect(vod, 'movie', dialog)
                if addon_movies is None:
                    return None
                addon_shows = _collect(vod, 'series', dialog)
                if addon_shows is None:
                    return None
            except NuvioError:
                # Keep the previous library intact unless the refresh succeeded.
                raise
            for ident, meta in addon_movies.items():
                movies[(source_id, ident)] = meta
            for ident, meta in addon_shows.items():
                shows[(source_id, ident)] = meta
        movies_dir = os.path.join(root, 'Movies')
        shows_dir = os.path.join(root, 'TV Shows')
        _reset(root)
        os.makedirs(movies_dir)
        os.makedirs(shows_dir)
        total = max(len(movies) + len(shows), 1)
        done = 0
        for (source_id, _), meta in movies.items():
            if dialog.iscanceled():
                return None
            if source_id.startswith('vodstack:'):
                movie(meta, movies_dir, vodstack_source=source_id)
            else:
                movie(meta, movies_dir, account_source=source_id)
            done += 1
            if done % 5 == 0:
                dialog.update(5 + int(90 * done / total),
                              'Movies: %d of %d' % (done, len(movies)))
        added = 0
        skipped = 0
        vodstack_urls = dict((row.get('id') or '', row.get('url') or '')
                             for row in vodstacks)
        for (source_id, _), meta in shows.items():
            if dialog.iscanceled():
                return None
            if source_id.startswith('vodstack:'):
                try:
                    vod = nuvio.Vod(vodstack_urls.get(source_id))
                except NuvioError:
                    skipped += 1
                else:
                    if show(meta, vod, shows_dir, vodstack_source=source_id):
                        added += 1
                    else:
                        skipped += 1
            elif show(meta, None, shows_dir, account_source=source_id):
                added += 1
            else:
                skipped += 1
            done += 1
            dialog.update(5 + int(90 * done / total),
                          'Shows: %d of %d' % (added + skipped, len(shows)))
        dialog.update(97, 'Starting the Kodi library scan...')
        _scan(root)
        return len(movies), added, skipped
    finally:
        dialog.close()


def sync():
    sources = []
    vodstacks = []
    service = None
    try:
        service = account.Account()
        sources = [row for row in service.sources()
                   if row.get('enabled') is not False and row.get('importVod') is not False]
        vodstacks = [row for row in account.vod_sources(service)
                     if row.get('type') == 'vodstack']
    except NuvioError:
        sources = []
        vodstacks = []
    if sources or vodstacks:
        return _sync_all(service, sources, vodstacks)
    if nuvio.setting('addon_url'):
        return _sync_vodstack()
    return None


def _sync_vodstack():
    vod = nuvio.Vod()
    root = nuvio.profile_path('library')
    dialog = xbmcgui.DialogProgress()
    dialog.create('RoosterTV', 'Reading the catalog...')
    try:
        movies = _collect(vod, 'movie', dialog)
        if movies is None:
            return None
        shows = _collect(vod, 'series', dialog)
        if shows is None:
            return None
        movies_dir = os.path.join(root, 'Movies')
        shows_dir = os.path.join(root, 'TV Shows')
        _reset(root)
        os.makedirs(movies_dir)
        os.makedirs(shows_dir)
        total = max(len(movies) + len(shows), 1)
        done = 0
        for meta in movies.values():
            if dialog.iscanceled():
                return None
            movie(meta, movies_dir)
            done += 1
            if done % 5 == 0:
                dialog.update(5 + int(90 * done / total),
                              'Movies: %d of %d' % (done, len(movies)))
        added = 0
        skipped = 0
        for meta in shows.values():
            if dialog.iscanceled():
                return None
            if show(meta, vod, shows_dir):
                added += 1
            else:
                skipped += 1
            done += 1
            dialog.update(5 + int(90 * done / total),
                          'Shows: %d of %d' % (added + skipped, len(shows)))
        dialog.update(97, 'Starting the Kodi library scan...')
        _scan(root)
        return len(movies), added, skipped
    finally:
        dialog.close()
