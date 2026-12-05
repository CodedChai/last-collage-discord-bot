import datetime
import os
import sys
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

import pytest

from services import rewind_service
from services.lastfm_service import LastFmError
from services.rewind_job import CT, Group, RewindJob
from services.rewind_service import Member, RewindIncomplete, build_rewind

A = Group(1, 10, "Server A #music")
B = Group(2, 20, "Server B #music")
ITEMS = [("intro", "hello", None), ("collage", "c1", b"png1"), ("sync", "c2", b"png2")]


def at(hour, minute=0, day=25, month=12):
    return datetime.datetime(2026, month, day, hour, minute, tzinfo=CT)


class FakeStore:
    def __init__(self):
        self.rows: dict[tuple, list[dict]] = {}

    async def get(self, group, year):
        return [dict(r) for r in self.rows.get((group, year), [])]

    async def save(self, group, year, items):
        self.rows[(group, year)] = [
            {"position": i, "slug": s, "caption": c, "png": p, "posted_at": None}
            for i, (s, c, p) in enumerate(items)
        ]

    async def mark_posted(self, group, year, position):
        self.rows[(group, year)][position]["posted_at"] = "now"


class Harness:
    def __init__(self, groups=(A,)):
        self.groups = list(groups)
        self.store = FakeStore()
        self.render_calls = []
        self.failures: dict[Group, list[Exception]] = {}
        self.posts = []
        self.dms = []
        self.fail_post_after = None
        self.job = RewindJob(
            list_groups=self.list_groups, render=self.render, store=self.store,
            post=self.post, notify=self.notify, sleep=self.sleep,
        )

    async def list_groups(self):
        return self.groups

    async def render(self, group, year):
        self.render_calls.append(group)
        queue = self.failures.get(group)
        if queue:
            raise queue.pop(0)
        return ITEMS

    async def post(self, group, caption, png, filename):
        if self.fail_post_after is not None and len(self.posts) >= self.fail_post_after:
            raise ConnectionError("discord down")
        self.posts.append((group, caption, filename))

    async def notify(self, text):
        self.dms.append(text)

    async def sleep(self, _):
        pass


@pytest.mark.asyncio
async def test_does_nothing_outside_christmas():
    h = Harness()
    await h.job.tick(at(9, day=24))
    await h.job.tick(at(9, day=26))
    assert h.render_calls == [] and h.posts == [] and h.dms == []


@pytest.mark.asyncio
async def test_renders_early_and_dms_success_without_posting():
    h = Harness()
    await h.job.tick(at(3))
    assert h.render_calls == [A]
    assert h.posts == []
    assert len(h.dms) == 1 and "ready" in h.dms[0] and "2 cards" in h.dms[0]
    # A later early tick reuses the saved cards and doesn't DM again.
    await h.job.tick(at(3, 30))
    assert h.render_calls == [A] and len(h.dms) == 1


@pytest.mark.asyncio
async def test_retries_failed_render_and_alerts_only_from_8():
    h = Harness()
    h.failures[A] = [RewindIncomplete("chart failed")] * 3
    await h.job.tick(at(3))
    await h.job.tick(at(7, 30))
    assert h.dms == []  # too early to worry Connor
    await h.job.tick(at(8))
    assert len(h.dms) == 1 and "chart failed" in h.dms[0] and "Server A" in h.dms[0]
    await h.job.tick(at(8, 30))  # succeeds on the fourth try
    assert h.render_calls == [A] * 4
    assert "ready" in h.dms[-1]


@pytest.mark.asyncio
async def test_same_failure_is_only_reported_once():
    h = Harness()
    h.failures[A] = [RuntimeError("boom")] * 5
    await h.job.tick(at(8))
    await h.job.tick(at(8, 30))
    assert len(h.dms) == 1


@pytest.mark.asyncio
async def test_too_few_listeners_is_a_failure():
    h = Harness()

    async def none_render(group, year):
        return None

    h.job.render = none_render
    await h.job.tick(at(8))
    assert "not enough listening data" in h.dms[0]


@pytest.mark.asyncio
async def test_posts_at_9_in_order_and_dms():
    h = Harness(groups=(A, B))
    await h.job.tick(at(3))
    await h.job.tick(at(9))
    assert [(g, c) for g, c, _ in h.posts] == [
        (A, "hello"), (A, "c1"), (A, "c2"), (B, "hello"), (B, "c1"), (B, "c2"),
    ]
    assert h.posts[1][2] == "rewind_2026_01_collage.png"
    assert sum("posted in" in d for d in h.dms) == 2
    # Ticking again posts nothing new.
    await h.job.tick(at(9, 30))
    assert len(h.posts) == 6


@pytest.mark.asyncio
async def test_renders_at_9_if_nothing_saved_yet():
    h = Harness()
    await h.job.tick(at(9, 30))
    assert len(h.posts) == 3


@pytest.mark.asyncio
async def test_resumes_after_posting_failure_without_duplicates():
    h = Harness()
    await h.job.tick(at(3))
    h.fail_post_after = 1
    await h.job.tick(at(9))
    assert len(h.posts) == 1
    assert any("posting stopped" in d for d in h.dms)
    # Simulate a restart: new job, same store.
    h.fail_post_after = None
    h.job = RewindJob(h.list_groups, h.render, h.store, h.post, h.notify, h.sleep)
    await h.job.tick(at(9, 30))
    assert [c for _, c, _ in h.posts] == ["hello", "c1", "c2"]


@pytest.mark.asyncio
async def test_one_group_failing_does_not_block_the_other():
    h = Harness(groups=(A, B))
    h.failures[A] = [RuntimeError("boom")] * 20
    await h.job.tick(at(9))
    assert {g for g, _, _ in h.posts} == {B}
    assert any("Server A" in d and "boom" in d for d in h.dms)


@pytest.mark.asyncio
async def test_last_try_message_at_1030():
    h = Harness()
    h.failures[A] = [RuntimeError("boom")]
    await h.job.tick(at(10, 30))
    assert "last try" in h.dms[0]


@pytest.mark.asyncio
async def test_notify_failure_does_not_break_tick():
    h = Harness()

    async def broken(text):
        raise RuntimeError("DMs closed")

    h.job.notify = broken
    await h.job.tick(at(9))
    assert len(h.posts) == 3


# --- strict build_rewind ---


def _fake_fetch(fail_user=None, fail_code=None):
    async def fetch(session, params):
        if params.get("user") == fail_user:
            raise LastFmError(fail_code, "nope")
        return {}
    return fetch


@pytest.mark.asyncio
async def test_strict_build_raises_on_core_failure():
    members = [Member("alice", "Alice"), Member("bob", "Bob")]
    with patch("services.lastfm_service.fetch_lastfm_json", _fake_fetch("bob", 8)), \
            patch.object(rewind_service, "MAX_REQUESTS_PER_SECOND", 10_000):
        with pytest.raises(RewindIncomplete):
            await build_rewind(None, 2026, members, now=datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc))


@pytest.mark.asyncio
async def test_strict_build_skips_unknown_user():
    members = [Member("alice", "Alice"), Member("ghost", "Ghost")]
    with patch("services.lastfm_service.fetch_lastfm_json", _fake_fetch("ghost", 6)), \
            patch.object(rewind_service, "MAX_REQUESTS_PER_SECOND", 10_000):
        # No listens anywhere, so too few listeners rather than an error.
        assert await build_rewind(
            None, 2026, members, now=datetime.datetime(2026, 2, 1, tzinfo=datetime.timezone.utc)
        ) is None
