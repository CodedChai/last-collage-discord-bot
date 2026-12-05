import asyncio
import collections
import datetime
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from services.rewind_service import (
    KINDS,
    Member,
    UserYear,
    best_image,
    compute_rewind,
    month_ranges,
    parse_month,
    spreads,
)


def month_week(m):
    return (datetime.date(2026, m + 1, 1) - datetime.date(2026, 1, 1)).days // 7


def make_user(name, months=None, prior=None, album_images=None):
    """months: {month index: {"artist": {...}, "track": {(artist, track): n}, "album": {...}}}"""
    u = UserYear(Member(name, name.title()), {k: [collections.Counter() for _ in range(12)] for k in KINDS})
    for m, kinds in (months or {}).items():
        for kind, items in kinds.items():
            for key, plays in items.items():
                u.monthly[kind][m][key] += plays
                if kind == "artist":
                    u.names[("artist", key)] = key.title()
                else:
                    u.names[(kind, key)] = (key[0].title(), key[1].title())
                    u.names.setdefault(("artist", key[0]), key[0].title())
    # Weekly artist plays: each month's plays land in that month's first week.
    u.weekly_artists = [collections.Counter() for _ in range(53)]
    for m, counter in enumerate(u.monthly["artist"]):
        u.weekly_artists[month_week(m)].update(counter)
    u.prior_artists = prior or {}
    u.album_images = album_images or {}
    return u


class FakeLookup:
    def __init__(self, listeners=None):
        self.listeners = listeners or {}

    async def artist_listeners(self, artist):
        return self.listeners.get(artist.casefold(), 1_000_000)

    async def track_image(self, artist, track):
        return f"https://img/track/{artist}/{track}"

    async def album_image(self, artist, album):
        return f"https://img/album/{artist}/{album}"

    async def daily_artist_plays(self, username, artist, week):
        return getattr(self, "daily", {}).get((username, artist, week))

    async def artist_album_image(self, artist):
        return f"https://img/artist/{artist}"


def listens(artist, track, album, n):
    return {"artist": {artist: n}, "track": {(artist, track): n}, "album": {(artist, album): n}}


def merge(*parts):
    out = {"artist": collections.Counter(), "track": collections.Counter(), "album": collections.Counter()}
    for p in parts:
        for k, v in p.items():
            out[k].update(v)
    return out


def test_month_ranges_stop_at_now():
    now = datetime.datetime(2026, 3, 10, tzinfo=datetime.timezone.utc)
    ranges = month_ranges(2026, now)
    assert [m for m, _, _ in ranges] == [0, 1, 2]
    assert ranges[-1][2] == int(now.timestamp())


def test_parse_month_casefolds_and_keeps_display_names():
    u = make_user("a")
    data = {"weeklytrackchart": {"track": [
        {"artist": {"#text": "TWICE"}, "name": "The Feels", "playcount": "3"},
        {"artist": {"#text": "twice"}, "name": "the feels", "playcount": "2"},
    ]}}
    parse_month(u, 0, "track", data)
    assert u.monthly["track"][0][("twice", "the feels")] == 5
    assert u.names[("track", ("twice", "the feels"))] == ("TWICE", "The Feels")


def test_best_image_skips_placeholder():
    imgs = [{"#text": "https://x/a.png"}, {"#text": "https://x/2a96cbd8b46e442fc41c2b86b821562f.png"}]
    assert best_image(imgs) == "https://x/a.png"
    assert best_image([]) is None


def test_spreads_finds_patient_zero_and_skips_last_years_artists():
    a = make_user("a", {1: {"artist": {"tmbg": 9, "old": 9}}})
    b = make_user("b", {4: {"artist": {"tmbg": 6, "old": 9}}})
    c = make_user("c", {9: {"artist": {"tmbg": 5}}}, prior={"old": 50})
    found = {s[0]: s for s in spreads([a, b, c])}
    assert "old" not in found
    artist, zero, month, followers = found["tmbg"]
    assert (zero, month, followers) == (0, month_week(1), [(month_week(4), 1), (month_week(9), 2)])


def test_adoption_counts_plays_across_weeks():
    # Two plays in March and three in December add up to five, so c catches it in December.
    a = make_user("a", {1: {"artist": {"tmbg": 9}}})
    b = make_user("b", {4: {"artist": {"tmbg": 6}}})
    c = make_user("c", {2: {"artist": {"tmbg": 2}}, 11: {"artist": {"tmbg": 3}}})
    artist, zero, week, followers = {s[0]: s for s in spreads([a, b, c])}["tmbg"]
    assert followers == [(month_week(4), 1), (month_week(11), 2)]


def test_week_ranges_cover_the_year_so_far():
    from services.rewind_service import week_ranges, week_start

    now = datetime.datetime(2026, 1, 20, tzinfo=datetime.timezone.utc)
    ranges = week_ranges(2026, now)
    assert [w for w, _, _ in ranges] == [0, 1, 2]
    assert ranges[-1][2] == int(now.timestamp())
    assert week_start(2026, 2) == datetime.date(2026, 1, 15)


@pytest.mark.asyncio
async def test_compute_rewind_end_to_end():
    shared = listens("magdalena bay", "secrets", "imaginal disk", 10)
    a = make_user("a", {0: merge(shared, listens("niche", "deep", "rare", 40)), 2: {"artist": {"tmbg": 6}}})
    b = make_user("b", {0: merge(shared, listens("pop", "hit", "big", 30)), 5: {"artist": {"tmbg": 6}}})
    c = make_user("c", {1: merge(listens("magdalena bay", "secrets", "imaginal disk", 6), listens("pop", "hit", "big", 8)),
                        8: {"artist": {"tmbg": 7}}})
    data = await compute_rewind(2026, [a, b, c], FakeLookup({"niche": 120}))

    assert len(data.matrix) == 3 and data.matrix[0][1] == data.matrix[1][0]
    assert data.anthem.track == "Secrets" and data.anthem.listeners == [0, 1, 2]
    assert data.top_artists[0].name == "Magdalena Bay"
    assert data.deepest.artist == "Niche" and data.deepest.who == 0 and data.deepest.listeners == 120
    assert data.patient_zero.artist == "Tmbg" and data.patient_zero.zero == 0
    assert data.trendsetter.who == 0
    assert data.time_capsule[0].track == "Secrets" and data.time_capsule[3] is None
    # "Deep" by Niche is only a's, "Hit" by Pop is shared, so b has nothing to pass on.
    assert [(p.who, p.track) for p in data.pass_it_on] == [(0, "Deep")]
    assert all(m.img for m in data.mega)


@pytest.mark.asyncio
async def test_unlikely_overlap_needs_real_plays_or_falls_back_to_artist():
    a = make_user("a", {0: merge(listens("x", "song", "lp", 1), listens("only a", "s", "l", 50))})
    b = make_user("b", {0: merge(listens("x", "song", "lp", 1), listens("only b", "s", "l", 50))})
    c = make_user("c", {0: merge(listens("only a", "s", "l", 30), listens("only b", "s", "l", 30))})
    data = await compute_rewind(2026, [a, b, c], FakeLookup())
    u = data.unlikely
    assert u is not None
    # One shared play each is too thin for a song, so it names the shared artist instead.
    assert u.kind == "artist" and {u.a, u.b} == {0, 1}


def test_adoption_day_narrows_the_week():
    from services.rewind_service import adoption_day

    u = make_user("a", {1: {"artist": {"tmbg": 9}}})
    w = month_week(1)
    lookup = FakeLookup()
    lookup.daily = {("a", "tmbg", w): [0, 2, 0, 4, 3, 0, 0]}
    assert asyncio.run(adoption_day(u, "tmbg", w, lookup)) == w * 7 + 3
    # No daily data: fall back to the start of the week.
    assert asyncio.run(adoption_day(u, "tmbg", w, FakeLookup())) == w * 7


def test_rate_pacer_spaces_calls():
    from services.rewind_service import RatePacer

    clock = [0.0]
    slept = []

    async def fake_sleep(sec):
        slept.append(sec)
        clock[0] += sec

    pacer = RatePacer(4, clock=lambda: clock[0], sleep=fake_sleep)

    async def run():
        for _ in range(5):
            await pacer.wait()

    asyncio.run(run())
    # Five calls at 4/second take one second: four waits of a quarter second.
    assert slept == [0.25] * 4 and clock[0] == 1.0
