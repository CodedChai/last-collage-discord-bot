"""Rewind: the Christmas morning drop and the owner-only /test-rewind preview.

The drop itself lives in services/rewind_job.py; this cog schedules it, hands it
the bot's Discord and database pieces, and DMs the owner. /test-rewind builds
the chosen group's Rewind through the same `produce` path and shows it only to
the person who ran it (or posts it in the current channel if asked). It never
sends anything to the chosen group's channel.
"""

import datetime
import io
import logging

import discord
from discord import app_commands
from discord.ext import commands, tasks

from services.db_service import get_all_weekly_schedules, get_rewind, mark_rewind_posted, save_rewind
from services.metrics_service import track_command
from services.rewind_job import SCHEDULE_TIMES, Group, RewindJob, produce
from services.rewind_service import Member
from services.weekly_collage_service import fetch_member_safe, get_display_name

logger = logging.getLogger("lastfm_collage_bot.rewind_cog")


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


class DbStore:
    async def get(self, group: Group, year: int) -> list[dict]:
        return await get_rewind(group.guild_id, group.channel_id, year)

    async def save(self, group: Group, year: int, items) -> None:
        await save_rewind(group.guild_id, group.channel_id, year, items)

    async def mark_posted(self, group: Group, year: int, position: int) -> None:
        await mark_rewind_posted(group.guild_id, group.channel_id, year, position)


class RewindCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.job = RewindJob(
            list_groups=self.list_groups,
            render=self.render_group,
            store=DbStore(),
            post=self.post_card,
            notify=self.dm_owner,
        )

    async def cog_load(self):
        self.christmas_drop.start()

    async def cog_unload(self):
        self.christmas_drop.cancel()

    @tasks.loop(time=SCHEDULE_TIMES)
    async def christmas_drop(self):
        await self.job.tick(datetime.datetime.now(datetime.timezone.utc))

    @christmas_drop.before_loop
    async def _before_christmas_drop(self):
        await self.bot.wait_until_ready()

    # --- pieces the job needs ---

    async def list_groups(self) -> list[Group]:
        """Every weekly-collage channel with at least 2 people."""
        counts: dict[tuple[int, int], int] = {}
        for s in await get_all_weekly_schedules():
            counts[(s.guild_id, s.channel_id)] = counts.get((s.guild_id, s.channel_id), 0) + 1
        groups = []
        for (guild_id, channel_id), count in sorted(counts.items()):
            if count < 2:
                continue
            guild = self.bot.get_guild(guild_id)
            channel = guild.get_channel(channel_id) if guild else None
            label = f"{guild.name if guild else guild_id} #{channel.name if channel else channel_id}"
            groups.append(Group(guild_id, channel_id, label))
        return groups

    async def render_group(self, group: Group, year: int):
        members = await group_members(self.bot, group.guild_id, group.channel_id)
        produced = await produce(self.bot.session, year, members)
        return produced.items() if produced else None

    async def post_card(self, group: Group, text: str, png, filename: str) -> None:
        channel = self.bot.get_channel(group.channel_id) or await self.bot.fetch_channel(group.channel_id)
        if png is None:
            await channel.send(text)
        else:
            await channel.send(text or None, file=discord.File(io.BytesIO(png), filename=filename))

    async def dm_owner(self, text: str) -> None:
        app = await self.bot.application_info()
        owner = app.team.owner if app.team and app.team.owner else app.owner
        await owner.send(text)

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

    @app_commands.command(name="test-rewind", description="[OWNER] Preview a group's Rewind and get a test DM. Only you see it.")
    @app_commands.describe(
        group="Which weekly-collage group to build it for",
        post_here="Post the cards in this channel, one per message, instead of only to you",
    )
    @app_commands.default_permissions(administrator=True)
    @app_commands.guild_only()
    @track_command("test_rewind")
    async def rewind_preview(self, interaction: discord.Interaction, group: str, post_here: bool = False):
        if not await self.bot.is_owner(interaction.user):
            await interaction.response.send_message("Only the bot owner can run this.", ephemeral=True)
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
            produced = await produce(self.bot.session, year, members)
        except Exception as e:
            logger.error("Rewind preview failed", exc_info=True)
            await interaction.followup.send(f"Rewind failed: {e}", ephemeral=True)
            return
        if produced is None:
            await interaction.followup.send("Not enough listening data this year.", ephemeral=True)
            return
        items = produced.items()
        intro = items[0][1]
        # Check the Christmas DMs can reach the owner, the same way the job sends them.
        try:
            await self.dm_owner(
                f"🧪 Test DM from /test-rewind: Rewind {year} rendered {len(items) - 1} cards. "
                "On Christmas you'll get ready, posted and failure DMs here."
            )
        except Exception as e:
            logger.error("Rewind test DM failed", exc_info=True)
            await interaction.followup.send(
                f"⚠️ I couldn't DM you ({type(e).__name__}: {e}), so Christmas status DMs won't arrive. "
                "Check that you share a server with the bot and allow DMs from its members.",
                ephemeral=True,
            )
        cards = [(slug, cap, png) for slug, cap, png in items[1:]]

        if post_here:
            await interaction.followup.send(f"Posting {len(cards)} cards here.", ephemeral=True)
            channel = interaction.channel
            await channel.send("**[REWIND PREVIEW]** " + intro)
            for slug, cap, png in cards:
                await channel.send(cap or None, file=discord.File(io.BytesIO(png), filename=f"rewind_{slug}.png"))
            return

        await interaction.followup.send("**[REWIND PREVIEW]** " + intro, ephemeral=True)
        for start in range(0, len(cards), FILES_PER_MESSAGE):
            batch = cards[start:start + FILES_PER_MESSAGE]
            files = [
                discord.File(io.BytesIO(png), filename=f"{start + k + 1:02d}_{slug}.png")
                for k, (slug, _cap, png) in enumerate(batch)
            ]
            await interaction.followup.send(files=files, ephemeral=True)
        captions = "\n\n".join(cap for _slug, cap, _png in cards if cap)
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
