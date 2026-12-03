import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from services import suggestion_service
from services.suggestion_service import MAX_LOOKUPS_PER_SUGGESTION, add_suggestions
from services.summary_service import UserListeningData, compute_group_summary


def _user(name, tracks, artists=("Shared",)):
    return UserListeningData(
        display_name=name,
        artists=set(artists),
        albums=set(),
        tracks=tracks,
        artist_plays={a: 10 for a in artists},
        album_plays={},
        lastfm_username=name.lower(),
    )


def _fake_playcounts(monkeypatch, counts, calls=None):
    async def fake(session, username, artist, track):
        if calls is not None:
            calls.append((username, track))
        value = counts.get((username, track), 0)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(suggestion_service, "fetch_user_track_playcount", fake)


def _pair():
    alice = _user("Alice", {("Shared", "Common"): 5, ("Shared", "A1"): 9, ("Shared", "A2"): 4})
    bob = _user("Bob", {("Shared", "Common"): 5, ("Shared", "B1"): 7})
    return alice, bob


@pytest.mark.asyncio
async def test_one_suggestion_each_way(monkeypatch):
    _fake_playcounts(monkeypatch, {})
    alice, bob = _pair()
    summary = compute_group_summary([alice, bob])
    await add_suggestions(None, summary, [alice, bob])
    got = [(s.receiver, s.giver, s.track) for s in summary.suggestions]
    assert got == [("Bob", "Alice", "A1"), ("Alice", "Bob", "B1")]


@pytest.mark.asyncio
async def test_skips_tracks_the_receiver_has_played_before(monkeypatch):
    _fake_playcounts(monkeypatch, {("bob", "A1"): 3})
    alice, bob = _pair()
    summary = compute_group_summary([alice, bob])
    await add_suggestions(None, summary, [alice, bob])
    assert summary.suggestions[0].track == "A2"


@pytest.mark.asyncio
async def test_unknown_or_failed_lookups_are_skipped(monkeypatch):
    _fake_playcounts(
        monkeypatch, {("bob", "A1"): None, ("bob", "A2"): RuntimeError("boom"), ("alice", "B1"): 1}
    )
    alice, bob = _pair()
    summary = compute_group_summary([alice, bob])
    await add_suggestions(None, summary, [alice, bob])
    assert summary.suggestions == []


@pytest.mark.asyncio
async def test_lookups_are_capped(monkeypatch):
    calls = []
    tracks = {("Shared", f"T{i}"): 20 - i for i in range(10)}
    alice = _user("Alice", {**tracks, ("Shared", "Common"): 5})
    bob = _user("Bob", {("Shared", "Common"): 5})
    _fake_playcounts(monkeypatch, {("bob", f"T{i}"): 1 for i in range(10)}, calls)
    summary = compute_group_summary([alice, bob])
    await add_suggestions(None, summary, [alice, bob])
    assert len([c for c in calls if c[0] == "bob"]) == MAX_LOOKUPS_PER_SUGGESTION


@pytest.mark.asyncio
async def test_nothing_without_an_in_sync_pair(monkeypatch):
    _fake_playcounts(monkeypatch, {})
    alice = _user("Alice", {("X", "A1"): 9}, artists=("X",))
    bob = _user("Bob", {("Y", "B1"): 9}, artists=("Y",))
    summary = compute_group_summary([alice, bob])
    await add_suggestions(None, summary, [alice, bob])
    assert summary.suggestions == []
