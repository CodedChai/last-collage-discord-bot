import sys
import os

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from models import (
    ArtistModel,
    TopArtistsModel,
    AlbumModel,
    TopAlbumsModel,
    TrackModel,
    TopTracksModel,
)
from services.summary_service import (
    UserListeningData,
    extract_listening_data,
    get_collage_albums,
    compute_pair_overlap,
    compute_group_summary,
)
from services.summary_service import Suggestion, suggestion_candidates
from formatters.summary_formatter import (
    DISCORD_MESSAGE_LIMIT,
    format_summary_text,
    split_message,
)


def _make_user(
    name, artists=None, albums=None, tracks=None, artist_plays=None, album_plays=None
):
    """
    Helper to create UserListeningData.
    artists are derived from albums if not provided explicitly.
    tracks should be a dict mapping (artist, track) tuples to playcounts,
    or a list of tuples which will be converted to dict with playcount=1.
    artist_plays / album_plays default to 5 plays for every listed artist / album.
    """
    if tracks is None:
        tracks_dict = {}
    elif isinstance(tracks, dict):
        tracks_dict = tracks
    else:
        tracks_dict = {t: 1 for t in tracks}

    album_set = set(albums or [])
    if artists is not None:
        artist_set = set(artists)
    else:
        artist_set = {a for a, _ in album_set}

    if artist_plays is None:
        artist_plays = {a: 5 for a in artist_set}
    if album_plays is None:
        album_plays = {a: 5 for a in album_set}

    return UserListeningData(
        display_name=name,
        artists=artist_set,
        albums=album_set,
        tracks=tracks_dict,
        artist_plays=artist_plays,
        album_plays=album_plays,
    )


class TestGetCollageAlbums:
    def test_returns_albums_within_dynamic_grid(self):
        top_albums = TopAlbumsModel.model_validate(
            {
                "topalbums": {
                    "album": [
                        {"name": f"Album{i}", "artist": {"name": f"Artist{i}"},
                         "@attr": {"rank": i}, "playcount": 20 - i, "image": []}
                        for i in range(1, 10)
                    ]
                }
            }
        )
        result = get_collage_albums(top_albums)
        assert len(result) > 0
        assert all(isinstance(a, AlbumModel) for a in result)

    def test_returns_empty_for_none(self):
        assert get_collage_albums(None) == []

    def test_uses_artist_tiebreak(self):
        top_artists = TopArtistsModel.model_validate(
            {
                "topartists": {
                    "artist": [
                        {"name": "ArtistA", "@attr": {"rank": 1}, "playcount": 100},
                        {"name": "ArtistB", "@attr": {"rank": 2}, "playcount": 50},
                    ]
                }
            }
        )
        top_albums = TopAlbumsModel.model_validate(
            {
                "topalbums": {
                    "album": [
                        {"name": f"Album{i}", "artist": {"name": "ArtistB"},
                         "@attr": {"rank": i}, "playcount": 50, "image": []}
                        for i in range(1, 3)
                    ] + [
                        {"name": f"Album{i}", "artist": {"name": "ArtistA"},
                         "@attr": {"rank": i + 2}, "playcount": 50, "image": []}
                        for i in range(1, 3)
                    ]
                }
            }
        )
        result = get_collage_albums(top_albums, top_artists)
        # ArtistA has rank 1, so tied-playcount albums should sort ArtistA first
        assert result[0].artist == "ArtistA"


class TestExtractListeningData:
    def test_extracts_albums_and_artists_from_collage(self):
        top_albums = TopAlbumsModel.model_validate(
            {
                "topalbums": {
                    "album": [
                        {
                            "name": "OK Computer",
                            "artist": {"name": "Radiohead"},
                            "@attr": {"rank": 1},
                            "playcount": 30,
                            "image": [],
                        },
                    ]
                }
            }
        )
        top_tracks = TopTracksModel.model_validate(
            {
                "toptracks": {
                    "track": [
                        {
                            "name": "Paranoid Android",
                            "artist": {"name": "Radiohead"},
                            "@attr": {"rank": 1},
                            "playcount": 15,
                        },
                    ]
                }
            }
        )

        data = extract_listening_data("Alice", top_albums, top_tracks)

        assert data.display_name == "Alice"
        assert data.artists == {"Radiohead"}
        assert data.albums == {("Radiohead", "OK Computer")}
        assert data.tracks == {("Radiohead", "Paranoid Android"): 15}

    def test_handles_none_inputs(self):
        data = extract_listening_data("Bob", None, None)
        assert data.artists == set()
        assert data.albums == set()
        assert data.tracks == {}

    def test_artists_derived_from_collage_albums_and_top_artists(self):
        """Artists come from collage albums plus top artists with 3+ plays."""
        top_albums = TopAlbumsModel.model_validate(
            {
                "topalbums": {
                    "album": [
                        {"name": f"Album{i}", "artist": {"name": "ArtistA"},
                         "@attr": {"rank": i}, "playcount": 50, "image": []}
                        for i in range(1, 3)
                    ] + [
                        {"name": f"Album{i}", "artist": {"name": "ArtistB"},
                         "@attr": {"rank": i + 2}, "playcount": 50, "image": []}
                        for i in range(1, 3)
                    ]
                }
            }
        )
        top_artists = TopArtistsModel.model_validate(
            {
                "topartists": {
                    "artist": [
                        {"name": "ArtistA", "@attr": {"rank": 1}, "playcount": 100},
                        {"name": "ArtistB", "@attr": {"rank": 2}, "playcount": 50},
                        {"name": "ArtistC", "@attr": {"rank": 3}, "playcount": 30},
                        {"name": "ArtistD", "@attr": {"rank": 4}, "playcount": 2},
                    ]
                }
            }
        )
        data = extract_listening_data("Alice", top_albums, None, top_artists)
        assert "ArtistA" in data.artists
        assert "ArtistB" in data.artists
        assert "ArtistC" in data.artists  # 30 plays >= 3, included
        assert "ArtistD" not in data.artists  # 2 plays < 3, excluded


class TestComputePairOverlap:
    def test_identical_listening_is_full_overlap(self):
        a = _make_user(
            "A", artists=["X", "Y"], albums=[("X", "Album1")], tracks={("X", "Song1"): 4}
        )
        b = _make_user(
            "B", artists=["X", "Y"], albums=[("X", "Album1")], tracks={("X", "Song1"): 4}
        )
        overlap = compute_pair_overlap(a, b)
        assert overlap.score == pytest.approx(1.0)
        assert overlap.percent == 100

    def test_no_overlap(self):
        a = _make_user("A", artists=["X"])
        b = _make_user("B", artists=["Y"])
        overlap = compute_pair_overlap(a, b)
        assert overlap.score == 0
        assert overlap.highlights == []

    def test_worked_example_from_rules_doc(self):
        """Alice and Bob from the rules doc land at 35%."""
        alice = _make_user(
            "Alice",
            artists=["Radiohead", "Bjork", "Taylor Swift", "Portishead"],
            artist_plays={"Radiohead": 40, "Bjork": 30, "Taylor Swift": 20, "Portishead": 10},
            albums=[("Radiohead", "In Rainbows")],
            album_plays={("Radiohead", "In Rainbows"): 25, ("Other", "Album"): 55},
            tracks={
                ("Radiohead", "Reckoner"): 8,
                ("Taylor Swift", "Shake It Off"): 1,
                ("Other", "Filler"): 91,
            },
        )
        bob = _make_user(
            "Bob",
            artists=["Radiohead", "Taylor Swift", "Tool", "Bjork"],
            artist_plays={"Radiohead": 50, "Taylor Swift": 100, "Tool": 40, "Bjork": 10},
            albums=[("Radiohead", "In Rainbows")],
            album_plays={("Radiohead", "In Rainbows"): 30, ("Else", "Album"): 150},
            tracks={
                ("Radiohead", "Reckoner"): 6,
                ("Taylor Swift", "Shake It Off"): 20,
                ("Else", "Filler"): 174,
            },
        )
        overlap = compute_pair_overlap(alice, bob)
        assert overlap.percent == 35
        names = [h.name for h in overlap.highlights]
        assert names == ["Radiohead", "Taylor Swift", "Bjork"]
        assert (overlap.highlights[0].plays_a, overlap.highlights[0].plays_b) == (40, 50)
        assert "Shake It Off" not in names

    def test_one_play_matches_are_never_named(self):
        tracks = {("Band", f"Song {i}"): 1 for i in range(12)}
        a = _make_user("A", artists=[], tracks=tracks)
        b = _make_user("B", artists=[], tracks=dict(tracks))
        overlap = compute_pair_overlap(a, b)
        assert overlap.score > 0
        assert overlap.highlights == []

    def test_heavy_listener_compared_by_share_not_count(self):
        light = _make_user("Light", artists=["X", "Y"], artist_plays={"X": 5, "Y": 5})
        heavy = _make_user("Heavy", artists=["X", "Y"], artist_plays={"X": 500, "Y": 500})
        overlap = compute_pair_overlap(light, heavy)
        assert overlap.score == pytest.approx(0.60)

    def test_one_highlight_per_artist(self):
        a = _make_user(
            "A",
            artists=["X"],
            artist_plays={"X": 10},
            albums=[("X", "Album")],
            album_plays={("X", "Album"): 10},
            tracks={("X", "Song"): 10},
        )
        b = _make_user(
            "B",
            artists=["X"],
            artist_plays={"X": 10},
            albums=[("X", "Album")],
            album_plays={("X", "Album"): 10},
            tracks={("X", "Song"): 10},
        )
        overlap = compute_pair_overlap(a, b)
        assert len(overlap.highlights) == 1
        assert overlap.highlights[0].kind == "artist"


class TestGroupAnthem:
    def test_track_played_by_five_people(self):
        users = [
            _make_user(n, artists=["TWICE"], tracks={("TWICE", "The Feels"): 8})
            for n in ["A", "B", "C", "D", "E"]
        ]
        summary = compute_group_summary(users)
        anthem = summary.group_anthem
        assert anthem is not None
        assert anthem.kind == "track"
        assert anthem.name == "The Feels"
        assert len(anthem.listeners) == 5
        assert anthem.total_plays == 40

    def test_needs_three_people_over_the_floor(self):
        users = [
            _make_user("A", artists=[], tracks={("TWICE", "The Feels"): 5}),
            _make_user("B", artists=[], tracks={("TWICE", "The Feels"): 5}),
            _make_user("C", artists=[], tracks={("TWICE", "The Feels"): 1}),
        ]
        summary = compute_group_summary(users)
        assert summary.group_anthem is None

    def test_more_people_beats_more_specific(self):
        users = [
            _make_user("A", artists=["Big"], tracks={("Song", "S"): 5}),
            _make_user("B", artists=["Big"], tracks={("Song", "S"): 5}),
            _make_user("C", artists=["Big"], tracks={("Song", "S"): 5}),
            _make_user("D", artists=["Big"]),
        ]
        summary = compute_group_summary(users)
        assert summary.group_anthem.kind == "artist"
        assert summary.group_anthem.name == "Big"

    def test_anthem_shown_in_format(self):
        users = [
            _make_user(n, artists=[], tracks={("TWICE", "The Feels"): 8})
            for n in ["A", "B", "C", "D", "E"]
        ]
        text = format_summary_text(compute_group_summary(users))
        assert "🔥 5 people had **[The Feels]" in text
        assert "by TWICE on rotation this week (40 plays combined)!" in text


class TestComputeGroupSummary:
    def test_single_user_no_overlap(self):
        users = [_make_user("A", artists=["X"])]
        summary = compute_group_summary(users)
        assert summary.most_overlapping is None
        assert summary.biggest_outlier is None
        assert summary.user_count == 1

    def test_two_users_with_overlap(self):
        a = _make_user("Alice", artists=["Radiohead", "Bjork", "Portishead"])
        b = _make_user("Bob", artists=["Radiohead", "Bjork", "Tool"])
        summary = compute_group_summary([a, b])
        assert summary.most_overlapping is not None
        assert summary.most_overlapping.percent == 40
        highlight_names = {h.name for h in summary.most_overlapping.highlights}
        assert highlight_names == {"Radiohead", "Bjork"}
        assert summary.user_count == 2

    def test_three_users_outlier(self):
        a = _make_user("Alice", artists=["X", "Y", "Z"])
        b = _make_user("Bob", artists=["X", "Y", "W"])
        c = _make_user("Charlie", artists=["Q", "R", "S"])
        summary = compute_group_summary([a, b, c])
        assert summary.biggest_outlier.name == "Charlie"
        assert summary.most_overlapping.user_a == "Alice"
        assert summary.most_overlapping.user_b == "Bob"

    def test_popular_artists_need_two_listeners(self):
        a = _make_user("A", artists=["X", "Y"])
        b = _make_user("B", artists=["X", "Z"])
        c = _make_user("C", artists=["Z", "W"])
        summary = compute_group_summary([a, b, c])
        popular_names = [name for name, _ in summary.popular_artists]
        assert "X" in popular_names
        assert "Z" in popular_names
        assert "Y" not in popular_names
        assert "W" not in popular_names

    def test_no_overlap_produces_none_most_overlapping(self):
        a = _make_user("A", artists=["X"])
        b = _make_user("B", artists=["Y"])
        summary = compute_group_summary([a, b])
        assert summary.most_overlapping is None

    def test_empty_list(self):
        summary = compute_group_summary([])
        assert summary.most_overlapping is None
        assert summary.biggest_outlier is None
        assert summary.user_count == 0


class TestFormatSummaryText:
    def test_no_overlap_message(self):
        summary = compute_group_summary(
            [
                _make_user("A", artists=["X"]),
                _make_user("B", artists=["Y"]),
            ]
        )
        text = format_summary_text(summary)
        assert "unique taste" in text

    def test_includes_overlap_info(self):
        a = _make_user("Alice", artists=["Radiohead", "Bjork"])
        b = _make_user("Bob", artists=["Radiohead", "Bjork"])
        summary = compute_group_summary([a, b])
        text = format_summary_text(summary)
        assert "Alice" in text
        assert "Bob" in text
        assert "60% in sync!" in text
        assert "Mostly Bjork (5 & 5 plays) and Radiohead (5 & 5)." in text

    def test_includes_outlier(self):
        a = _make_user("Alice", artists=["X", "Y"])
        b = _make_user("Bob", artists=["X", "Y"])
        c = _make_user("Charlie", artists=["Q", "R"])
        summary = compute_group_summary([a, b, c])
        text = format_summary_text(summary)
        assert "Charlie" in text
        assert "marches to their own beat" in text

    def test_includes_popular(self):
        a = _make_user("A", artists=["Radiohead", "Bjork"])
        b = _make_user("B", artists=["Radiohead", "Tool"])
        summary = compute_group_summary([a, b])
        text = format_summary_text(summary)
        assert "Radiohead" in text
        assert "Group Favorite" in text
        # Check that usernames are shown
        assert "(A, B)" in text

    def test_popular_tracks_include_youtube_links(self):
        """Popular tracks should have YouTube links in the format"""
        a = _make_user("A", tracks={("Artist A", "Song A"): 5, ("Shared", "Track"): 10})
        b = _make_user("B", tracks={("Artist B", "Song B"): 3, ("Shared", "Track"): 8})
        summary = compute_group_summary([a, b])
        text = format_summary_text(summary)
        # Should contain YouTube link for shared track
        assert "https://www.youtube.com/results?search_query=" in text
        assert "[Shared - Track]" in text

    def test_favorites_capped_at_five(self):
        names = ["P", "Q", "R", "S", "T", "U", "V"]
        a = _make_user("A", artists=names)
        b = _make_user("B", artists=names)
        text = format_summary_text(compute_group_summary([a, b]))
        favorites = text.split("Group Favorite Artists:**")[1].split("\n\n")[0]
        assert favorites.count("• ") == 5

    def test_anthem_not_repeated_in_favorites(self):
        names = ["Big", "Other"]
        users = [
            _make_user(n, artists=names, artist_plays={"Big": 20, "Other": 5})
            for n in ["A", "B", "C"]
        ]
        summary = compute_group_summary(users)
        assert summary.group_anthem.name == "Big"
        text = format_summary_text(summary)
        assert "• Big (" not in text
        assert "• Other (A, B, C)" in text

    def test_big_group_summary_fits_in_discord_messages(self):
        users = []
        for i in range(8):
            tracks = {
                (f"A Very Long Artist Name {j}", f"An Even Longer Track Title Number {j}"): 9
                for j in range(10)
            }
            artists = [f"A Very Long Artist Name {j}" for j in range(10)]
            users.append(_make_user(f"Listener {i}", artists=artists, tracks=tracks))
        text = format_summary_text(compute_group_summary(users))
        assert len(text) > DISCORD_MESSAGE_LIMIT
        chunks = split_message(text)
        assert len(chunks) > 1
        assert all(len(c) <= DISCORD_MESSAGE_LIMIT for c in chunks)
        assert "\n".join(chunks).replace("\n", "") == text.replace("\n", "")
        # Each favorites list stays whole inside one message.
        for heading in ("Group Favorite Artists", "Group Favorite Tracks"):
            holder = next(c for c in chunks if heading in c)
            section = holder.split(heading)[1].split("\n\n")[0]
            assert section.count("• ") == 5


class TestSplitMessage:
    def test_short_text_is_one_chunk(self):
        assert split_message("hello\nworld") == ["hello\nworld"]

    def test_keeps_sections_together(self):
        sections = [f"Section {i}\n" + "\n".join(["z" * 80] * 4) for i in range(6)]
        chunks = split_message("\n\n".join(sections), limit=800)
        assert all(len(c) <= 800 for c in chunks)
        for c in chunks:
            for part in c.split("\n\n"):
                assert part in sections

    def test_splits_between_lines(self):
        lines = [f"line {i} " + "x" * 90 for i in range(50)]
        chunks = split_message("\n".join(lines), limit=500)
        assert all(len(c) <= 500 for c in chunks)
        assert "\n".join(chunks).split("\n") == lines

    def test_hard_splits_a_line_longer_than_the_limit(self):
        chunks = split_message("y" * 1200, limit=500)
        assert [len(c) for c in chunks] == [500, 500, 200]


class TestHiddenGem:
    def test_hidden_gem_with_high_playcount(self):
        """Track with only 1 listener and 10+ plays should be the hidden gem"""
        a = _make_user(
            "Alice",
            tracks={("Artist A", "Song A"): 15, ("Shared Artist", "Shared Song"): 5},
        )
        b = _make_user("Bob", tracks={("Shared Artist", "Shared Song"): 8})
        summary = compute_group_summary([a, b])
        assert summary.hidden_gem is not None
        user, track, plays = summary.hidden_gem
        assert user == "Alice"
        assert track == "Artist A - Song A"
        assert plays == 15

    def test_no_hidden_gem_when_playcount_too_low(self):
        """Track with fewer than 10 plays should not be hidden gem"""
        a = _make_user("Alice", tracks={("Artist A", "Song A"): 9})
        b = _make_user("Bob", tracks={("Artist B", "Song B"): 5})
        summary = compute_group_summary([a, b])
        assert summary.hidden_gem is None

    def test_hidden_gem_at_exactly_ten_plays(self):
        """10 plays is enough for the hidden gem"""
        a = _make_user("Alice", tracks={("Artist A", "Song A"): 10})
        b = _make_user("Bob", tracks={("Artist B", "Song B"): 5})
        summary = compute_group_summary([a, b])
        assert summary.hidden_gem == ("Alice", "Artist A - Song A", 10)

    def test_hidden_gem_picks_highest_playcount(self):
        """When multiple candidates exist, pick the one with highest playcount"""
        a = _make_user(
            "Alice", tracks={("Artist A", "Song A"): 15, ("Artist B", "Song B"): 20}
        )
        b = _make_user("Bob", tracks={("Artist C", "Song C"): 12})
        summary = compute_group_summary([a, b])
        assert summary.hidden_gem is not None
        user, track, plays = summary.hidden_gem
        assert user == "Alice"
        assert track == "Artist B - Song B"
        assert plays == 20

    def test_no_hidden_gem_when_track_shared(self):
        """Track with 2+ listeners should not be hidden gem even with high plays"""
        a = _make_user("Alice", tracks={("Shared", "Song"): 50})
        b = _make_user("Bob", tracks={("Shared", "Song"): 30})
        summary = compute_group_summary([a, b])
        assert summary.hidden_gem is None

    def test_hidden_gem_shown_in_format(self):
        """Hidden gem should appear in formatted text with YouTube link"""
        a = _make_user("Alice", tracks={("Obscure Band", "Deep Cut"): 25})
        b = _make_user("Bob", tracks={("Popular", "Hit"): 5})
        summary = compute_group_summary([a, b])
        text = format_summary_text(summary)
        assert "hidden gem" in text.lower()
        assert "Alice" in text
        assert "[Obscure Band - Deep Cut]" in text
        assert "https://www.youtube.com/results?search_query=" in text
        assert "on repeat" in text
        assert "25 plays" in text

    def test_no_hidden_gem_in_format_when_none(self):
        """Format should not mention hidden gem when there is none"""
        a = _make_user("Alice", tracks={("Artist", "Song"): 5})
        b = _make_user("Bob", tracks={("Artist", "Song"): 3})
        summary = compute_group_summary([a, b])
        text = format_summary_text(summary)
        assert "hidden gem" not in text.lower()

    def test_hidden_gem_with_single_user(self):
        """Single user with high playcount track should have hidden gem"""
        a = _make_user("Alice", tracks={("Solo", "Track"): 15})
        summary = compute_group_summary([a])
        assert summary.hidden_gem is not None
        user, track, plays = summary.hidden_gem
        assert user == "Alice"
        assert plays == 15


class TestOverlapRules:
    def test_trivial_matches_do_not_win_most_in_common(self):
        shared = {("Band", f"Song {i}"): 1 for i in range(12)}
        carol = _make_user("Carol", artists=[], tracks=dict(shared))
        dan = _make_user("Dan", artists=[], tracks=dict(shared))
        alice = _make_user("Alice", artists=["Radiohead", "Bjork"])
        bob = _make_user("Bob", artists=["Radiohead", "Tool"])
        summary = compute_group_summary([carol, dan, alice, bob])
        assert summary.most_overlapping.user_a == "Alice"
        assert summary.most_overlapping.user_b == "Bob"

    def test_only_trivial_matches_means_unique_taste(self):
        shared = {("Band", f"Song {i}"): 1 for i in range(12)}
        a = _make_user("A", artists=[], tracks=dict(shared))
        b = _make_user("B", artists=[], tracks=dict(shared))
        summary = compute_group_summary([a, b])
        assert summary.most_overlapping is None
        assert "unique taste" in format_summary_text(summary)

    def test_outlier_needs_three_people(self):
        a = _make_user("A", artists=["X"])
        b = _make_user("B", artists=["Y"])
        assert compute_group_summary([a, b]).biggest_outlier is None

    def test_outlier_uses_average_percentage(self):
        a = _make_user("Alice", artists=["X", "Y"])
        b = _make_user("Bob", artists=["X", "Y"])
        c = _make_user("Charlie", artists=["X", "Q", "R", "S"])
        summary = compute_group_summary([a, b, c])
        assert summary.biggest_outlier.name == "Charlie"
        # Charlie shares 25% of artists with each, weighted 0.60 => 15%
        assert summary.biggest_outlier.average_overlap == pytest.approx(0.15)
        text = format_summary_text(summary)
        assert "Only 15% in sync with the crew on average!" in text

    def test_zero_overlap_outlier_keeps_rebel_wording(self):
        a = _make_user("Alice", artists=["X"])
        b = _make_user("Bob", artists=["X"])
        c = _make_user("Charlie", artists=["Q"])
        text = format_summary_text(compute_group_summary([a, b, c]))
        assert "True musical rebel!" in text

    def test_favorite_tracks_count_single_plays(self):
        a = _make_user("A", artists=[], tracks={("S", "T"): 3})
        b = _make_user("B", artists=[], tracks={("S", "T"): 1})
        summary = compute_group_summary([a, b])
        assert summary.popular_tracks == [("S - T", ["A", "B"])]

    def test_favorite_tracks_rank_people_then_plays(self):
        a = _make_user("A", artists=[], tracks={("X", "Four"): 1, ("Y", "Loud"): 10, ("Z", "Small"): 1})
        b = _make_user("B", artists=[], tracks={("X", "Four"): 1, ("Y", "Loud"): 10, ("Z", "Small"): 1})
        c = _make_user("C", artists=[], tracks={("X", "Four"): 1})
        d = _make_user("D", artists=[], tracks={("X", "Four"): 1})
        summary = compute_group_summary([a, b, c, d])
        assert [n for n, _ in summary.popular_tracks] == ["X - Four", "Y - Loud", "Z - Small"]

    def test_favorite_tracks_tie_break_on_in_sync_pair_artists(self):
        a = _make_user("A", artists=["Pair"], tracks={("Other", "O"): 1, ("Pair", "P"): 1})
        b = _make_user("B", artists=["Pair"], tracks={("Other", "O"): 1, ("Pair", "P"): 1})
        summary = compute_group_summary([a, b])
        assert [n for n, _ in summary.popular_tracks] == ["Pair - P", "Other - O"]

    def test_favorites_rank_by_people_then_plays(self):
        a = _make_user("A", artists=["Small", "Big"], artist_plays={"Small": 3, "Big": 50})
        b = _make_user("B", artists=["Small", "Big"], artist_plays={"Small": 3, "Big": 50})
        c = _make_user("C", artists=["Small"], artist_plays={"Small": 3})
        summary = compute_group_summary([a, b, c])
        assert [name for name, _ in summary.popular_artists] == ["Small", "Big"]


class TestSuggestionCandidates:
    def test_needs_two_plays_and_unplayed_by_receiver(self):
        giver = _make_user("A", tracks={("X", "Once"): 1, ("X", "Twice"): 2, ("Y", "Both"): 9})
        receiver = _make_user("B", tracks={("Y", "Both"): 3})
        picks = suggestion_candidates(giver, receiver)
        assert [(p.artist, p.track) for p in picks] == [("X", "Twice")]

    def test_shared_artist_first_then_most_played(self):
        giver = _make_user(
            "A",
            artists=["Shared", "Solo"],
            tracks={("Solo", "Big"): 30, ("Shared", "Small"): 3, ("Shared", "Mid"): 8},
        )
        receiver = _make_user("B", artists=["Shared"])
        picks = suggestion_candidates(giver, receiver)
        assert [p.track for p in picks] == ["Mid", "Small", "Big"]
        assert picks[0] == Suggestion(receiver="B", giver="A", artist="Shared", track="Mid", plays=8)


class TestFormatSuggestions:
    def test_each_gift_on_its_own_line_after_in_sync(self):
        a = _make_user("Alice", artists=["Radiohead", "Bjork"])
        b = _make_user("Bob", artists=["Radiohead", "Bjork"])
        summary = compute_group_summary([a, b])
        summary.suggestions = [
            Suggestion(receiver="Bob", giver="Alice", artist="Radiohead", track="Reckoner", plays=12),
            Suggestion(receiver="Alice", giver="Bob", artist="Bjork", track="Hyperballad", plays=9),
        ]
        lines = format_summary_text(summary).split("\n")
        i = next(n for n, l in enumerate(lines) if "in sync" in l)
        assert "🎁" not in lines[i]
        assert lines[i + 1] == (
            "🎁 Bob, try [Radiohead - Reckoner]"
            "(<https://www.youtube.com/results?search_query=Radiohead+Reckoner>) (Alice: 12 plays)"
        )
        assert lines[i + 2] == (
            "🎁 Alice, try [Bjork - Hyperballad]"
            "(<https://www.youtube.com/results?search_query=Bjork+Hyperballad>) (Bob: 9 plays)"
        )

    def test_no_gift_without_suggestions(self):
        a = _make_user("Alice", artists=["Radiohead"])
        b = _make_user("Bob", artists=["Radiohead"])
        assert "🎁" not in format_summary_text(compute_group_summary([a, b]))
