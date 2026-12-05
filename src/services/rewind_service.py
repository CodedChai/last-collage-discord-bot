"""Rewind: the group's year in music, as ten image cards posted on Christmas morning.

Fetching and number-crunching live here; drawing lives in utils/rewind_cards.py.
Every stat is computed per Discord channel group from Last.fm weekly charts
over the calendar year (user.getTopX with period=12month is a rolling window,
so it can't give a clean January-to-December year).
"""

import asyncio
import calendar
import collections
import datetime
import logging
import statistics
import time
from dataclasses import dataclass, field
from typing import Optional, Protocol

from services.summary_service import UserListeningData, compute_pair_overlap

logger = logging.getLogger("lastfm_collage_bot.rewind_service")

KINDS = ("artist", "album", "track")
MONTH_ABBR = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
MONTH_NAMES = list(calendar.month_name)[1:]

# Last.fm's grey star image; treat it as "no art".
PLACEHOLDER_IMAGE_ID = "2a96cbd8b46e442fc41c2b86b821562f"

MEGA_COLLAGE_SIZE = 49
MEGA_CANDIDATES = 150
MAINSTREAM_TOP_ARTISTS = 20
DEEPEST_CUT_MIN_PLAYS = 25
DEEPEST_CUT_ARTISTS_PER_USER = 60
DEEPEST_CUT_ART_TRIES = 10
# Plays of an artist this year that count as "into" them, for patient zero and trendsetter.
# Counted week by week to find the spread, then day by day within the week for the card.
ADOPT_PLAYS = 5
WEEK_SECONDS = 7 * 24 * 3600
# More plays than this last year means the artist wasn't new to that person.
PRIOR_YEAR_PLAYS = 5
PATIENT_ZERO_MIN_PEOPLE = 3
TOP_ARTIST_MIN_PLAYS = 3
UNLIKELY_MIN_PLAYS = 5
# Unlikely overlap looks at this share of pairs, least in sync first.
UNLIKELY_PAIR_SHARE = 1 / 3
MIN_GROUP_SIZE = 2

Key = str | tuple[str, str]


def norm(s: str) -> str:
    return s.casefold().strip()


def best_image(images) -> Optional[str]:
    """Largest real image URL from a Last.fm image list."""
    for img in reversed(images or []):
        url = img.get("#text") if isinstance(img, dict) else None
        if url and PLACEHOLDER_IMAGE_ID not in url:
            return url
    return None


# --- data containers ---


@dataclass
class Member:
    lastfm_username: str
    display_name: str
    avatar_url: Optional[str] = None


@dataclass
class UserYear:
    """One person's calendar year, by month. Keys are casefolded."""

    member: Member
    monthly: dict[str, list[collections.Counter]]
    names: dict[tuple[str, Key], object] = field(default_factory=dict)
    album_images: dict[tuple[str, str], str] = field(default_factory=dict)
    prior_artists: dict[str, int] = field(default_factory=dict)
    # Artist plays per week, weeks counted from Jan 1 (see week_start).
    weekly_artists: list[collections.Counter] = field(default_factory=list)

    def year(self, kind: str) -> collections.Counter:
        total = collections.Counter()
        for month in self.monthly[kind]:
            total.update(month)
        return total

    @property
    def scrobbles(self) -> int:
        return sum(self.year("track").values())


@dataclass
class Art:
    """An item with cover art; img may be None when Last.fm has none anywhere."""

    img: Optional[str]


@dataclass
class MegaAlbum(Art):
    artist: str
    album: str
    owner: int


@dataclass
class Duo:
    a: int
    b: int
    score: float
    reasons: list[str]


@dataclass
class Anthem(Art):
    artist: str
    track: str
    listeners: list[int]
    plays: int


@dataclass
class TopArtist(Art):
    name: str
    listeners: int
    plays: int


@dataclass
class DeepestCut(Art):
    artist: str
    listeners: int
    plays: int
    who: int


@dataclass
class PatientZero(Art):
    artist: str
    zero: int
    day: int  # days since Jan 1
    followers: list[tuple[int, int]]  # (day, person), in the order they caught it
    plays: int


@dataclass
class Trendsetter:
    who: int
    artists: list[str]


@dataclass
class UnlikelyOverlap(Art):
    a: int
    b: int
    score: float
    kind: str  # "track" or "artist"
    artist: str
    title: str
    plays_a: int
    plays_b: int


@dataclass
class MonthTop(Art):
    month: int
    artist: str
    track: str
    listeners: int
    plays: int


@dataclass
class PassItOn(Art):
    who: int
    artist: str
    track: str
    plays: int


@dataclass
class RewindData:
    year: int
    members: list[Member]
    scrobbles: list[int]
    matrix: list[list[float]]
    duo: Duo
    glue: int
    wild_card: int
    mega: list[MegaAlbum]
    anthem: Optional[Anthem]
    top_artists: list[TopArtist]
    mainstream: list[float]
    patient_zero: Optional[PatientZero]
    trendsetter: Optional[Trendsetter]
    unlikely: Optional[UnlikelyOverlap]
    deepest: Optional[DeepestCut]
    time_capsule: list[Optional[MonthTop]]
    pass_it_on: list[PassItOn]


class Lookup(Protocol):
    """Per-item Last.fm lookups the stats need. Faked in tests."""

    async def artist_listeners(self, artist: str) -> Optional[int]: ...
    async def track_image(self, artist: str, track: str) -> Optional[str]: ...
    async def album_image(self, artist: str, album: str) -> Optional[str]: ...
    async def artist_album_image(self, artist: str) -> Optional[str]: ...
    async def daily_artist_plays(self, username: str, artist: str, week: int) -> Optional[list[int]]: ...


# --- fetching ---


def day_date(year: int, day: int) -> datetime.date:
    return datetime.date(year, 1, 1) + datetime.timedelta(days=day)


def week_start(year: int, week: int) -> datetime.date:
    return datetime.date(year, 1, 1) + datetime.timedelta(weeks=week)


def week_ranges(year: int, now: datetime.datetime) -> list[tuple[int, int, int]]:
    """(week index, from, to) unix ranges for each week of `year` that has started."""
    now_ts = int(now.timestamp())
    first = calendar.timegm((year, 1, 1, 0, 0, 0))
    end_of_year = calendar.timegm((year + 1, 1, 1, 0, 0, 0))
    out = []
    week = 0
    while (start := first + week * WEEK_SECONDS) < min(now_ts, end_of_year):
        out.append((week, start, min(start + WEEK_SECONDS, now_ts, end_of_year)))
        week += 1
    return out


def month_ranges(year: int, now: datetime.datetime) -> list[tuple[int, int, int]]:
    """(month index, from, to) unix ranges for each month of `year` that has started."""
    now_ts = int(now.timestamp())
    out = []
    for m in range(1, 13):
        start = calendar.timegm((year, m, 1, 0, 0, 0))
        if start >= now_ts:
            break
        end = calendar.timegm((year + (m == 12), m % 12 + 1, 1, 0, 0, 0))
        out.append((m - 1, start, min(end, now_ts)))
    return out


def _chart_items(data: Optional[dict], kind: str) -> list[dict]:
    items = (data or {}).get(f"weekly{kind}chart", {}).get(kind, [])
    return [items] if isinstance(items, dict) else items


def parse_month(user: UserYear, month: int, kind: str, data: Optional[dict]) -> None:
    counter = user.monthly[kind][month]
    for item in _chart_items(data, kind):
        plays = int(item.get("playcount", 0))
        if kind == "artist":
            key = norm(item["name"])
            user.names.setdefault(("artist", key), item["name"])
        else:
            artist = item["artist"]["#text"]
            key = (norm(artist), norm(item["name"]))
            user.names.setdefault((kind, key), (artist, item["name"]))
            user.names.setdefault(("artist", key[0]), artist)
        counter[key] += plays


# Last.fm's terms allow 5 requests/second per IP averaged over 5 minutes. Rewind
# makes about a thousand calls per group, so it paces itself below that.
MAX_REQUESTS_PER_SECOND = 4


class RewindIncomplete(Exception):
    """Core listening data couldn't be fetched, so the stats would be wrong."""


# Last.fm error for a username that doesn't exist (e.g. renamed account).
LASTFM_USER_NOT_FOUND = 6


class RatePacer:
    """Spaces calls at least 1/rate seconds apart, across all tasks sharing it."""

    def __init__(self, rate: float, clock=time.monotonic, sleep=asyncio.sleep):
        self.interval = 1 / rate
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = self._clock()
            if now < self._next:
                await self._sleep(self._next - now)
                now = self._next
            self._next = now + self.interval


class LastFmFetcher:
    """Pulls everything Rewind needs from Last.fm, caching per run and pacing requests."""

    def __init__(self, session, year: int, now: Optional[datetime.datetime] = None, concurrency: int = 4):
        from services.lastfm_service import fetch_lastfm_json

        self._fetch = fetch_lastfm_json
        self.session = session
        self.year = year
        self.now = now or datetime.datetime.now(datetime.timezone.utc)
        self._sem = asyncio.Semaphore(concurrency)
        self._pacer = RatePacer(MAX_REQUESTS_PER_SECOND)
        self._cache: dict[tuple, object] = {}
        self._users: dict[str, UserYear] = {}
        # Listening-history calls that failed even after retries. Any of these
        # makes the stats wrong, so a strict build refuses to continue.
        self.core_failures: list[str] = []
        self.missing_users: set[str] = set()

    async def _get(self, core: bool = False, **params) -> Optional[dict]:
        key = tuple(sorted(params.items()))
        if key in self._cache:
            return self._cache[key]
        async with self._sem:
            await self._pacer.wait()
            try:
                data = await self._fetch(self.session, params)
            except Exception as e:
                logger.warning(f"Rewind: {params.get('method')} failed for {params}: {e}")
                data = None
                if getattr(e, "code", None) == LASTFM_USER_NOT_FOUND and params.get("user"):
                    self.missing_users.add(params["user"])
                elif core:
                    self.core_failures.append(f"{params.get('method')} for {params.get('user')}: {e}")
        self._cache[key] = data
        return data

    async def user_year(self, member: Member) -> UserYear:
        uname = norm(member.lastfm_username)
        if uname in self._users:
            cached = self._users[uname]
            return UserYear(member, cached.monthly, cached.names, cached.album_images, cached.prior_artists,
                            cached.weekly_artists)
        user = UserYear(member, {k: [collections.Counter() for _ in range(12)] for k in KINDS})
        ranges = month_ranges(self.year, self.now)
        weeks = week_ranges(self.year, self.now)
        user.weekly_artists = [collections.Counter() for _ in weeks]

        async def week(w, start, end):
            data = await self._get(
                core=True,
                method="user.getweeklyartistchart", user=member.lastfm_username, **{"from": start, "to": end}
            )
            for a in _chart_items(data, "artist"):
                user.weekly_artists[w][norm(a["name"])] += int(a.get("playcount", 0))

        async def month(kind, m, start, end):
            data = await self._get(
                core=True,
                method=f"user.getweekly{kind}chart", user=member.lastfm_username, **{"from": start, "to": end}
            )
            parse_month(user, m, kind, data)

        async def prior():
            data = await self._get(
                core=True,
                method="user.getweeklyartistchart",
                user=member.lastfm_username,
                **{
                    "from": calendar.timegm((self.year - 1, 1, 1, 0, 0, 0)),
                    "to": calendar.timegm((self.year, 1, 1, 0, 0, 0)),
                },
            )
            user.prior_artists = {
                norm(a["name"]): int(a.get("playcount", 0)) for a in _chart_items(data, "artist")
            }

        async def top_albums():
            data = await self._get(
                method="user.gettopalbums", user=member.lastfm_username, period="12month", limit=200
            )
            for a in (data or {}).get("topalbums", {}).get("album", []):
                img = best_image(a.get("image"))
                if img:
                    user.album_images[(norm(a["artist"]["name"]), norm(a["name"]))] = img

        await asyncio.gather(
            *(month(k, m, s, e) for m, s, e in ranges for k in KINDS),
            *(week(w, s, e) for w, s, e in weeks),
            prior(),
            top_albums(),
        )
        self._users[uname] = user
        return user

    async def artist_listeners(self, artist: str) -> Optional[int]:
        data = await self._get(method="artist.getinfo", artist=artist, autocorrect=1)
        try:
            return int(data["artist"]["stats"]["listeners"])
        except (TypeError, KeyError, ValueError):
            return None

    async def track_image(self, artist: str, track: str) -> Optional[str]:
        data = await self._get(method="track.getinfo", artist=artist, track=track, autocorrect=1)
        try:
            return best_image(data["track"]["album"]["image"])
        except (TypeError, KeyError):
            return None

    async def album_image(self, artist: str, album: str) -> Optional[str]:
        data = await self._get(method="album.getinfo", artist=artist, album=album, autocorrect=1)
        try:
            return best_image(data["album"]["image"])
        except (TypeError, KeyError):
            return None

    async def daily_artist_plays(self, username: str, artist: str, week: int) -> Optional[list[int]]:
        """Plays of one artist on each day of a week, or None if any day failed."""
        start = calendar.timegm((self.year, 1, 1, 0, 0, 0)) + week * WEEK_SECONDS
        days = await asyncio.gather(*(
            self._get(method="user.getweeklyartistchart", user=username,
                      **{"from": start + d * 86400, "to": start + (d + 1) * 86400})
            for d in range(7)
        ))
        if any(day is None for day in days):
            return None
        key = norm(artist)
        return [
            sum(int(a.get("playcount", 0)) for a in _chart_items(day, "artist") if norm(a["name"]) == key)
            for day in days
        ]

    async def artist_album_image(self, artist: str) -> Optional[str]:
        """Cover of the artist's most popular album on Last.fm with real art."""
        data = await self._get(method="artist.gettopalbums", artist=artist, autocorrect=1, limit=10)
        try:
            albums = data["topalbums"]["album"]
        except (TypeError, KeyError):
            return None
        for album in albums if isinstance(albums, list) else [albums]:
            if img := best_image(album.get("image")):
                return img
        return None


# --- stats ---


def _listening_data(u: UserYear) -> UserListeningData:
    artists, albums, tracks = u.year("artist"), u.year("album"), u.year("track")
    return UserListeningData(
        display_name=u.member.display_name,
        artists=set(artists),
        albums=set(albums),
        tracks=dict(tracks),
        artist_plays=dict(artists),
        album_plays=dict(albums),
        lastfm_username=u.member.lastfm_username,
    )


def _first_adoption(u: UserYear, artist: str) -> Optional[int]:
    """The week this person's plays of the artist this year reached ADOPT_PLAYS."""
    total = 0
    for w, counter in enumerate(u.weekly_artists):
        total += counter[artist]
        if total >= ADOPT_PLAYS:
            return w
    return None


def _new_artists(users: list[UserYear]) -> set[str]:
    """Artists nobody in the group was already into last year."""
    every = set().union(*(set(u.year("artist")) for u in users))
    return {a for a in every if all(u.prior_artists.get(a, 0) < PRIOR_YEAR_PLAYS for u in users)}


async def adoption_day(u: UserYear, artist: str, week: int, lookup: Lookup) -> int:
    """Narrow an adoption week down to the day, using daily charts for that one week."""
    before = sum(c[artist] for c in u.weekly_artists[:week])
    daily = await lookup.daily_artist_plays(u.member.lastfm_username, artist, week)
    if daily:
        total = before
        for d, plays in enumerate(daily):
            total += plays
            if total >= ADOPT_PLAYS:
                return week * 7 + d
    return week * 7


def spreads(users: list[UserYear]) -> list[tuple[str, int, int, list[tuple[int, int]]]]:
    """(artist, patient zero, week, followers) for artists one person got into first."""
    out = []
    for artist in _new_artists(users):
        first = {i: m for i, u in enumerate(users) if (m := _first_adoption(u, artist)) is not None}
        if len(first) < 2:
            continue
        start = min(first.values())
        zeros = [i for i, m in first.items() if m == start]
        if len(zeros) != 1:
            continue
        followers = sorted((m, i) for i, m in first.items() if m > start)
        if followers:
            out.append((artist, zeros[0], start, followers))
    return out


class _Names:
    def __init__(self, users: list[UserYear]):
        self.map: dict = {}
        for u in users:
            for k, v in u.names.items():
                self.map.setdefault(k, v)

    def artist(self, key: str) -> str:
        return self.map.get(("artist", key), key)

    def pair(self, kind: str, key: tuple[str, str]) -> tuple[str, str]:
        return self.map.get((kind, key), key)


async def compute_rewind(year: int, users: list[UserYear], lookup: Lookup) -> RewindData:
    n = len(users)
    names = _Names(users)
    years = {k: [u.year(k) for u in users] for k in KINDS}
    album_images: dict[tuple[str, str], str] = {}
    for u in users:
        album_images.update(u.album_images)

    async def album_art(key: tuple[str, str]) -> Optional[str]:
        if key in album_images:
            return album_images[key]
        img = await lookup.album_image(*names.pair("album", key))
        if img:
            album_images[key] = img
        return img

    async def artist_art(artist: str) -> Optional[str]:
        """Cover of the group's most played album by this artist."""
        albums = collections.Counter()
        for counter in years["album"]:
            for key, plays in counter.items():
                if key[0] == artist:
                    albums[key] += plays
        for key, _ in albums.most_common(5):
            if img := await album_art(key):
                return img
        return await lookup.artist_album_image(names.artist(artist))

    async def track_art(key: tuple[str, str]) -> Optional[str]:
        img = await lookup.track_image(*names.pair("track", key))
        return img or await artist_art(key[0])

    # In sync, using the weekly summary's scoring over the whole year.
    listening = [_listening_data(u) for u in users]
    matrix = [[0.0] * n for _ in range(n)]
    reasons = {}
    for i in range(n):
        for j in range(i + 1, n):
            po = compute_pair_overlap(listening[i], listening[j])
            matrix[i][j] = matrix[j][i] = round(po.score * 100, 1)
            reasons[(i, j)] = [h.artist for h in po.highlights]
    pairs = sorted(((matrix[i][j], i, j) for i in range(n) for j in range(i + 1, n)), key=lambda p: (-p[0], p[1], p[2]))
    top_score, da, db = pairs[0]
    duo = Duo(da, db, top_score, [names.artist(r) for r in reasons[(da, db)]])
    avg = [sum(matrix[i][j] for j in range(n) if j != i) / (n - 1) for i in range(n)]
    glue = max(range(n), key=lambda i: avg[i])
    wild_card = min(range(n), key=lambda i: avg[i])

    # Mega collage: each person's play share summed, so heavy listeners don't drown everyone out.
    share = collections.Counter()
    owner: dict = {}
    for i, counter in enumerate(years["album"]):
        total = sum(counter.values()) or 1
        for key, plays in counter.items():
            if not key[1] or key[1] == "(null)":
                continue
            share[key] += plays / total
            if key not in owner or plays > owner[key][1]:
                owner[key] = (i, plays)
    mega = []
    for key, _ in share.most_common(MEGA_CANDIDATES):
        if img := await album_art(key):
            artist, album = names.pair("album", key)
            mega.append(MegaAlbum(img=img, artist=artist, album=album, owner=owner[key][0]))
        if len(mega) == MEGA_COLLAGE_SIZE:
            break

    # Group favorites: most people first (1+ play), then combined plays.
    track_people = collections.defaultdict(lambda: [set(), 0])
    for i, counter in enumerate(years["track"]):
        for key, plays in counter.items():
            track_people[key][0].add(i)
            track_people[key][1] += plays
    anthem = None
    if track_people:
        key, (people, plays) = min(track_people.items(), key=lambda kv: (-len(kv[1][0]), -kv[1][1], kv[0]))
        if len(people) >= 2:
            artist, track = names.pair("track", key)
            anthem = Anthem(img=await track_art(key), artist=artist, track=track, listeners=sorted(people), plays=plays)

    artist_people = collections.defaultdict(lambda: [set(), 0])
    for i, counter in enumerate(years["artist"]):
        for key, plays in counter.items():
            artist_people[key][1] += plays
            if plays >= TOP_ARTIST_MIN_PLAYS:
                artist_people[key][0].add(i)
    top_artists = []
    for key, (people, plays) in sorted(artist_people.items(), key=lambda kv: (-len(kv[1][0]), -kv[1][1], kv[0]))[:5]:
        if len(people) < 2:
            break
        top_artists.append(TopArtist(img=await artist_art(key), name=names.artist(key), listeners=len(people), plays=plays))

    # Mainstream meter: median Last.fm listeners of each person's top artists.
    mainstream = []
    for counter in years["artist"]:
        listeners = [
            v for key, _ in counter.most_common(MAINSTREAM_TOP_ARTISTS)
            if (v := await lookup.artist_listeners(names.artist(key)))
        ]
        mainstream.append(float(statistics.median(listeners)) if listeners else 0.0)

    # Deepest cut: the least-known artist someone played a lot.
    deepest_candidates = []
    for i, counter in enumerate(years["artist"]):
        for key, plays in counter.most_common(DEEPEST_CUT_ARTISTS_PER_USER):
            if plays < DEEPEST_CUT_MIN_PLAYS:
                break
            if (listeners := await lookup.artist_listeners(names.artist(key))):
                deepest_candidates.append((listeners, -plays, i, key))
    deepest = None
    # Prefer the most obscure artist that has cover art; fall back to the most obscure overall.
    for listeners, neg_plays, who, key in sorted(deepest_candidates)[:DEEPEST_CUT_ART_TRIES]:
        if img := await artist_art(key):
            deepest = DeepestCut(img=img, artist=names.artist(key), listeners=listeners, plays=-neg_plays, who=who)
            break
    if deepest is None and deepest_candidates:
        listeners, neg_plays, who, key = min(deepest_candidates)
        deepest = DeepestCut(img=None, artist=names.artist(key), listeners=listeners, plays=-neg_plays, who=who)

    # Patient zero and trendsetter.
    all_spreads = spreads(users)
    patient_zero = None
    big = [s for s in all_spreads if len(s[3]) + 1 >= PATIENT_ZERO_MIN_PEOPLE]
    if big:
        artist, zero, week, followers = max(
            big, key=lambda s: (len(s[3]), s[2] > 0, artist_people[s[0]][1], s[0])
        )
        # Weeks pick the spread; daily charts for each person's week give the exact day and order.
        days = await asyncio.gather(
            *(adoption_day(users[i], artist, w, lookup) for w, i in [(week, zero), *followers])
        )
        zero_day = days[0]
        ordered = sorted(
            ((max(day, zero_day), i) for day, (_, i) in zip(days[1:], followers)),
            key=lambda p: (p[0], p[1]),
        )
        patient_zero = PatientZero(
            img=await artist_art(artist), artist=names.artist(artist), zero=zero, day=zero_day,
            followers=ordered, plays=artist_people[artist][1],
        )
    trendsetter = None
    started = collections.defaultdict(list)
    for artist, zero, _week, followers in all_spreads:
        started[zero].append((len(followers), artist_people[artist][1], artist))
    if started:
        who, items = max(
            started.items(),
            key=lambda kv: (len(kv[1]), sum(f for f, _, _ in kv[1]), sum(p for _, p, _ in kv[1]), -kv[0]),
        )
        items.sort(reverse=True)
        trendsetter = Trendsetter(who=who, artists=[names.artist(a) for _, _, a in items])

    # Unlikely overlap: among the least in-sync pairs, the song both played most.
    low = sorted(pairs, key=lambda p: (p[0], p[1], p[2]))[: max(1, round(len(pairs) * UNLIKELY_PAIR_SHARE))]
    unlikely = None
    for kind in ("track", "artist"):
        best = None
        for score, i, j in low:
            a_plays, b_plays = years[kind][i], years[kind][j]
            for key in set(a_plays) & set(b_plays):
                cand = (min(a_plays[key], b_plays[key]), -score, -i, -j, key)
                if best is None or cand[:4] > best[:4]:
                    best = cand
        if best and (best[0] >= UNLIKELY_MIN_PLAYS or kind == "artist"):
            _, neg_score, ni, nj, key = best
            i, j = -ni, -nj
            if kind == "track":
                artist, title = names.pair("track", key)
                img = await track_art(key)
            else:
                artist = title = names.artist(key)
                img = await artist_art(key)
            unlikely = UnlikelyOverlap(
                img=img, a=i, b=j, score=-neg_score, kind=kind, artist=artist, title=title,
                plays_a=years[kind][i][key], plays_b=years[kind][j][key],
            )
            break

    # Time capsule: the group's top song each month.
    time_capsule: list[Optional[MonthTop]] = []
    for m in range(12):
        month_tracks = collections.defaultdict(lambda: [0, 0])
        for u in users:
            for key, plays in u.monthly["track"][m].items():
                month_tracks[key][0] += 1
                month_tracks[key][1] += plays
        if not month_tracks:
            time_capsule.append(None)
            continue
        key, (people, plays) = min(month_tracks.items(), key=lambda kv: (-kv[1][0], -kv[1][1], kv[0]))
        artist, track = names.pair("track", key)
        time_capsule.append(MonthTop(img=await track_art(key), month=m, artist=artist, track=track, listeners=people, plays=plays))

    # Pass it on: each person's most played song by an artist nobody else played.
    pass_it_on = []
    for i, counter in enumerate(years["track"]):
        others = set().union(*(set(c) for j, c in enumerate(years["artist"]) if j != i))
        for key, plays in sorted(counter.items(), key=lambda kv: (-kv[1], kv[0])):
            if key[0] not in others:
                artist, track = names.pair("track", key)
                pass_it_on.append(PassItOn(img=await track_art(key), who=i, artist=artist, track=track, plays=plays))
                break

    return RewindData(
        year=year,
        members=[u.member for u in users],
        scrobbles=[u.scrobbles for u in users],
        matrix=matrix,
        duo=duo,
        glue=glue,
        wild_card=wild_card,
        mega=mega,
        anthem=anthem,
        top_artists=top_artists,
        mainstream=mainstream,
        patient_zero=patient_zero,
        trendsetter=trendsetter,
        unlikely=unlikely,
        deepest=deepest,
        time_capsule=time_capsule,
        pass_it_on=pass_it_on,
    )


async def build_rewind(
    session, year: int, members: list[Member], now: Optional[datetime.datetime] = None, strict: bool = True,
) -> Optional[RewindData]:
    """Fetch and compute a group's Rewind. None if fewer than two people have listens.

    Strict (the default) raises RewindIncomplete when any listening-history call
    failed after its retries, rather than quietly computing stats without it.
    A username Last.fm doesn't know is skipped, not treated as a failure.
    """
    fetcher = LastFmFetcher(session, year, now)
    users = await asyncio.gather(*(fetcher.user_year(m) for m in members))
    if fetcher.missing_users:
        logger.warning(f"Rewind: skipping unknown Last.fm users {sorted(fetcher.missing_users)}")
    if strict and fetcher.core_failures:
        failures = fetcher.core_failures
        raise RewindIncomplete(
            f"{len(failures)} Last.fm listening-history call(s) failed, e.g. {failures[0]}"
        )
    users = [u for u in users if u.scrobbles > 0]
    if len(users) < MIN_GROUP_SIZE:
        return None
    return await compute_rewind(year, users, fetcher)
