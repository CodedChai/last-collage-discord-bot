"""Property-based tests (Hypothesis) for the pure stats functions.

Instead of hand-picking examples, each test states a rule that must hold for
*any* input and lets Hypothesis generate hundreds of inputs (including nasty
edge cases: empty weeks, one listener, everything tied at 1 play) to try to
break it. When one fails, Hypothesis shrinks it to the smallest failing case.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from hypothesis import given, settings, strategies as st

settings.register_profile("deep", max_examples=3000)
settings.load_profile(os.getenv("HYPOTHESIS_PROFILE", "default"))

from models import AlbumModel, ArtistModel, TopArtistsModel
from services.summary_service import (
    MAX_HIGHLIGHTS,
    MIN_FAVORITE_TRACK_PLAYS,
    UserListeningData,
    compute_group_summary,
    compute_pair_overlap,
    find_group_anthem,
    suggestion_candidates,
)
from utils.collage_utils import (
    DYNAMIC_GRID_SIZES,
    build_artist_rank_map,
    determine_dynamic_grid_size,
    sort_with_artist_tiebreak,
)

# A small pool so generated users collide on items often (that's where overlap lives).
ARTISTS = ["Radiohead", "Bjork", "Daft Punk", "Wilco", "Sade", "Burial"]
ALBUMS = [(a, f"Album {i}") for a in ARTISTS for i in range(2)]
TRACKS = [(a, f"Track {i}") for a in ARTISTS for i in range(3)]
plays = st.integers(min_value=1, max_value=500)


@st.composite
def users(draw, name=None):
    artist_plays = draw(st.dictionaries(st.sampled_from(ARTISTS), plays))
    album_plays = draw(st.dictionaries(st.sampled_from(ALBUMS), plays))
    tracks = draw(st.dictionaries(st.sampled_from(TRACKS), plays))
    return UserListeningData(
        display_name=name or draw(st.text(min_size=1, max_size=6)),
        artists=set(artist_plays),
        albums=set(album_plays),
        tracks=tracks,
        artist_plays=artist_plays,
        album_plays=album_plays,
    )


@st.composite
def groups(draw, min_size=0, max_size=8):
    n = draw(st.integers(min_size, max_size))
    return [draw(users(name=f"user{i}")) for i in range(n)]


def album(name, artist, playcount, rank=1):
    return AlbumModel.model_construct(
        name=name, artist=artist, rank=rank, playcount=playcount, image_url=None
    )


# --- weighted "in sync" overlap ---


@given(users(name="a"), users(name="b"))
def test_overlap_score_is_a_valid_percentage(a, b):
    pair = compute_pair_overlap(a, b)
    assert 0 <= pair.score <= 1 + 1e-9
    assert 0 <= pair.percent <= 100


@given(users(name="a"), users(name="b"))
def test_overlap_is_symmetric(a, b):
    ab, ba = compute_pair_overlap(a, b), compute_pair_overlap(b, a)
    assert abs(ab.score - ba.score) < 1e-9
    assert {(h.kind, h.artist, h.name) for h in ab.highlights} == {
        (h.kind, h.artist, h.name) for h in ba.highlights
    }


@given(users(name="a"))
def test_identical_listeners_are_fully_in_sync(a):
    twin = UserListeningData(**{**a.__dict__, "display_name": "twin"})
    pair = compute_pair_overlap(a, twin)
    levels_present = bool(a.artist_plays) + bool(a.album_plays) + bool(a.tracks)
    if levels_present == 3:
        assert abs(pair.score - 1.0) < 1e-9
    else:
        assert pair.score <= 1.0 + 1e-9


@given(users(name="a"))
def test_overlap_with_an_empty_week_is_zero(a):
    empty = UserListeningData("e", set(), set(), {})
    assert compute_pair_overlap(a, empty).score == 0
    assert compute_pair_overlap(empty, empty).percent == 0


@given(users(name="a"), users(name="b"))
def test_highlights_are_capped_and_one_per_artist(a, b):
    hl = compute_pair_overlap(a, b).highlights
    assert len(hl) <= MAX_HIGHLIGHTS
    artists = [h.artist.lower() for h in hl]
    assert len(artists) == len(set(artists))


@given(users(name="a"), users(name="b"), st.integers(2, 20))
def test_overlap_ignores_total_volume(a, b, k):
    """Scores use shares, so someone listening k times as much changes nothing."""

    def scaled(u):
        return UserListeningData(
            u.display_name, u.artists, u.albums,
            {t: p * k for t, p in u.tracks.items()},
            {t: p * k for t, p in u.artist_plays.items()},
            {t: p * k for t, p in u.album_plays.items()},
        )

    assert abs(compute_pair_overlap(a, b).score - compute_pair_overlap(scaled(a), b).score) < 1e-9


# --- group summary ---


@given(groups())
def test_group_summary_never_crashes_and_counts_users(g):
    s = compute_group_summary(g)
    assert s.user_count == len(g)
    if s.most_overlapping:
        assert 0 <= s.most_overlapping.percent <= 100


@given(groups(max_size=0))
def test_empty_group_has_nothing(g):
    s = compute_group_summary(g)
    assert s.most_overlapping is None and s.popular_tracks == [] and s.group_anthem is None


@given(groups(max_size=1))
def test_single_listener_has_no_shared_anything(g):
    s = compute_group_summary(g)
    assert s.most_overlapping is None
    assert s.biggest_outlier is None
    assert s.popular_artists == s.popular_albums == s.popular_tracks == []
    assert s.group_anthem is None


@given(groups(), st.randoms(use_true_random=False))
def test_group_summary_is_order_independent(g, rnd):
    shuffled = g[:]
    rnd.shuffle(shuffled)
    a, b = compute_group_summary(g), compute_group_summary(shuffled)
    assert {n: set(u) for n, u in a.popular_tracks} == {n: set(u) for n, u in b.popular_tracks}
    assert {n: set(u) for n, u in a.popular_artists} == {n: set(u) for n, u in b.popular_artists}
    assert (a.most_overlapping.score if a.most_overlapping else None) == (
        b.most_overlapping.score if b.most_overlapping else None
    ) or abs(a.most_overlapping.score - b.most_overlapping.score) < 1e-9


@given(groups())
def test_group_favorite_tracks_need_two_listeners_with_enough_plays(g):
    s = compute_group_summary(g)
    by_name = {u.display_name: u for u in g}
    for name, listeners in s.popular_tracks:
        assert len(listeners) == len(set(listeners)) >= 2
        artist, track = name.split(" - ", 1)
        for who in listeners:
            assert by_name[who].tracks[(artist, track)] >= MIN_FAVORITE_TRACK_PLAYS


@given(groups())
def test_every_track_two_people_played_is_a_group_favorite(g):
    """Completeness: nothing shared gets dropped (1+ play from 2+ people)."""
    expected = set()
    for t in {t for u in g for t in u.tracks}:
        if sum(1 for u in g if u.tracks.get(t, 0) >= 1) >= 2:
            expected.add(f"{t[0]} - {t[1]}")
    assert {n for n, _ in compute_group_summary(g).popular_tracks} == expected


@given(groups())
def test_group_favorites_sorted_by_listener_count(g):
    counts = [len(u) for _, u in compute_group_summary(g).popular_tracks]
    assert counts == sorted(counts, reverse=True)


@given(st.integers(1, 4), st.lists(st.sampled_from(TRACKS), min_size=1, max_size=5, unique=True))
def test_all_plays_tied_at_one_still_works(n_users, tracks):
    g = [
        UserListeningData(f"u{i}", set(), set(), {t: 1 for t in tracks})
        for i in range(n_users)
    ]
    s = compute_group_summary(g)
    assert len(s.popular_tracks) == (len(tracks) if n_users >= 2 else 0)
    assert s.hidden_gem is None


@given(groups())
def test_anthem_has_three_or_more_listeners(g):
    anthem = find_group_anthem(g)
    if anthem:
        assert len(set(anthem.listeners)) >= 3


@given(users(name="g"), users(name="r"))
def test_suggestions_are_never_tracks_the_receiver_played(giver, receiver):
    for s in suggestion_candidates(giver, receiver):
        assert (s.artist, s.track) not in receiver.tracks
        assert s.plays >= 2


# --- top-album tie-breaking ---


@st.composite
def ranked_albums(draw):
    n = draw(st.integers(0, 12))
    return [
        album(f"Alb{i}", draw(st.sampled_from(ARTISTS)), draw(st.integers(1, 4)), rank=i + 1)
        for i in range(n)
    ]


@st.composite
def artist_ranks(draw):
    names = draw(st.lists(st.sampled_from(ARTISTS), unique=True, max_size=len(ARTISTS)))
    return TopArtistsModel.model_construct(
        artists=[
            ArtistModel.model_construct(name=n, rank=i + 1, playcount=10)
            for i, n in enumerate(draw(st.permutations(names)))
        ]
    )


@given(ranked_albums(), artist_ranks())
def test_tiebreak_orders_by_plays_then_artist_rank_then_lastfm_order(albums, top_artists):
    rank_map = build_artist_rank_map(top_artists)
    result = sort_with_artist_tiebreak(albums, rank_map)
    assert sorted(a.name for a in result) == sorted(a.name for a in albums)  # nothing lost
    if not rank_map:
        return  # documented below: no artist ranks -> input order is kept untouched
    fallback = max(rank_map.values()) + 1

    def key(a):
        return (-a.playcount, rank_map.get(a.artist.lower(), fallback), albums.index(a))

    assert result == sorted(albums, key=key)


@given(ranked_albums(), artist_ranks(), st.randoms(use_true_random=False))
def test_tiebreak_is_deterministic(albums, top_artists, rnd):
    rank_map = build_artist_rank_map(top_artists)
    assert sort_with_artist_tiebreak(albums, rank_map) == sort_with_artist_tiebreak(list(albums), rank_map)


# --- dynamic grid sizing ---


@given(ranked_albums())
def test_dynamic_grid_never_exceeds_available_albums(albums):
    cols, rows = determine_dynamic_grid_size(albums)
    assert (cols, rows) in DYNAMIC_GRID_SIZES
    assert cols * rows <= max(len(albums), 1)
