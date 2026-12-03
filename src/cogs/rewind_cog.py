"""Rewind preview: an owner-only command, registered only in the test server.

There is no scheduled post yet. The command builds a group's Rewind from the
database and shows it only to the person who ran it (or, if asked, posts it in
the channel the command was run in). It never sends anything to the group's
own server.
"""

import asyncio
import datetime
import io
import logging
import os
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands
from dotenv import load_dotenv

from formatters.rewind_formatter import caption, intro_text
from services.db_service import get_all_weekly_schedules
from services.metrics_service import track_command
from services.rewind_service import Member, build_rewind
from services.weekly_collage_service import fetch_member_safe, get_display_name
from utils.rewind_cards import download_images, image_urls, render_cards

load_dotenv()

logger = logging.getLogger("lastfm_collage_bot.rewind_cog")


def test_guild_id() -> Optional[int]:
    value = os.getenv("REWIND_TEST_GUILD_ID", "").strip()
    return int(value) if value.isdigit() else None


# Seconds between cards when posting in the channel.
PREVIEW_POST_DELAY = 3
# Discord allows 10 attachments per message.
FILES_PER_MESSAGE = 10


async def group_members(bot: commands.Bot, guild_id: int, channel_id: int) -> list[Member]:
    schedules = [
        s for s in await get_all_weekly_schedules()
        if s.guild_id == guild_id and s.channel_id == channel_id
    ]
    guild = bot.get_guild(guild_id)
    members = []
    for s in schedules:
        member = await fetch_member_safe(guild, s.discord_user_id) if guild else None
        avatar = member.display_avatar.replace(size=256, static_format="png").url if member else None
        members.append(Member(s.lastfm_username, get_display_name(member, s.lastfm_username), avatar))
    return members


class RewindCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def group_choices(self, interaction: discord.Interaction, current: str) -> list[app_commands.Choice[str]]:
        schedules = await get_all_weekly_schedules()
        counts: dict[tuple[int, int], int] = {}
        for s in schedules:
            counts[(s.guild_id, s.channel_id)] = counts.get((s.guild_id, s.channel_id), 0) + 1
        choices = []
        for (guild_id, channel_id), count in sorted(counts.items(), key=lambda kv: -kv[1]):
            guild = self.bot.get_guild(guild_id)
            channel = guild.get_channel(channel_id) if guild else None
            label = f"{guild.name if guild else guild_id} #{channel.name if channel else channel_id} ({count} people)"
            if current.lower() in label.lower():
                choices.append(app_commands.Choice(name=label[:100], value=f"{guild_id}:{channel_id}"))
        return choices[:25]

    @app_commands.command(name="rewind-preview", description="[OWNER] Preview a group's Rewind. Only you see it.")
    @app_commands.describe(
        group="Which weekly-collage group to build it for",
        post_here="Post the cards in this channel, one per message, instead of only to you",
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    @track_command("rewind_preview")
    async def rewind_preview(self, interaction: discord.Interaction, group: str, post_here: bool = False):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Only the bot owner can run this.", ephemeral=True)
            return
        if interaction.guild_id != test_guild_id():
            await interaction.response.send_message("This only runs in the test server.", ephemeral=True)
            return
        try:
            guild_id, channel_id = (int(x) for x in group.split(":"))
        except ValueError:
            await interaction.response.send_message("Pick a group from the list.", ephemeral=True)
            return

        await interaction.response.defer(ephemeral=True, thinking=True)
        members = await group_members(self.bot, guild_id, channel_id)
        if len(members) < 2:
            await interaction.followup.send("That group needs at least 2 people.", ephemeral=True)
            return

        year = datetime.date.today().year
        try:
            data = await build_rewind(self.bot.session, year, members)
            if data is None:
                await interaction.followup.send("Not enough listening data this year.", ephemeral=True)
                return
            images = await download_images(self.bot.session, image_urls(data))
            cards = await asyncio.to_thread(render_cards, data, images)
        except Exception as e:
            logger.error("Rewind preview failed", exc_info=True)
            await interaction.followup.send(f"Rewind failed: {e}", ephemeral=True)
            return

        if post_here:
            await interaction.followup.send(f"Posting {len(cards)} cards here.", ephemeral=True)
            channel = interaction.channel
            await channel.send("**[REWIND PREVIEW]** " + intro_text(data))
            for card in cards:
                await asyncio.sleep(PREVIEW_POST_DELAY)
                await channel.send(
                    caption(card.slug, data),
                    file=discord.File(io.BytesIO(card.png), filename=f"rewind_{card.slug}.png"),
                )
            return

        await interaction.followup.send("**[REWIND PREVIEW]** " + intro_text(data), ephemeral=True)
        for start in range(0, len(cards), FILES_PER_MESSAGE):
            batch = cards[start:start + FILES_PER_MESSAGE]
            files = [
                discord.File(io.BytesIO(c.png), filename=f"{start + k + 1:02d}_{c.slug}.png")
                for k, c in enumerate(batch)
            ]
            await interaction.followup.send(files=files, ephemeral=True)
        captions = "\n\n".join(t for c in cards if (t := caption(c.slug, data)))
        for chunk in _chunks(captions):
            await interaction.followup.send(chunk, ephemeral=True)

    @rewind_preview.autocomplete("group")
    async def _group_autocomplete(self, interaction: discord.Interaction, current: str):
        if not await self.bot.is_owner(interaction.user):
            return []
        return await self.group_choices(interaction, current)


def _chunks(text: str, limit: int = 2000) -> list[str]:
    out, buf = [], ""
    for para in text.split("\n\n"):
        candidate = f"{buf}\n\n{para}" if buf else para
        if len(candidate) > limit and buf:
            out.append(buf)
            buf = para
        else:
            buf = candidate
    if buf:
        out.append(buf[:limit])
    return out
