"""A scheduled post that renders early, saves its results, and posts on time.

Both the Christmas Rewind and the weekly collages run on this. On a drop day
the bot wakes every 30 minutes through a morning window:

- Before the post time it renders any group that isn't saved yet, retrying on
  the next wake if Last.fm or anything else fails. Results go to Postgres.
- From the post time it posts saved messages that haven't been posted, in
  order, marking each as it goes, so a restart picks up where it left off.
- The owner gets a DM when something is still failing (from the alert time on,
  or on any failure after the post time). Subclasses can add more DMs.

`render` returning None counts as a failure (not enough data); an empty list
means there's simply nothing to post. A subclass is a dataclass that provides the attributes `list_groups`, `render`,
`store` and `notify` plus `_sent` and `_running`, and implements `drop_key`
and `post_row`.
"""

import asyncio
import datetime
import logging
from dataclasses import dataclass
from typing import Any, Hashable, Optional, Protocol
from zoneinfo import ZoneInfo

logger = logging.getLogger("lastfm_collage_bot.durable_drop")

CT = ZoneInfo("America/Chicago")


@dataclass(frozen=True)
class Group:
    guild_id: int
    channel_id: int
    label: str


class Store(Protocol):
    async def get(self, group: Group, key: Any) -> list[dict]: ...
    async def save(self, group: Group, key: Any, items: list) -> None: ...
    async def mark_posted(self, group: Group, key: Any, position: int) -> None: ...


class DurableDrop:
    name = "Drop"
    post_at = datetime.time(9, 0)
    alert_at = datetime.time(8, 0)
    last_try_at = datetime.time(10, 30)

    # Provided by the dataclass subclass.
    store: Store
    _sent: set[str]
    _running: asyncio.Lock

    # --- hooks ---

    def drop_key(self, now: datetime.datetime) -> Optional[Hashable]:
        """What this drop is saved under (a year, a date), or None if today isn't a drop day."""
        raise NotImplementedError

    async def groups_for(self, key, now: datetime.datetime) -> list[Group]:
        return await self.list_groups()

    async def render_group(self, group: Group, key, now: datetime.datetime) -> Optional[list]:
        return await self.render(group, key)

    async def post_row(self, group: Group, key, row: dict) -> None:
        raise NotImplementedError

    async def on_rendered(self, group: Group, key, items: list) -> None:
        pass

    async def on_posted(self, group: Group, key) -> None:
        pass

    def not_enough_data_text(self) -> str:
        return "not enough listening data"

    def failure_text(self, key, lines: list[str], last_try: bool) -> str:
        when = "That was the last try today." if last_try else \
            f"I'll keep retrying every 30 minutes until {self.last_try_at:%-I:%M %p}."
        return f"⚠️ {self.name} isn't done yet:\n" + "\n".join(lines) + f"\n{when}"

    # --- engine ---

    async def _notify_once(self, key: str, text: str) -> None:
        if key in self._sent:
            return
        self._sent.add(key)
        try:
            await self.notify(text)
        except Exception:
            logger.error(f"{self.name}: couldn't DM the owner: {text}", exc_info=True)

    async def _ensure_rendered(self, group: Group, key, now) -> tuple[list[dict], Optional[str]]:
        """Saved rows for the group, rendering them first if needed. Returns (rows, error)."""
        rows = await self.store.get(group, key)
        if rows:
            return rows, None
        try:
            items = await self.render_group(group, key, now)
        except Exception as e:
            logger.error(f"{self.name} render failed for {group.label}", exc_info=True)
            return [], f"{type(e).__name__}: {e}"
        if items is None:
            return [], self.not_enough_data_text()
        if not items:
            logger.info(f"{self.name}: nothing to post for {group.label}")
            return [], None
        await self.store.save(group, key, items)
        await self.on_rendered(group, key, items)
        return await self.store.get(group, key), None

    async def _post_remaining(self, group: Group, key, rows: list[dict]) -> int:
        pending = [r for r in rows if r["posted_at"] is None]
        for row in pending:
            await self.post_row(group, key, row)
            await self.store.mark_posted(group, key, row["position"])
        return len(pending)

    async def tick(self, now: datetime.datetime) -> None:
        """Do whatever this moment of the drop day calls for. Safe to call repeatedly."""
        now = now.astimezone(CT)
        key = self.drop_key(now)
        if key is None:
            return
        if self._running.locked():
            return
        async with self._running:
            posting = now.time() >= self.post_at
            failed: dict[Group, str] = {}
            for group in await self.groups_for(key, now):
                rows, error = await self._ensure_rendered(group, key, now)
                if error:
                    failed[group] = error
                    continue
                if not posting:
                    continue
                try:
                    posted = await self._post_remaining(group, key, rows)
                except Exception as e:
                    logger.error(f"{self.name} posting failed for {group.label}", exc_info=True)
                    failed[group] = f"posting stopped: {type(e).__name__}: {e}"
                    continue
                if posted:
                    await self.on_posted(group, key)
            if failed and (posting or now.time() >= self.alert_at):
                lines = [f"• **{g.label}**: {err}" for g, err in failed.items()]
                last_try = now.time() >= self.last_try_at
                await self._notify_once(
                    f"failed:{key}:" + "|".join(sorted(f"{g}:{err}" for g, err in failed.items())),
                    self.failure_text(key, lines, last_try),
                )
