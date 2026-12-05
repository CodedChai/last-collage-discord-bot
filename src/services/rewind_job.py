"""The Christmas morning Rewind drop, built to survive failures and restarts.

On Dec 25 (America/Chicago) the bot wakes every 30 minutes from 3:00 to 10:30:

- Before 9:00 it renders any group that isn't saved yet, retrying on the next
  wake if Last.fm or anything else fails. Finished cards go to Postgres.
- From 9:00 it posts saved cards that haven't been posted, one per message,
  marking each as it goes, so a restart picks up where it left off.
- The owner gets a DM when a group is rendered, when it's posted, and when
  something is still failing (from 8:00 on, or on any failure after 9:00).

`produce` is the one path that builds and renders a group. /test-rewind uses
it too, so a test run exercises exactly what Christmas will run.
"""

import asyncio
import datetime
import logging
from dataclasses import dataclass, field
from typing import Awaitable, Callable, Optional, Protocol
from zoneinfo import ZoneInfo

from formatters.rewind_formatter import caption, intro_text
from services.rewind_service import Member, RewindData, build_rewind
from utils.rewind_cards import Card, download_images, image_urls, render_cards

logger = logging.getLogger("lastfm_collage_bot.rewind_job")

CT = ZoneInfo("America/Chicago")
REWIND_MONTH, REWIND_DAY = 12, 25
FAILURE_ALERT_AT = datetime.time(8, 0)
POST_AT = datetime.time(9, 0)
# Every 30 minutes from 3:00 to 10:30, so renders get several tries before 9
# and a restart around 9 still posts.
SCHEDULE_TIMES = [datetime.time(h, m, tzinfo=CT) for h in range(3, 11) for m in (0, 30)]
# Seconds between cards in the channel.
CARD_POST_DELAY = 20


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


@dataclass(frozen=True)
class Group:
    guild_id: int
    channel_id: int
    label: str


class Store(Protocol):
    async def get(self, group: Group, year: int) -> list[dict]: ...
    async def save(self, group: Group, year: int, items: list[tuple[str, str, Optional[bytes]]]) -> None: ...
    async def mark_posted(self, group: Group, year: int, position: int) -> None: ...


@dataclass
class RewindJob:
    list_groups: Callable[[], Awaitable[list[Group]]]
    render: Callable[[Group, int], Awaitable[Optional[list[tuple[str, str, Optional[bytes]]]]]]
    store: Store
    post: Callable[[Group, str, Optional[bytes], str], Awaitable[None]]
    notify: Callable[[str], Awaitable[None]]
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    # Notes already DMed, so each one is only sent once.
    _sent: set[str] = field(default_factory=set)
    _running: asyncio.Lock = field(default_factory=asyncio.Lock)

    async def _notify_once(self, key: str, text: str) -> None:
        if key in self._sent:
            return
        self._sent.add(key)
        try:
            await self.notify(text)
        except Exception:
            logger.error(f"Rewind: couldn't DM the owner: {text}", exc_info=True)

    async def _ensure_rendered(self, group: Group, year: int) -> tuple[list[dict], Optional[str]]:
        """Saved rows for the group, rendering them first if needed. Returns (rows, error)."""
        rows = await self.store.get(group, year)
        if rows:
            return rows, None
        try:
            items = await self.render(group, year)
        except Exception as e:
            logger.error(f"Rewind render failed for {group.label}", exc_info=True)
            return [], f"{type(e).__name__}: {e}"
        if items is None:
            return [], "not enough listening data this year"
        await self.store.save(group, year, items)
        await self._notify_once(
            f"rendered:{group}", f"✅ Rewind {year} is ready for **{group.label}** "
            f"({len(items) - 1} cards). It posts at 9:00 AM CT."
        )
        return await self.store.get(group, year), None

    async def _post_remaining(self, group: Group, year: int, rows: list[dict]) -> int:
        pending = [r for r in rows if r["posted_at"] is None]
        for k, row in enumerate(pending):
            if k:
                await self.sleep(CARD_POST_DELAY)
            filename = f"rewind_{year}_{row['position']:02d}_{row['slug']}.png"
            await self.post(group, row["caption"], row["png"], filename)
            await self.store.mark_posted(group, year, row["position"])
        return len(pending)

    async def tick(self, now: datetime.datetime) -> None:
        """Do whatever this moment of Christmas morning calls for. Safe to call repeatedly."""
        now = now.astimezone(CT)
        if (now.month, now.day) != (REWIND_MONTH, REWIND_DAY):
            return
        if self._running.locked():
            return
        async with self._running:
            year = now.year
            posting = now.time() >= POST_AT
            failed: dict[Group, str] = {}
            for group in await self.list_groups():
                rows, error = await self._ensure_rendered(group, year)
                if error:
                    failed[group] = error
                    continue
                if not posting:
                    continue
                try:
                    posted = await self._post_remaining(group, year, rows)
                except Exception as e:
                    logger.error(f"Rewind posting failed for {group.label}", exc_info=True)
                    failed[group] = f"posting stopped: {type(e).__name__}: {e}"
                    continue
                if posted:
                    await self._notify_once(
                        f"posted:{group}", f"🎁 Rewind {year} is posted in **{group.label}**."
                    )
            if failed and (posting or now.time() >= FAILURE_ALERT_AT):
                lines = [f"• **{g.label}**: {err}" for g, err in failed.items()]
                when = "I'll keep retrying every 30 minutes until 10:30 AM." if now.time() < datetime.time(10, 30) \
                    else "That was the last try today. Run /test-rewind to check it."
                await self._notify_once(
                    "failed:" + "|".join(sorted(f"{g}:{err}" for g, err in failed.items())),
                    f"⚠️ Rewind {year} isn't done yet:\n" + "\n".join(lines) + f"\n{when}",
                )
