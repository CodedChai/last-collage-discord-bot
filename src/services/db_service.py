import datetime
import json
import logging
import os
import time
from contextlib import asynccontextmanager

import asyncpg

from models import ChannelScheduleSettings, UserPreference, WeeklySchedule
from services.metrics_service import DB_QUERY_LATENCY, DB_QUERY_COUNT

logger = logging.getLogger("lastfm_collage_bot.db_service")

DATABASE_URL = os.getenv("DATABASE_URL")

# Saved weekly collage messages are only needed until they're posted.
WEEKLY_POSTS_KEEP_DAYS = 30


class DatabaseService:
    def __init__(self) -> None:
        self.pool: asyncpg.Pool | None = None

    async def init(self) -> None:
        self.pool = await asyncpg.create_pool(DATABASE_URL)
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS user_preferences (
                    discord_user_id BIGINT PRIMARY KEY,
                    lastfm_username TEXT NOT NULL
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weekly_schedules (
                    lastfm_username TEXT NOT NULL,
                    guild_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    discord_user_id BIGINT NOT NULL,
                    PRIMARY KEY (lastfm_username, guild_id)
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS channel_schedule_settings (
                    guild_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    day_of_week INTEGER NOT NULL DEFAULT 6,
                    PRIMARY KEY (guild_id, channel_id)
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS rewind_cards (
                    guild_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    year INTEGER NOT NULL,
                    position INTEGER NOT NULL,
                    slug TEXT NOT NULL,
                    caption TEXT NOT NULL,
                    png BYTEA,
                    posted_at TIMESTAMPTZ,
                    PRIMARY KEY (guild_id, channel_id, year, position)
                )
                """
            )
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS weekly_posts (
                    guild_id BIGINT NOT NULL,
                    channel_id BIGINT NOT NULL,
                    post_date DATE NOT NULL,
                    position INTEGER NOT NULL,
                    content TEXT,
                    embed JSONB,
                    file BYTEA,
                    filename TEXT,
                    posted_at TIMESTAMPTZ,
                    PRIMARY KEY (guild_id, channel_id, post_date, position)
                )
                """
            )
        logger.info("Database initialized")

    async def close(self) -> None:
        if self.pool:
            await self.pool.close()
            self.pool = None
        logger.info("Database connection pool closed")

    @asynccontextmanager
    async def _track_query(self, operation: str):
        start = time.perf_counter()
        status = "success"
        try:
            yield
        except Exception:
            status = "error"
            raise
        finally:
            duration = time.perf_counter() - start
            DB_QUERY_LATENCY.record(duration, {"operation": operation})
            DB_QUERY_COUNT.add(1, {"operation": operation, "status": status})

    async def get_lastfm_username(self, discord_user_id: int) -> str | None:
        async with self._track_query("get_lastfm_username"):
            row = await self.pool.fetchrow(
                "SELECT lastfm_username FROM user_preferences WHERE discord_user_id = $1",
                discord_user_id,
            )
            return row["lastfm_username"] if row else None

    async def save_user_preference(self, preference: UserPreference):
        async with self._track_query("save_user_preference"):
            await self.pool.execute(
                """
                INSERT INTO user_preferences (discord_user_id, lastfm_username)
                VALUES ($1, $2)
                ON CONFLICT(discord_user_id) DO UPDATE SET lastfm_username = excluded.lastfm_username
                """,
                preference.discord_user_id,
                preference.lastfm_username,
            )

    async def save_weekly_schedule(self, schedule: WeeklySchedule):
        async with self._track_query("save_weekly_schedule"):
            await self.pool.execute(
                """
                INSERT INTO weekly_schedules (lastfm_username, guild_id, channel_id, discord_user_id)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT(lastfm_username, guild_id) DO UPDATE SET
                    channel_id = excluded.channel_id,
                    discord_user_id = excluded.discord_user_id
                """,
                schedule.lastfm_username,
                schedule.guild_id,
                schedule.channel_id,
                schedule.discord_user_id,
            )

    async def get_weekly_schedules_for_channel(
        self, guild_id: int, channel_id: int
    ) -> list[WeeklySchedule]:
        async with self._track_query("get_weekly_schedules_for_channel"):
            rows = await self.pool.fetch(
                "SELECT lastfm_username, guild_id, channel_id, discord_user_id FROM weekly_schedules WHERE guild_id = $1 AND channel_id = $2",
                guild_id,
                channel_id,
            )
            return [
                WeeklySchedule(
                    lastfm_username=row["lastfm_username"],
                    guild_id=row["guild_id"],
                    channel_id=row["channel_id"],
                    discord_user_id=row["discord_user_id"],
                )
                for row in rows
            ]

    async def get_scheduled_guild_ids(self) -> list[int]:
        async with self._track_query("get_scheduled_guild_ids"):
            rows = await self.pool.fetch("SELECT DISTINCT guild_id FROM weekly_schedules")
            return [row["guild_id"] for row in rows]

    async def get_weekly_subscriber_count(self, guild_id: int, channel_id: int) -> int:
        async with self._track_query("get_weekly_subscriber_count"):
            count = await self.pool.fetchval(
                "SELECT COUNT(DISTINCT discord_user_id) FROM weekly_schedules WHERE guild_id = $1 AND channel_id = $2",
                guild_id,
                channel_id,
            )
            return count or 0

    async def delete_weekly_schedule(self, discord_user_id: int, guild_id: int) -> bool:
        async with self._track_query("delete_weekly_schedule"):
            result = await self.pool.execute(
                "DELETE FROM weekly_schedules WHERE discord_user_id = $1 AND guild_id = $2",
                discord_user_id,
                guild_id,
            )
            return result != "DELETE 0"

    async def get_all_weekly_schedules(self) -> list[WeeklySchedule]:
        async with self._track_query("get_all_weekly_schedules"):
            rows = await self.pool.fetch(
                "SELECT lastfm_username, guild_id, channel_id, discord_user_id FROM weekly_schedules"
            )
            return [
                WeeklySchedule(
                    lastfm_username=row["lastfm_username"],
                    guild_id=row["guild_id"],
                    channel_id=row["channel_id"],
                    discord_user_id=row["discord_user_id"],
                )
                for row in rows
            ]

    async def save_channel_schedule_day(
        self, guild_id: int, channel_id: int, day_of_week: int
    ) -> None:
        async with self._track_query("save_channel_schedule_day"):
            await self.pool.execute(
                """
                INSERT INTO channel_schedule_settings (guild_id, channel_id, day_of_week)
                VALUES ($1, $2, $3)
                ON CONFLICT(guild_id, channel_id) DO UPDATE SET day_of_week = excluded.day_of_week
                """,
                guild_id,
                channel_id,
                day_of_week,
            )

    async def get_channel_schedule_day(
        self, guild_id: int, channel_id: int
    ) -> int | None:
        async with self._track_query("get_channel_schedule_day"):
            return await self.pool.fetchval(
                "SELECT day_of_week FROM channel_schedule_settings WHERE guild_id = $1 AND channel_id = $2",
                guild_id,
                channel_id,
            )

    async def get_all_channel_schedule_settings(self) -> list[ChannelScheduleSettings]:
        async with self._track_query("get_all_channel_schedule_settings"):
            rows = await self.pool.fetch(
                "SELECT guild_id, channel_id, day_of_week FROM channel_schedule_settings"
            )
            return [
                ChannelScheduleSettings(
                    guild_id=row["guild_id"],
                    channel_id=row["channel_id"],
                    day_of_week=row["day_of_week"],
                )
                for row in rows
            ]

    # --- Rewind: rendered cards saved before posting, so a restart can resume ---

    async def save_rewind(self, guild_id: int, channel_id: int, year: int, items: list[tuple[str, str, bytes | None]]) -> None:
        """Replace a group's saved Rewind with items (slug, caption, png), in posting order."""
        async with self._track_query("save_rewind"):
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "DELETE FROM rewind_cards WHERE guild_id = $1 AND channel_id = $2 AND year = $3",
                        guild_id, channel_id, year,
                    )
                    await conn.executemany(
                        """
                        INSERT INTO rewind_cards (guild_id, channel_id, year, position, slug, caption, png)
                        VALUES ($1, $2, $3, $4, $5, $6, $7)
                        """,
                        [(guild_id, channel_id, year, i, slug, cap, png) for i, (slug, cap, png) in enumerate(items)],
                    )

    async def get_rewind(self, guild_id: int, channel_id: int, year: int) -> list[dict]:
        async with self._track_query("get_rewind"):
            rows = await self.pool.fetch(
                """
                SELECT position, slug, caption, png, posted_at FROM rewind_cards
                WHERE guild_id = $1 AND channel_id = $2 AND year = $3 ORDER BY position
                """,
                guild_id, channel_id, year,
            )
            return [dict(r) for r in rows]

    async def mark_rewind_posted(self, guild_id: int, channel_id: int, year: int, position: int) -> None:
        async with self._track_query("mark_rewind_posted"):
            await self.pool.execute(
                """
                UPDATE rewind_cards SET posted_at = now()
                WHERE guild_id = $1 AND channel_id = $2 AND year = $3 AND position = $4
                """,
                guild_id, channel_id, year, position,
            )

    # --- Weekly collages: rendered messages saved before posting, so a restart can resume ---

    async def save_weekly_posts(self, guild_id: int, channel_id: int, post_date: datetime.date, items: list[dict]) -> None:
        """Replace a channel's saved weekly messages for a date, in posting order.

        Each item has content, embed (a dict), file (bytes) and filename, any of
        which may be None. Saved messages older than WEEKLY_POSTS_KEEP_DAYS are
        cleared out at the same time.
        """
        async with self._track_query("save_weekly_posts"):
            async with self.pool.acquire() as conn:
                async with conn.transaction():
                    await conn.execute(
                        "DELETE FROM weekly_posts WHERE post_date < $1",
                        post_date - datetime.timedelta(days=WEEKLY_POSTS_KEEP_DAYS),
                    )
                    await conn.execute(
                        "DELETE FROM weekly_posts WHERE guild_id = $1 AND channel_id = $2 AND post_date = $3",
                        guild_id, channel_id, post_date,
                    )
                    await conn.executemany(
                        """
                        INSERT INTO weekly_posts (guild_id, channel_id, post_date, position, content, embed, file, filename)
                        VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7, $8)
                        """,
                        [
                            (
                                guild_id, channel_id, post_date, i, item.get("content"),
                                json.dumps(item["embed"]) if item.get("embed") is not None else None,
                                item.get("file"), item.get("filename"),
                            )
                            for i, item in enumerate(items)
                        ],
                    )

    async def get_weekly_posts(self, guild_id: int, channel_id: int, post_date: datetime.date) -> list[dict]:
        async with self._track_query("get_weekly_posts"):
            rows = await self.pool.fetch(
                """
                SELECT position, content, embed, file, filename, posted_at FROM weekly_posts
                WHERE guild_id = $1 AND channel_id = $2 AND post_date = $3 ORDER BY position
                """,
                guild_id, channel_id, post_date,
            )
            out = []
            for r in rows:
                row = dict(r)
                if row["embed"] is not None:
                    row["embed"] = json.loads(row["embed"])
                out.append(row)
            return out

    async def mark_weekly_post_posted(self, guild_id: int, channel_id: int, post_date: datetime.date, position: int) -> None:
        async with self._track_query("mark_weekly_post_posted"):
            await self.pool.execute(
                """
                UPDATE weekly_posts SET posted_at = now()
                WHERE guild_id = $1 AND channel_id = $2 AND post_date = $3 AND position = $4
                """,
                guild_id, channel_id, post_date, position,
            )


_db: DatabaseService | None = None


def get_db() -> DatabaseService:
    if _db is None:
        raise RuntimeError("DatabaseService not initialized; call init_db() first")
    return _db


async def init_db():
    global _db
    _db = DatabaseService()
    await _db.init()


async def close_db():
    global _db
    if _db:
        await _db.close()
        _db = None


async def get_lastfm_username(discord_user_id: int) -> str | None:
    return await get_db().get_lastfm_username(discord_user_id)


async def save_user_preference(preference: UserPreference):
    await get_db().save_user_preference(preference)


async def save_weekly_schedule(schedule: WeeklySchedule):
    await get_db().save_weekly_schedule(schedule)


async def get_weekly_schedules_for_channel(
    guild_id: int, channel_id: int
) -> list[WeeklySchedule]:
    return await get_db().get_weekly_schedules_for_channel(guild_id, channel_id)


async def get_scheduled_guild_ids() -> list[int]:
    return await get_db().get_scheduled_guild_ids()


async def get_weekly_subscriber_count(guild_id: int, channel_id: int) -> int:
    return await get_db().get_weekly_subscriber_count(guild_id, channel_id)


async def delete_weekly_schedule(discord_user_id: int, guild_id: int) -> bool:
    return await get_db().delete_weekly_schedule(discord_user_id, guild_id)


async def get_all_weekly_schedules() -> list[WeeklySchedule]:
    return await get_db().get_all_weekly_schedules()


async def save_channel_schedule_day(
    guild_id: int, channel_id: int, day_of_week: int
) -> None:
    await get_db().save_channel_schedule_day(guild_id, channel_id, day_of_week)


async def get_channel_schedule_day(guild_id: int, channel_id: int) -> int | None:
    return await get_db().get_channel_schedule_day(guild_id, channel_id)


async def get_all_channel_schedule_settings() -> list[ChannelScheduleSettings]:
    return await get_db().get_all_channel_schedule_settings()


async def save_rewind(guild_id: int, channel_id: int, year: int, items: list[tuple[str, str, bytes | None]]) -> None:
    await get_db().save_rewind(guild_id, channel_id, year, items)


async def get_rewind(guild_id: int, channel_id: int, year: int) -> list[dict]:
    return await get_db().get_rewind(guild_id, channel_id, year)


async def mark_rewind_posted(guild_id: int, channel_id: int, year: int, position: int) -> None:
    await get_db().mark_rewind_posted(guild_id, channel_id, year, position)


async def save_weekly_posts(guild_id: int, channel_id: int, post_date: datetime.date, items: list[dict]) -> None:
    await get_db().save_weekly_posts(guild_id, channel_id, post_date, items)


async def get_weekly_posts(guild_id: int, channel_id: int, post_date: datetime.date) -> list[dict]:
    return await get_db().get_weekly_posts(guild_id, channel_id, post_date)


async def mark_weekly_post_posted(guild_id: int, channel_id: int, post_date: datetime.date, position: int) -> None:
    await get_db().mark_weekly_post_posted(guild_id, channel_id, post_date, position)
