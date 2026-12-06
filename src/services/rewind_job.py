"""The Christmas morning Rewind drop, built to survive failures and restarts.

On Dec 25 (America/Chicago) the bot wakes every 30 minutes from 3:00 to 10:30:

- Before 9:00 it renders any group that isn't saved yet, retrying on the next
  wake if Last.fm or anything else fails. Finished cards go to Postgres.
- From 9:00 it posts saved cards that haven't been posted, back to back, one
  per message, marking each as it goes, so a restart picks up where it left off.
- The owner gets a DM when a group is rendered, when it's posted, and when
  something is still failing (from 8:00 on, or on any failure after 9:00).

`produce` is the one path that builds and renders a group. /test-rewind uses
it too, so a test run exercises exactly what Christmas will run. The
render-early/post-on-time engine is shared with the weekly collages, in
services/durable_drop.py.
"""

import asyncio
import datetime
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional


from formatters.rewind_formatter import caption, intro_text
from services.durable_drop import CT, DurableDrop, Group, Store
from services.rewind_service import Member, RewindData, build_rewind
from utils.rewind_cards import Card, download_images, image_urls, render_cards

logger = logging.getLogger("lastfm_collage_bot.rewind_job")

REWIND_MONTH, REWIND_DAY = 12, 25
FAILURE_ALERT_AT = datetime.time(8, 0)
POST_AT = datetime.time(9, 0)
# Every 30 minutes from 3:00 to 10:30, so renders get several tries before 9
# and a restart around 9 still posts.
SCHEDULE_TIMES = [datetime.time(h, m, tzinfo=CT) for h in range(3, 11) for m in (0, 30)]


@dataclass
class Produced:
    data: RewindData
    cards: list[Card]

    def items(self) -> list[tuple[str, str, Optional[bytes]]]:
        """(slug, caption, png) in posting order; the intro text comes first with no image."""
        return [("intro", intro_text(self.data), None)] + [
            (c.slug, caption(c.slug, self.data), c.png) for c in self.cards
        ]


async def produce(session, year: int, members: list[Member]) -> Optional[Produced]:
    """Build and render a group's Rewind. Raises if core data is missing; None if too few listeners."""
    data = await build_rewind(session, year, members, strict=True)
    if data is None:
        return None
    images = await download_images(session, image_urls(data))
    cards = await asyncio.to_thread(render_cards, data, images)
    if not cards:
        raise RuntimeError("No cards rendered")
    return Produced(data, cards)


@dataclass
class RewindJob(DurableDrop):
    list_groups: Callable[[], Awaitable[list[Group]]]
    render: Callable[[Group, int], Awaitable[Optional[list[tuple[str, str, Optional[bytes]]]]]]
    store: Store
    post: Callable[[Group, str, Optional[bytes], str], Awaitable[None]]
    notify: Callable[[str], Awaitable[None]]
    # Notes already DMed, so each one is only sent once.
    _sent: set[str] = field(default_factory=set)
    _running: asyncio.Lock = field(default_factory=asyncio.Lock)

    name = "Rewind"
    post_at = POST_AT
    alert_at = FAILURE_ALERT_AT

    def drop_key(self, now: datetime.datetime) -> Optional[int]:
        return now.year if (now.month, now.day) == (REWIND_MONTH, REWIND_DAY) else None

    async def post_row(self, group: Group, year: int, row: dict) -> None:
        filename = f"rewind_{year}_{row['position']:02d}_{row['slug']}.png"
        await self.post(group, row["caption"], row["png"], filename)

    async def on_rendered(self, group: Group, year: int, items: list) -> None:
        await self._notify_once(
            f"rendered:{group}", f"✅ Rewind {year} is ready for **{group.label}** "
            f"({len(items) - 1} cards). It posts at 9:00 AM CT."
        )

    async def on_posted(self, group: Group, year: int) -> None:
        await self._notify_once(f"posted:{group}", f"🎁 Rewind {year} is posted in **{group.label}**.")

    def not_enough_data_text(self) -> str:
        return "not enough listening data this year"

    def failure_text(self, year: int, lines: list[str], last_try: bool) -> str:
        when = "That was the last try today. Run /test-rewind to check it." if last_try \
            else "I'll keep retrying every 30 minutes until 10:30 AM."
        return f"⚠️ Rewind {year} isn't done yet:\n" + "\n".join(lines) + f"\n{when}"
