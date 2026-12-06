from collections import defaultdict
from dataclasses import dataclass, field
from itertools import combinations
from typing import Optional

from models import AlbumModel, TopArtistsModel, TopAlbumsModel, TopTracksModel
from utils.collage_utils import (
    build_artist_rank_map,
    determine_dynamic_grid_size,
    sort_with_artist_tiebreak,
)

# How much each level counts toward a pair's overlap score.
ARTIST_WEIGHT = 0.60
ALBUM_WEIGHT = 0.25
TRACK_WEIGHT = 0.15

# Plays each person needs before an item can be named as a match.
MIN_NAMED_PLAYS = {"artist": 3, "album": 3, "track": 2}

# A pair needs at least this much overlap to be crowned "most in common".
MIN_OVERLAP_TO_SHOW = 0.01
MAX_HIGHLIGHTS = 3
MIN_ANTHEM_LISTENERS = 3

# Plays each person needs for a song to count toward Group Favorite Tracks.
# One play is enough: the list ranks by how many people played it, then plays.
MIN_FAVORITE_TRACK_PLAYS = 1

# Plays the giver needs before a track can be suggested to their in-sync partner.
MIN_SUGGESTION_PLAYS = 2

# Hidden Gem: a song only one person played this week, on repeat (10+ plays).
MIN_HIDDEN_GEM_PLAYS = 10

# At an equal head count, the more specific item wins the group anthem.
_SPECIFICITY = {"track": 2, "album": 1, "artist": 0}


@dataclass
class UserListeningData:
    display_name: str
    artists: set[str]
    albums: set[tuple[str, str]]
    tracks: dict[tuple[str, str], int]
    artist_plays: dict[str, int] = field(default_factory=dict)
    album_plays: dict[tuple[str, str], int] = field(default_factory=dict)
    lastfm_username: str = ""


@dataclass
class Suggestion:
    """A track the giver played this week that the receiver has never played."""

    receiver: str
    giver: str
    artist: str
    track: str
    plays: int


@dataclass
class MatchHighlight:
    kind: str  # "artist", "album" or "track"
    artist: str
    name: str
    plays_a: int
    plays_b: int
    contribution: float


@dataclass
class PairOverlap:
    user_a: str
    user_b: str
    score: float
    highlights: list[MatchHighlight]

    @property
    def percent(self) -> int:
        return round(self.score * 100)


@dataclass
class OutlierDetail:
    name: str
    average_overlap: float


@dataclass
class GroupAnthem:
    kind: str  # "artist", "album" or "track"
    artist: str
    name: str
    listeners: list[str]
    total_plays: int


@dataclass
class GroupSummary:
    most_overlapping: Optional[PairOverlap]
    biggest_outlier: Optional[OutlierDetail]
    popular_artists: list[tuple[str, list[str]]]
    popular_albums: list[tuple[str, list[str]]]
    popular_tracks: list[tuple[str, list[str]]]
    hidden_gem: Optional[tuple[str, str, int]]
    user_count: int
    group_anthem: Optional[GroupAnthem] = None
    suggestions: list[Suggestion] = field(default_factory=list)


def get_collage_albums(
    top_albums: Optional[TopAlbumsModel],
    top_artists: Optional[TopArtistsModel] = None,
) -> list[AlbumModel]:
    """Return the albums that would appear in a user's collage using dynamic grid sizing."""
    if not top_albums or not top_albums.albums:
        return []
    artist_rank_map = build_artist_rank_map(top_artists)
    sorted_albums = sort_with_artist_tiebreak(top_albums.albums, artist_rank_map)
    grid_cols, grid_rows = determine_dynamic_grid_size(sorted_albums)
    return sorted_albums[: grid_cols * grid_rows]


def extract_listening_data(
    display_name: str,
    top_albums: Optional[TopAlbumsModel],
    top_tracks: Optional[TopTracksModel],
    top_artists: Optional[TopArtistsModel] = None,
    collage_albums: Optional[list[AlbumModel]] = None,
    lastfm_username: str = "",
) -> UserListeningData:
    if collage_albums is None:
        collage_albums = get_collage_albums(top_albums, top_artists)

    albums = {(a.artist, a.name) for a in collage_albums}
    artists = {a.artist for a in collage_albums}

    if top_artists:
        artists |= {a.name for a in top_artists.artists if a.playcount >= 3}

    tracks: dict[tuple[str, str], int] = {}
    if top_tracks:
        tracks = {(t.artist, t.name): t.playcount for t in top_tracks.tracks}

    artist_plays: dict[str, int] = {}
    if top_artists:
        artist_plays = {a.name: a.playcount for a in top_artists.artists}

    album_plays: dict[tuple[str, str], int] = {}
    if top_albums:
        album_plays = {(a.artist, a.name): a.playcount for a in top_albums.albums}

    return UserListeningData(
        display_name=display_name,
        artists=artists,
        albums=albums,
        tracks=tracks,
        artist_plays=artist_plays,
        album_plays=album_plays,
        lastfm_username=lastfm_username,
    )


def _shares(plays: dict) -> dict:
    total = sum(p for p in plays.values() if p > 0)
    if total == 0:
        return {}
    return {k: p / total for k, p in plays.items() if p > 0}


def _level_plays(user: UserListeningData) -> dict[str, dict]:
    return {
        "artist": user.artist_plays,
        "album": user.album_plays,
        "track": user.tracks,
    }


def _item_artist_and_name(kind: str, key) -> tuple[str, str]:
    if kind == "artist":
        return key, key
    return key[0], key[1]


def compute_pair_overlap(a: UserListeningData, b: UserListeningData) -> PairOverlap:
    """Weighted overlap: for each shared item, the smaller of the two play shares."""
    level_weights = {
        "artist": ARTIST_WEIGHT,
        "album": ALBUM_WEIGHT,
        "track": TRACK_WEIGHT,
    }
    a_levels = _level_plays(a)
    b_levels = _level_plays(b)

    score = 0.0
    candidates: list[MatchHighlight] = []
    for kind, weight in level_weights.items():
        a_plays, b_plays = a_levels[kind], b_levels[kind]
        a_shares, b_shares = _shares(a_plays), _shares(b_plays)
        for key in a_shares.keys() & b_shares.keys():
            contribution = weight * min(a_shares[key], b_shares[key])
            score += contribution
            floor = MIN_NAMED_PLAYS[kind]
            if a_plays[key] >= floor and b_plays[key] >= floor:
                artist, name = _item_artist_and_name(kind, key)
                candidates.append(
                    MatchHighlight(
                        kind=kind,
                        artist=artist,
                        name=name,
                        plays_a=a_plays[key],
                        plays_b=b_plays[key],
                        contribution=contribution,
                    )
                )

    # Highest contribution first, one highlight per artist.
    candidates.sort(
        key=lambda h: (-h.contribution, -_SPECIFICITY[h.kind], h.artist.lower(), h.name.lower())
    )
    highlights: list[MatchHighlight] = []
    seen_artists: set[str] = set()
    for h in candidates:
        if h.artist.lower() in seen_artists:
            continue
        seen_artists.add(h.artist.lower())
        highlights.append(h)
        if len(highlights) == MAX_HIGHLIGHTS:
            break

    return PairOverlap(
        user_a=a.display_name,
        user_b=b.display_name,
        score=score,
        highlights=highlights,
    )


def suggestion_candidates(
    giver: UserListeningData, receiver: UserListeningData
) -> list[Suggestion]:
    """Tracks the giver could pass on, best first.

    The giver needs MIN_SUGGESTION_PLAYS this week and the receiver can't have
    played it this week. Tracks by an artist the pair already shares come
    first, since they're more likely to land, then the most played.
    """
    shared_artists = {a.lower() for a in giver.artist_plays} & {
        a.lower() for a in receiver.artist_plays
    }
    candidates = [
        (artist, track, plays)
        for (artist, track), plays in giver.tracks.items()
        if plays >= MIN_SUGGESTION_PLAYS and (artist, track) not in receiver.tracks
    ]
    candidates.sort(
        key=lambda c: (c[0].lower() not in shared_artists, -c[2], c[0].lower(), c[1].lower())
    )
    return [
        Suggestion(
            receiver=receiver.display_name,
            giver=giver.display_name,
            artist=artist,
            track=track,
            plays=plays,
        )
        for artist, track, plays in candidates
    ]


def find_group_anthem(users: list[UserListeningData]) -> Optional[GroupAnthem]:
    """The item the most people played enough to count, if 3 or more did."""
    best: Optional[GroupAnthem] = None
    best_key = None
    for kind, floor in MIN_NAMED_PLAYS.items():
        listeners: dict = defaultdict(list)
        plays: dict = defaultdict(int)
        for u in users:
            for key, count in _level_plays(u)[kind].items():
                if count >= floor:
                    listeners[key].append(u.display_name)
                    plays[key] += count
        for key, names in listeners.items():
            if len(names) < MIN_ANTHEM_LISTENERS:
                continue
            rank = (len(names), _SPECIFICITY[kind], plays[key])
            if best_key is None or rank > best_key:
                artist, name = _item_artist_and_name(kind, key)
                best_key = rank
                best = GroupAnthem(
                    kind=kind,
                    artist=artist,
                    name=name,
                    listeners=names,
                    total_plays=plays[key],
                )
    return best


def _rank_by_listeners(
    item_users: dict[str, list[str]], item_plays: dict[str, int]
) -> list[tuple[str, list[str]]]:
    return sorted(
        [(name, users) for name, users in item_users.items() if len(users) >= 2],
        key=lambda x: (-len(x[1]), -item_plays.get(x[0], 0)),
    )


def _pair_artists(
    pair: Optional[PairOverlap], users: list[UserListeningData]
) -> set[str]:
    """Artists both people in the most in-sync pair played this week."""
    if pair is None:
        return set()
    by_name = {u.display_name: u for u in users}
    a, b = by_name.get(pair.user_a), by_name.get(pair.user_b)
    if a is None or b is None:
        return set()
    return {x.lower() for x in a.artist_plays} & {x.lower() for x in b.artist_plays}


def _rank_tracks(
    track_users: dict[str, list[str]],
    track_plays: dict[str, int],
    pair_artists: set[str],
) -> list[tuple[str, list[str]]]:
    """Shared songs: most listeners first, then combined plays, then the in-sync pair's artists."""

    def by_pair_artist(name: str) -> bool:
        artist = name.split(" - ", 1)[0].lower()
        return artist not in pair_artists

    return sorted(
        [(name, users) for name, users in track_users.items() if len(users) >= 2],
        key=lambda x: (-len(x[1]), -track_plays.get(x[0], 0), by_pair_artist(x[0])),
    )


def compute_group_summary(users: list[UserListeningData]) -> GroupSummary:
    if not users:
        return GroupSummary(
            most_overlapping=None,
            biggest_outlier=None,
            popular_artists=[],
            popular_albums=[],
            popular_tracks=[],
            hidden_gem=None,
            user_count=0,
        )

    best_overlap: Optional[PairOverlap] = None
    overlap_totals: dict[str, float] = {u.display_name: 0.0 for u in users}

    for a, b in combinations(users, 2):
        overlap = compute_pair_overlap(a, b)
        overlap_totals[a.display_name] += overlap.score
        overlap_totals[b.display_name] += overlap.score
        if not overlap.highlights or overlap.score < MIN_OVERLAP_TO_SHOW:
            continue
        if best_overlap is None or overlap.score > best_overlap.score:
            best_overlap = overlap

    outlier_detail: Optional[OutlierDetail] = None
    if len(users) >= 3:
        averages = {
            name: total / (len(users) - 1) for name, total in overlap_totals.items()
        }
        ranked = sorted(averages.items(), key=lambda kv: kv[1])
        lowest_name, lowest = ranked[0]
        if ranked[1][1] - lowest > 1e-9:
            outlier_detail = OutlierDetail(name=lowest_name, average_overlap=lowest)

    artist_users: dict[str, list[str]] = defaultdict(list)
    artist_plays: dict[str, int] = defaultdict(int)
    album_users: dict[str, list[str]] = defaultdict(list)
    album_plays: dict[str, int] = defaultdict(int)
    track_users: dict[str, list[str]] = defaultdict(list)
    track_plays: dict[str, int] = defaultdict(int)
    track_listeners_any: dict[tuple[str, str], int] = defaultdict(int)
    gem_candidates: dict[tuple[str, str], tuple[str, int]] = {}

    for u in users:
        for artist in u.artists:
            artist_users[artist].append(u.display_name)
            artist_plays[artist] += u.artist_plays.get(artist, 0)

        for album in u.albums:
            album_name = f"{album[0]} - {album[1]}"
            album_users[album_name].append(u.display_name)
            album_plays[album_name] += u.album_plays.get(album, 0)

        for track_tuple, playcount in u.tracks.items():
            track_listeners_any[track_tuple] += 1
            if track_tuple not in gem_candidates:
                gem_candidates[track_tuple] = (u.display_name, playcount)
            if playcount >= MIN_FAVORITE_TRACK_PLAYS:
                track_name = f"{track_tuple[0]} - {track_tuple[1]}"
                track_users[track_name].append(u.display_name)
                track_plays[track_name] += playcount

    hidden_gem: Optional[tuple[str, str, int]] = None
    for track_tuple, (user, playcount) in gem_candidates.items():
        if track_listeners_any[track_tuple] == 1 and playcount >= MIN_HIDDEN_GEM_PLAYS:
            if hidden_gem is None or playcount > hidden_gem[2]:
                track_name = f"{track_tuple[0]} - {track_tuple[1]}"
                hidden_gem = (user, track_name, playcount)

    return GroupSummary(
        most_overlapping=best_overlap,
        biggest_outlier=outlier_detail,
        popular_artists=_rank_by_listeners(artist_users, artist_plays),
        popular_albums=_rank_by_listeners(album_users, album_plays),
        popular_tracks=_rank_tracks(track_users, track_plays, _pair_artists(best_overlap, users)),
        hidden_gem=hidden_gem,
        user_count=len(users),
        group_anthem=find_group_anthem(users),
    )
