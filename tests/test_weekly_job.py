import datetime
import os
import sys
from unittest.mock import AsyncMock, patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from services import weekly_job
from services.durable_drop import CT, Group
from services.lastfm_service import LastFmError
from services.summary_service import UserListeningData
from services.weekly_collage_service import FetchResult
from services.weekly_job import Listener, WeeklyJob, render_channel

A = Group(1, 10, "Server A #music")
B = Group(2, 20, "Server B #music")
ITEMS = [
    {"content": None, "embed": {"title": "alice"}, "file": b"webp1", "filename": "collage.webp"},
    {"content": None, "embed": {"title": "bob"}, "file": b"webp2", "filename": "collage.webp"},
    {"content": "**Weekly Group Summary**", "embed": None, "file": None, "filename": None},
]
SUNDAY = 6


def at(hour, minute=0, day=6):
    # 2026-12-06 is a Sunday.
    return datetime.datetime(2026, 12, day, hour, minute, tzinfo=CT)


class FakeStore:
    def __init__(self):
        self.rows: dict[tuple, list[dict]] = {}

    async def get(self, group, day):
        return [dict(r) for r in self.rows.get((group, day), [])]

    async def save(self, group, day, items):
        self.rows[(group, day)] = [{**item, "position": i, "posted_at": None} for i, item in enumerate(items)]

    async def mark_posted(self, group, day, position):
        self.rows[(group, day)][position]["posted_at"] = "now"


class Harness:
    def __init__(self, groups=(A,), weekday=SUNDAY):
        self.groups = list(groups)
        self.weekday = weekday
        self.store = FakeStore()
        self.render_calls = []
        self.failures: dict[Group, list[Exception]] = {}
        self.items = ITEMS
        self.posts = []
        self.dms = []
        self.fail_post_after = None
        self.job = self.new_job()

    def new_job(self):
        return WeeklyJob(
            list_groups=self.list_groups, render=self.render, store=self.store,
            post=self.post, notify=self.notify,
        )

    async def list_groups(self, weekday):
        return self.groups if weekday == self.weekday else []

    async def render(self, group, strict):
        self.render_calls.append((group, strict))
        queue = self.failures.get(group)
        if queue:
            raise queue.pop(0)
        return self.items

    async def post(self, group, row):
        if self.fail_post_after is not None and len(self.posts) >= self.fail_post_after:
            raise ConnectionError("discord down")
        self.posts.append((group, row["content"] or row["embed"]["title"]))

    async def notify(self, text):
        self.dms.append(text)


@pytest.mark.asyncio
async def test_does_nothing_on_other_days():
    h = Harness()
    await h.job.tick(at(6, day=7))
    await h.job.tick(at(9, day=7))
    assert h.render_calls == [] and h.posts == [] and h.dms == []


@pytest.mark.asyncio
async def test_renders_at_6_strictly_and_posts_saved_messages_at_9():
    h = Harness()
    await h.job.tick(at(6))
    assert h.render_calls == [(A, True)]
    assert h.posts == []
    await h.job.tick(at(6, 30))
    await h.job.tick(at(9))
    assert h.render_calls == [(A, True)]  # saved once, reused
    assert h.posts == [(A, "alice"), (A, "bob"), (A, "**Weekly Group Summary**")]
    assert h.dms == []  # no weekly "ready"/"posted" DMs
    await h.job.tick(at(9, 30))
    assert len(h.posts) == 3


@pytest.mark.asyncio
async def test_retries_before_9_and_only_alerts_from_8():
    h = Harness()
    h.failures[A] = [ConnectionError("lastfm down")] * 4
    for hour, minute in [(6, 0), (6, 30), (7, 0), (7, 30)]:
        await h.job.tick(at(hour, minute))
    assert h.dms == []
    await h.job.tick(at(8))
    assert len(h.render_calls) == 5
    assert h.posts == []
    assert h.dms == []  # the 5th try worked, so nothing to report


@pytest.mark.asyncio
async def test_still_failing_at_8_dms_once():
    h = Harness()
    h.failures[A] = [ConnectionError("lastfm down")] * 10
    await h.job.tick(at(8))
    await h.job.tick(at(8, 30))
    assert len(h.dms) == 1 and "Server A" in h.dms[0] and "lastfm down" in h.dms[0]


@pytest.mark.asyncio
async def test_unrendered_channel_renders_leniently_at_9():
    h = Harness()
    await h.job.tick(at(9))
    assert h.render_calls == [(A, False)]
    assert len(h.posts) == 3


@pytest.mark.asyncio
async def test_resumes_after_restart_without_duplicates():
    h = Harness()
    await h.job.tick(at(6))
    h.fail_post_after = 1
    await h.job.tick(at(9))
    assert len(h.posts) == 1
    assert any("posting stopped" in d for d in h.dms)
    h.fail_post_after = None
    h.job = h.new_job()  # restart: fresh job, same database
    await h.job.tick(at(9, 30))
    assert [p for _, p in h.posts] == ["alice", "bob", "**Weekly Group Summary**"]
    assert len(h.render_calls) == 1


@pytest.mark.asyncio
async def test_one_channel_failing_does_not_block_another():
    h = Harness(groups=(A, B))
    h.failures[A] = [RuntimeError("boom")] * 20
    await h.job.tick(at(9))
    assert {g for g, _ in h.posts} == {B}
    assert any("Server A" in d and "boom" in d for d in h.dms)


@pytest.mark.asyncio
async def test_nothing_to_post_is_not_a_failure():
    h = Harness()
    h.items = []
    await h.job.tick(at(8))
    await h.job.tick(at(9))
    assert h.posts == [] and h.dms == []


@pytest.mark.asyncio
async def test_last_try_message_at_1030():
    h = Harness()
    h.failures[A] = [RuntimeError("boom")]
    await h.job.tick(at(10, 30))
    assert "last try" in h.dms[0]


def test_schedule_runs_from_6_to_1030_central():
    times = weekly_job.SCHEDULE_TIMES
    assert times[0] == datetime.time(6, 0, tzinfo=CT)
    assert times[-1] == datetime.time(10, 30, tzinfo=CT)
    assert len(times) == 10


# --- render_channel ---


def _result(name, albums=True):
    data = UserListeningData(display_name=name, artists={"X"}, albums=set(), tracks={("X", "song"): 3}, lastfm_username=name)
    tracks = type("T", (), {"tracks": ["t"]})()
    album_list = type("A", (), {"albums": ["a"] if albums else []})()
    return FetchResult(listening_data=data, top_artists=None, top_albums=album_list, top_tracks=tracks)


def _fetcher(fail: dict | None = None):
    fail = fail or {}

    async def fetch(session, username, display_name, period="7day"):
        if username in fail:
            raise fail[username]
        return _result(display_name)

    return fetch


async def _fake_collage(session, title, tracks, albums, artists):
    return {"title": title}, b"img"


LISTENERS = [Listener("alice", "Alice"), Listener("bob", "Bob"), Listener("cara", "Cara")]


@pytest.mark.asyncio
async def test_render_channel_builds_collages_then_summary():
    with patch.object(weekly_job, "fetch_user_listening_data", _fetcher()), \
            patch.object(weekly_job, "add_suggestions", AsyncMock()), \
            patch.object(weekly_job, "format_summary_text", lambda s: "SUMMARY"):
        items = await render_channel(None, LISTENERS, True, _fake_collage)
    assert [i["embed"]["title"] for i in items[:3]] == [
        "Alice's Weekly Collage", "Bob's Weekly Collage", "Cara's Weekly Collage",
    ]
    assert all(i["file"] == b"img" and i["filename"] == "collage.webp" for i in items[:3])
    assert items[3] == {"content": "SUMMARY", "embed": None, "file": None, "filename": None}


@pytest.mark.asyncio
async def test_strict_render_raises_on_temporary_lastfm_failure():
    fetch = _fetcher({"bob": LastFmError(29, "Too many requests")})
    with patch.object(weekly_job, "fetch_user_listening_data", fetch):
        with pytest.raises(LastFmError):
            await render_channel(None, LISTENERS, True, _fake_collage)


@pytest.mark.asyncio
async def test_strict_render_skips_unknown_user():
    fetch = _fetcher({"bob": LastFmError(6, "User not found")})
    with patch.object(weekly_job, "fetch_user_listening_data", fetch), \
            patch.object(weekly_job, "add_suggestions", AsyncMock()), \
            patch.object(weekly_job, "format_summary_text", lambda s: "SUMMARY"):
        items = await render_channel(None, LISTENERS, True, _fake_collage)
    assert [i["embed"]["title"] for i in items if i["embed"]] == ["Alice's Weekly Collage", "Cara's Weekly Collage"]


@pytest.mark.asyncio
async def test_lenient_render_skips_any_failure():
    fetch = _fetcher({"bob": ConnectionError("reset"), "cara": LastFmError(29, "slow down")})
    with patch.object(weekly_job, "fetch_user_listening_data", fetch):
        items = await render_channel(None, LISTENERS, False, _fake_collage)
    # Only Alice is left, so there's no group summary.
    assert [i["embed"]["title"] for i in items] == ["Alice's Weekly Collage"]
