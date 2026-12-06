"""Weekly collages, rendered early and posted on time, built to survive restarts.

On each channel's collage day (America/Chicago) the bot wakes every 30 minutes
from 6:00 to 10:30 and runs the shared engine in services/durable_drop.py:

- Before 9:00 it fetches everyone's week, renders their collages and the group
  summary, and saves the finished messages to Postgres. If Last.fm fails for
  anyone, that channel is retried on the next wake.
- From 9:00 it posts the saved messages in order, marking each one, so a
  restart picks up where it left off without posting anything twice. A channel
  that still isn't rendered at 9:00 is rendered with whoever Last.fm returns.
- The owner gets a DM only when something is still failing from 8:00 on.

Last.fm's 7-day period counts back from when it's fetched, so a 6:00 render
covers 6 AM to 6 AM.
"""

import asyncio
import datetime
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional

from formatters.summary_formatter import format_summary_text, split_message
from services.durable_drop import CT, DurableDrop, Group, Store
from services.lastfm_service import LastFmError
from services.suggestion_service import add_suggestions
from services.summary_service import compute_group_summary
from services.weekly_collage_service import fetch_user_listening_data

logger = logging.getLogger("lastfm_collage_bot.weekly_job")

POST_AT = datetime.time(9, 0)
# Every 30 minutes from 6:00 to 10:30, so renders get several tries before 9
# and a restart around 9 still posts.
SCHEDULE_TIMES = [datetime.time(h, m, tzinfo=CT) for h in range(6, 11) for m in (0, 30)]

# Last.fm errors that won't fix themselves by 9:00, so the person is skipped
# instead of holding up the whole channel: 6 is "user not found".
SKIP_USER_ERRORS = {6}


@dataclass(frozen=True)
class Listener:
    lastfm_username: str
    display_name: str


async def render_channel(session, listeners: list[Listener], strict: bool, render_collage) -> list[dict]:
    """Every message for one channel's weekly post, in order.

    `render_collage(session, title, tracks, albums, artists)` returns
    (embed dict, image bytes or None). With strict, any Last.fm failure other
    than an unknown user raises so the whole channel can be retried later;
    otherwise that person is skipped, as the bot always did.
    """
    items: list[dict] = []
    listening = []
    # One person at a time keeps this far under Last.fm's 5 calls per second.
    for listener in listeners:
        try:
            result = await fetch_user_listening_data(session, listener.lastfm_username, listener.display_name)
        except LastFmError as e:
            if e.code in SKIP_USER_ERRORS or not strict:
                logger.warning(f"Skipping {listener.lastfm_username} this week: {e}")
                continue
            raise
        except Exception:
            if not strict:
                logger.warning(f"Skipping {listener.lastfm_username} this week", exc_info=True)
                continue
            raise
        listening.append(result.listening_data)
        has_albums = result.top_albums and result.top_albums.albums
        has_tracks = result.top_tracks and result.top_tracks.tracks
        if not (has_albums or has_tracks):
            continue
        embed, image = await render_collage(
            session, f"{listener.display_name}'s Weekly Collage",
            result.top_tracks, result.top_albums, result.top_artists,
        )
        items.append({
            "content": None, "embed": embed, "file": image,
            "filename": "collage.webp" if image is not None else None,
        })

    if len(listening) >= 2:
        summary = compute_group_summary(listening)
        await add_suggestions(session, summary, listening)
        for chunk in split_message(format_summary_text(summary)):
            items.append({"content": chunk, "embed": None, "file": None, "filename": None})
    return items


@dataclass
class WeeklyJob(DurableDrop):
    # Channels whose collage day is the given weekday.
    list_groups: Callable[[int], Awaitable[list[Group]]]
    # Render a channel's messages; strict is False once it's time to post.
    render: Callable[[Group, bool], Awaitable[Optional[list[dict]]]]
    store: Store
    post: Callable[[Group, dict], Awaitable[None]]
    notify: Callable[[str], Awaitable[None]]
    _sent: set[str] = field(default_factory=set)
    _running: asyncio.Lock = field(default_factory=asyncio.Lock)

    name = "Weekly collages"
    post_at = POST_AT

    def drop_key(self, now: datetime.datetime) -> datetime.date:
        return now.date()

    async def groups_for(self, day: datetime.date, now: datetime.datetime) -> list[Group]:
        return await self.list_groups(day.weekday())

    async def render_group(self, group: Group, day: datetime.date, now: datetime.datetime):
        # An empty list (nobody listened) means nothing to post, not a failure.
        return await self.render(group, now.time() < self.post_at)

    async def post_row(self, group: Group, day: datetime.date, row: dict) -> None:
        await self.post(group, row)
