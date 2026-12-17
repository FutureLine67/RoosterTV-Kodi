# -*- coding: utf-8 -*-
"""Sports games and the channels that show them.

The feed is ESPN's public scoreboard, the same feed the RoosterTV backend
reads. Each game is matched to the account's channels by team name, team
abbreviation, or (for event leagues such as F1 and UFC) the event name.
"""

import calendar
import concurrent.futures
import json
import re
import time
import unicodedata
import urllib.parse

from resources.lib import nuvio
from resources.lib.nuvio import NuvioError

ESPN_BASE = 'https://site.api.espn.com/apis/site/v2/sports/'
CACHE_SECONDS = 300
TIMEOUT = 6
MAX_EVENTS = 80
MAX_LEAGUE_EVENTS = 30

# The same leagues the RoosterTV app and backend list.
LEAGUES = [
    {'id': 'football/nfl', 'sport': 'American football', 'name': 'NFL', 'short': 'NFL', 'kind': 'teams'},
    {'id': 'football/college-football', 'sport': 'American football', 'name': 'College Football', 'short': 'NCAAF', 'kind': 'teams'},
    {'id': 'football/cfl', 'sport': 'American football', 'name': 'CFL', 'short': 'CFL', 'kind': 'teams'},
    {'id': 'basketball/nba', 'sport': 'Basketball', 'name': 'NBA', 'short': 'NBA', 'kind': 'teams'},
    {'id': 'basketball/wnba', 'sport': 'Basketball', 'name': 'WNBA', 'short': 'WNBA', 'kind': 'teams'},
    {'id': 'basketball/mens-college-basketball', 'sport': 'Basketball', 'name': "Men's College Basketball", 'short': 'NCAAM', 'kind': 'teams'},
    {'id': 'basketball/womens-college-basketball', 'sport': 'Basketball', 'name': "Women's College Basketball", 'short': 'NCAAW', 'kind': 'teams'},
    {'id': 'basketball/nba-development', 'sport': 'Basketball', 'name': 'G League', 'short': 'G LEAGUE', 'kind': 'teams'},
    {'id': 'baseball/mlb', 'sport': 'Baseball', 'name': 'MLB', 'short': 'MLB', 'kind': 'teams'},
    {'id': 'hockey/nhl', 'sport': 'Hockey', 'name': 'NHL', 'short': 'NHL', 'kind': 'teams'},
    {'id': 'soccer/eng.1', 'sport': 'Football', 'name': 'Premier League', 'short': 'EPL', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/esp.1', 'sport': 'Football', 'name': 'LaLiga', 'short': 'LALIGA', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/ita.1', 'sport': 'Football', 'name': 'Serie A', 'short': 'SERIE A', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/ger.1', 'sport': 'Football', 'name': 'Bundesliga', 'short': 'BUNDES', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/fra.1', 'sport': 'Football', 'name': 'Ligue 1', 'short': 'LIGUE 1', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/uefa.champions', 'sport': 'Football', 'name': 'Champions League', 'short': 'UCL', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/usa.1', 'sport': 'Football', 'name': 'MLS', 'short': 'MLS', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/usa.nwsl', 'sport': 'Football', 'name': 'NWSL', 'short': 'NWSL', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/mex.1', 'sport': 'Football', 'name': 'Liga MX', 'short': 'LIGA MX', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/eng.2', 'sport': 'Football', 'name': 'Championship', 'short': 'EFL', 'kind': 'teams', 'home_first': True},
    {'id': 'soccer/sco.1', 'sport': 'Football', 'name': 'Scottish Premiership', 'short': 'SPFL', 'kind': 'teams', 'home_first': True},
    {'id': 'cricket/8048', 'sport': 'Cricket', 'name': 'Indian Premier League', 'short': 'IPL', 'kind': 'teams'},
    {'id': 'rugby/180659', 'sport': 'Rugby', 'name': 'Six Nations', 'short': '6N', 'kind': 'teams', 'home_first': True},
    {'id': 'rugby-league/3', 'sport': 'Rugby', 'name': 'NRL', 'short': 'NRL', 'kind': 'teams'},
    {'id': 'racing/f1', 'sport': 'Racing', 'name': 'Formula 1', 'short': 'F1', 'kind': 'event'},
    {'id': 'mma/ufc', 'sport': 'Fighting', 'name': 'UFC', 'short': 'UFC', 'kind': 'event'},
    {'id': 'tennis/atp', 'sport': 'Tennis', 'name': 'ATP', 'short': 'ATP', 'kind': 'event'},
    {'id': 'tennis/wta', 'sport': 'Tennis', 'name': 'WTA', 'short': 'WTA', 'kind': 'event'},
    {'id': 'golf/pga', 'sport': 'Golf', 'name': 'PGA Tour', 'short': 'PGA', 'kind': 'event'},
]

SPORT_ORDER = ['American football', 'Basketball', 'Hockey', 'Baseball', 'Football', 'Rugby',
               'Fighting', 'Racing', 'Golf', 'Tennis', 'Cricket']

GENERIC_EVENT_WORDS = {
    'grand', 'prix', 'championship', 'championships', 'open', 'classic', 'tour', 'the',
    'final', 'finals', 'race', 'series', 'invitational', 'masters', 'trophy', 'fight',
    'night', 'main', 'card', 'prelims', 'of', 'at', 'vs', 'v', 'and',
}

BAD_CHANNEL_WORDS = ('highlight', 'highlights', 'replay', 'replays', 'rerun', 'reruns',
                     'classic', 'vault', 'encore', 'condensed', '24 7')

BANNER_RUN = re.compile(r'([#=*~_\u25ac\u2501\u2500\u2022\u25a0\u25c6\u2605|\-])\1{2,}')


def _clean(value, limit=120):
    text = str(value or '').replace('\r', ' ').replace('\n', ' ').strip()
    return text[:limit]


def norm(value):
    """Lowercase text without accents or punctuation, with single spaces."""
    text = unicodedata.normalize('NFKD', str(value or ''))
    text = ''.join(char for char in text if not unicodedata.combining(char))
    text = text.lower().replace('&', ' and ').replace('+', ' plus ').replace('@', ' at ')
    text = re.sub(r"[^a-z0-9]+", ' ', text)
    return ' '.join(text.split())


def has_word(text, word):
    word = norm(word)
    if not word:
        return False
    return (' ' + word + ' ') in (' ' + text + ' ')


def is_banner(name):
    if BANNER_RUN.search(name or ''):
        return True
    letters = sum(1 for char in (name or '') if char.isalnum())
    return len(name or '') >= 6 and letters * 10 < len(name or '') * 4


def _web_url(value):
    text = str(value or '').strip()
    return text[:400] if text.lower().startswith('https://') else ''


def _side(competitor):
    team = competitor.get('team') or {}
    logo = _web_url(team.get('logo'))
    if not logo:
        for entry in team.get('logos') or []:
            logo = _web_url(entry.get('href') if isinstance(entry, dict) else entry)
            if logo:
                break
    records = competitor.get('records') or []
    record = ''
    for row in records:
        if isinstance(row, dict) and re.search(r'total|overall', '%s %s' % (row.get('type') or '', row.get('name') or ''), re.I):
            record = _clean(row.get('summary'), 24)
            break
    if not record and records and isinstance(records[0], dict):
        record = _clean(records[0].get('summary'), 24)
    return {
        'id': _clean(team.get('id'), 20),
        'name': _clean(team.get('shortDisplayName') or team.get('name') or team.get('displayName') or 'Team', 48),
        'full_name': _clean(team.get('displayName') or team.get('name'), 64),
        'abbr': _clean(team.get('abbreviation'), 6).upper(),
        'logo': logo,
        'score': _clean(competitor.get('score'), 8),
        'record': record,
        'winner': competitor.get('winner') is True,
    }


def _broadcasts(competition):
    names = []
    for entry in competition.get('broadcasts') or []:
        for name in entry.get('names') or []:
            if name and name not in names:
                names.append(name)
    return _clean(', '.join(names), 60)


def _status(event, competition):
    for source in (event.get('status'), competition.get('status')):
        kind = (source or {}).get('type') or {}
        detail = kind.get('shortDetail') or kind.get('detail') or ''
        if detail:
            return _clean(detail, 48)
    return ''


def _state(event, competition):
    for source in (event.get('status'), competition.get('status')):
        state = ((source or {}).get('type') or {}).get('state') or ''
        if state:
            return _clean(state, 8)
    return 'pre'


def _teams_event(raw, league):
    competition = (raw.get('competitions') or [{}])[0]
    home = None
    away = None
    for competitor in competition.get('competitors') or []:
        side = _side(competitor)
        if competitor.get('homeAway') == 'home' and home is None:
            home = side
        elif competitor.get('homeAway') != 'home' and away is None:
            away = side
        elif home is None:
            home = side
        elif away is None:
            away = side
    if not home or not away:
        return None
    title = ('%s v %s' % (home['name'], away['name'])) if league.get('home_first') \
        else ('%s at %s' % (away['name'], home['name']))
    return {
        'id': _clean(raw.get('id') or competition.get('id'), 40),
        'league_id': league['id'],
        'league': league['name'],
        'league_short': league['short'],
        'sport': league['sport'],
        'kind': 'teams',
        'start': _clean(raw.get('date') or competition.get('date'), 40),
        'state': _state(raw, competition),
        'status': _status(raw, competition),
        'title': title,
        'venue': _clean((competition.get('venue') or {}).get('fullName'), 80),
        'broadcast': _broadcasts(competition),
        'home': home,
        'away': away,
        'thumb': home.get('logo') or '',
    }


def _card_event(raw, league):
    competition = (raw.get('competitions') or [{}])[0]
    title = _clean(raw.get('name') or raw.get('shortName') or competition.get('name') or 'Event', 90)
    if not title:
        return None
    return {
        'id': _clean(raw.get('id') or competition.get('id'), 40),
        'league_id': league['id'],
        'league': league['name'],
        'league_short': league['short'],
        'sport': league['sport'],
        'kind': 'event',
        'start': _clean(raw.get('date') or competition.get('date'), 40),
        'state': _state(raw, competition),
        'status': _status(raw, competition),
        'title': title,
        'venue': _clean((competition.get('venue') or {}).get('fullName') or (raw.get('circuit') or {}).get('fullName'), 80),
        'broadcast': _broadcasts(competition),
        'home': None,
        'away': None,
        'thumb': '',
    }


def _read_league(league):
    query = urllib.parse.urlencode({'limit': '1000'})
    data = nuvio.fetch('%s%s/scoreboard?%s' % (ESPN_BASE, league['id'], query), timeout=TIMEOUT)
    events = []
    for raw in (data or {}).get('events') or []:
        event = _teams_event(raw, league) if league['kind'] == 'teams' else _card_event(raw, league)
        if event:
            events.append(event)
        if len(events) >= MAX_LEAGUE_EVENTS:
            break
    return {'id': league['id'], 'sport': league['sport'], 'name': league['name'],
            'short': league['short'], 'events': events}


def _parse_time(value):
    """Seconds since the epoch for an ESPN UTC time, or None."""
    text = str(value or '').strip()
    if not text:
        return None
    text = text.replace('Z', '')
    for fmt in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d'):
        try:
            return calendar.timegm(time.strptime(text, fmt))
        except ValueError:
            continue
    return None


def _cache_path():
    return nuvio.profile_path('sports-feed.json')


def _read_cache():
    try:
        with open(_cache_path(), 'r', encoding='utf-8') as handle:
            data = json.load(handle)
        if time.time() - float(data.get('time') or 0) <= CACHE_SECONDS:
            return data.get('feed')
    except Exception:
        pass
    return None


def _write_cache(feed):
    try:
        with open(_cache_path(), 'w', encoding='utf-8') as handle:
            json.dump({'time': time.time(), 'feed': feed}, handle)
    except Exception:
        pass


def feed():
    """The sports feed, cached for five minutes."""
    cached = _read_cache()
    if cached:
        return cached
    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(_read_league, league) for league in LEAGUES]
        for future in futures:
            try:
                results.append(future.result())
            except Exception:
                pass
    if not results:
        stale = None
        try:
            with open(_cache_path(), 'r', encoding='utf-8') as handle:
                stale = json.load(handle).get('feed')
        except Exception:
            pass
        if stale:
            return stale
        raise NuvioError('The sports feed is not available right now.')
    results.sort(key=lambda league: (
        SPORT_ORDER.index(league['sport']) if league['sport'] in SPORT_ORDER else 99,
        league['name'].lower(),
    ))
    data = {'feed': 'ESPN', 'updated': time.time(),
            'leagues': [league for league in results if league['events']]}
    _write_cache(data)
    return data


def events():
    """Live and upcoming games, live first."""
    now = time.time()
    rows = []
    for league in feed().get('leagues') or []:
        for event in league.get('events') or []:
            start = _parse_time(event.get('start'))
            if event.get('state') == 'post':
                if start and start < now - 6 * 3600:
                    continue
            elif start:
                if start < now - 8 * 3600 or start > now + 48 * 3600:
                    continue
            rows.append(event)
    rows.sort(key=lambda event: (
        {'in': 0, 'pre': 1, 'post': 2}.get(event.get('state'), 3),
        -(_parse_time(event.get('start')) or 0) if event.get('state') == 'post'
        else (_parse_time(event.get('start')) or 0),
    ))
    return rows[:MAX_EVENTS]


def find_event(event_id, league_id=''):
    for event in events():
        if event.get('id') == event_id and (not league_id or event.get('league_id') == league_id):
            return event
    raise NuvioError('This game is not in the sports feed any more.')


def event_label(event):
    state = event.get('state')
    prefix = '[LIVE] ' if state == 'in' else ('[FINAL] ' if state == 'post' else '')
    label = '%s%s \u2014 %s' % (prefix, event.get('title') or 'Game', event.get('league') or '')
    if state == 'pre':
        start = _parse_time(event.get('start'))
        if start:
            label += ' \u2014 ' + time.strftime('%a %H:%M', time.localtime(start))
    elif state == 'in' and event.get('status'):
        label += ' \u2014 ' + event['status']
    return label


def event_plot(event):
    lines = ['League: %s' % (event.get('league') or '')]
    if event.get('status'):
        lines.append('Status: %s' % event['status'])
    if event.get('venue'):
        lines.append('Venue: %s' % event['venue'])
    if event.get('broadcast'):
        lines.append('TV: %s' % event['broadcast'])
    home = event.get('home') or {}
    away = event.get('away') or {}
    if home.get('record') or away.get('record'):
        lines.append('Record: %s %s, %s %s' % (
            away.get('name') or '', away.get('record') or '',
            home.get('name') or '', home.get('record') or ''))
    return '\n'.join(lines)


def _side_hit(name, side):
    if not side:
        return False
    for key in ('name', 'full_name', 'abbr'):
        token = norm(side.get(key))
        if not token:
            continue
        if key == 'abbr' and len(token) < 3:
            continue
        if has_word(name, token):
            return True
    return False


def _event_words(event):
    words = [word for word in norm(event.get('title')).split()
             if len(word) >= 3 and word not in GENERIC_EVENT_WORDS]
    tokens = set(words)
    for first, second in zip(words, words[1:]):
        tokens.add(first + ' ' + second)
    return tokens


def _quality(name):
    if has_word(name, '4k') or has_word(name, 'uhd'):
        return 4
    if has_word(name, 'fhd') or has_word(name, '1080'):
        return 3
    if has_word(name, 'hd'):
        return 2
    if has_word(name, 'sd'):
        return 0
    return 1


def match_channels(event, channels):
    """Channels that show this game, best match first."""
    home = event.get('home')
    away = event.get('away')
    event_words = _event_words(event) if event.get('kind') == 'event' else set()
    league_word = norm(event.get('league_short')) if event.get('kind') == 'event' else ''
    found = []
    seen = set()
    for channel in channels or []:
        raw_name = channel.get('name') or ''
        if not raw_name or is_banner(raw_name):
            continue
        name = norm(raw_name.replace('+', ' plus ').replace('@', ' at '))
        if not name or any(has_word(name, word) for word in BAD_CHANNEL_WORDS):
            continue
        home_hit = _side_hit(name, home)
        away_hit = _side_hit(name, away)
        score = 0
        if home_hit and away_hit:
            score = 100
        elif home_hit or away_hit:
            score = 60
        elif event_words and any(has_word(name, word) for word in event_words):
            score = 50
        elif league_word and has_word(name, league_word):
            score = 30
        if not score:
            continue
        key = channel.get('content_id') or channel.get('stream_id') or channel.get('url') or raw_name
        if key in seen:
            continue
        seen.add(key)
        found.append((channel, score))
    found.sort(key=lambda row: (-row[1], -_quality(norm(row[0].get('name'))),
                                (row[0].get('name') or '').lower()))
    return found
