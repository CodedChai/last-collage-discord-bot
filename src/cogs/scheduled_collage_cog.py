import datetime
import io
import logging
import traceback

import discord
from discord import app_commands, ui
from discord.ext import commands, tasks
from pydantic import ValidationError

from models import (
    DAY_NAMES,
    DEFAULT_SUMMARY_DAY,
    WeeklyJoinRequest,
    WeeklySchedule,
    UserPreference,
    channels_to_post_today,
    validation_message,
)
from services.db_service import (
    save_weekly_schedule,
    get_all_weekly_schedules,
    get_all_channel_schedule_settings,
    get_channel_schedule_day,
    get_lastfm_username,
    save_channel_schedule_day,
    save_user_preference,
    get_weekly_subscriber_count,
    get_weekly_schedules_for_channel,
    get_weekly_posts,
    mark_weekly_post_posted,
    save_weekly_posts,
)
from services.durable_drop import Group
from services.weekly_job import SCHEDULE_TIMES, Listener, WeeklyJob, render_channel
from services.weekly_collage_service import fetch_member_safe, get_display_name
from cogs.messaging import dm_owner, render_collage_message
from services.metrics_service import track_command

logger = logging.getLogger("lastfm_collage_bot.scheduled_collage_cog")

DAY_OF_WEEK_OPTIONS = [
    discord.SelectOption(label=name, value=str(i), default=(i == DEFAULT_SUMMARY_DAY))
    for i, name in enumerate(DAY_NAMES)
]


class WeeklyDbStore:
    async def get(self, group: Group, day: datetime.date) -> list[dict]:
        return await get_weekly_posts(group.guild_id, group.channel_id, day)

    async def save(self, group: Group, day: datetime.date, items: list[dict]) -> None:
        await save_weekly_posts(group.guild_id, group.channel_id, day, items)

    async def mark_posted(self, group: Group, day: datetime.date, position: int) -> None:
        await mark_weekly_post_posted(group.guild_id, group.channel_id, day, position)


class SetWeeklyDayModal(discord.ui.Modal, title="Set Weekly Collage Day"):
    day = ui.Label(
        text="Day of Week",
        component=ui.Select(options=DAY_OF_WEEK_OPTIONS),
    )

    def __init__(self, guild_id: int, channel_id: int):
        super().__init__()
        self.guild_id = guild_id
        self.channel_id = channel_id

    async def on_submit(self, interaction: discord.Interaction):
        day_of_week = int(self.day.component.values[0])
        await save_channel_schedule_day(self.guild_id, self.channel_id, day_of_week)
        day_name = DAY_NAMES[day_of_week]
        await interaction.response.send_message(
            f"✅ Weekly collages in this channel will now be posted every **{day_name}** at 9 AM CT."
        )

    async def on_error(
        self, interaction: discord.Interaction, error: Exception
    ) -> None:
        await interaction.response.send_message(
            "Oops! Something went wrong.", ephemeral=True
        )
        traceback.print_exception(type(error), error, error.__traceback__)


class ScheduleWeeklyModal(discord.ui.Modal, title="Join Weekly Collage"):
    username = ui.TextInput(
        label="Last.fm Username",
        placeholder="Enter your Last.fm username...",
    )

    def __init__(
        self, interaction: discord.Interaction, default_username: str | None = None
    ):
        super().__init__()
        self.guild_id = interaction.guild_id
        self.channel_id = interaction.channel_id
        if default_username:
            self.username.default = default_username

    async def on_submit(self, interaction: discord.Interaction):
        try:
            request = WeeklyJoinRequest(
                username=self.username.value,
                guild_id=self.guild_id,
                channel_id=self.channel_id,
                discord_user_id=interaction.user.id,
            )
        except ValidationError as e:
            error_msg = validation_message(e)
            await interaction.response.send_message(error_msg, ephemeral=True)
            return

        await save_weekly_schedule(
            WeeklySchedule(
                lastfm_username=request.username,
                guild_id=request.guild_id,
                channel_id=request.channel_id,
                discord_user_id=request.discord_user_id,
            )
        )
        await save_user_preference(
            UserPreference(
                discord_user_id=interaction.user.id, lastfm_username=request.username
            )
        )
        count = await get_weekly_subscriber_count(self.guild_id, self.channel_id)
        day_value = await get_channel_schedule_day(self.guild_id, self.channel_id)
        day_name = DAY_NAMES[day_value if day_value is not None else DEFAULT_SUMMARY_DAY]
        await interaction.response.send_message(
            f"✅ Welcome! Every {day_name} at 9 AM CT, a 7-day collage for **{request.username}** will be posted in this channel.",
            ephemeral=True,
        )
        await interaction.channel.send(
            f"🎶 **{interaction.user.display_name}** has joined the weekly jam! Now there are **{count}** participants. Want to join the fun? Use `/join-weekly-collage` to get your own weekly collage!"
        )

    async def on_error(
        self, interaction: discord.Interaction, error: Exception
    ) -> None:
        await interaction.response.send_message(
            "Oops! Something went wrong.", ephemeral=True
        )
        traceback.print_exception(type(error), error, error.__traceback__)


class ScheduledCollageCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.job = WeeklyJob(
            list_groups=self.list_groups,
            render=self.render_group,
            store=WeeklyDbStore(),
            post=self.post_message,
            notify=lambda text: dm_owner(self.bot, text),
        )

    async def cog_load(self):
        self.post_weekly_collages.start()

    async def cog_unload(self):
        self.post_weekly_collages.cancel()

    @app_commands.command(
        name="join-weekly-collage",
        description="Join the weekly collage schedule for this channel",
    )
    @app_commands.guild_only()
    @track_command("join_weekly_collage")
    async def schedule_weekly_collage(self, interaction: discord.Interaction):
        cached_username = await get_lastfm_username(interaction.user.id)
        await interaction.response.send_modal(
            ScheduleWeeklyModal(interaction, default_username=cached_username)
        )

    @app_commands.command(
        name="set-weekly-collage-day",
        description="Set which day of the week the weekly collage posts in this channel",
    )
    @app_commands.guild_only()
    @track_command("set_weekly_collage_day")
    async def set_weekly_collage_day(self, interaction: discord.Interaction):
        await interaction.response.send_modal(
            SetWeeklyDayModal(interaction.guild_id, interaction.channel_id)
        )

    @tasks.loop(time=SCHEDULE_TIMES)
    async def post_weekly_collages(self):
        await self.job.tick(datetime.datetime.now(datetime.timezone.utc))

    # --- pieces the weekly job needs ---

    async def list_groups(self, weekday: int) -> list[Group]:
        """Channels the bot can see whose collage day is this weekday."""
        schedules = await get_all_weekly_schedules()
        settings = await get_all_channel_schedule_settings()
        groups = []
        for guild_id, channel_id in channels_to_post_today(schedules, settings, weekday):
            guild = self.bot.get_guild(guild_id)
            channel = guild.get_channel(channel_id) if guild else None
            if channel is None:
                continue
            groups.append(Group(guild_id, channel_id, f"{guild.name} #{channel.name}"))
        return groups

    async def render_group(self, group: Group, strict: bool) -> list[dict]:
        schedules = await get_weekly_schedules_for_channel(group.guild_id, group.channel_id)
        guild = self.bot.get_guild(group.guild_id)
        listeners = []
        for schedule in schedules:
            member = await fetch_member_safe(guild, schedule.discord_user_id) if guild else None
            listeners.append(Listener(schedule.lastfm_username, get_display_name(member, schedule.lastfm_username)))
        items = await render_channel(self.bot.session, listeners, strict, render_collage_message)
        logger.info(f"Rendered {len(items)} weekly messages for {group.label}")
        return items

    async def post_message(self, group: Group, row: dict) -> None:
        channel = self.bot.get_channel(group.channel_id) or await self.bot.fetch_channel(group.channel_id)
        kwargs = {}
        if row["content"]:
            kwargs["content"] = row["content"]
        if row["embed"] is not None:
            embed = discord.Embed.from_dict(row["embed"])
            # Stamp it with when it's posted, not when it was rendered.
            embed.timestamp = datetime.datetime.now(datetime.timezone.utc)
            kwargs["embed"] = embed
        if row["file"] is not None:
            kwargs["file"] = discord.File(io.BytesIO(row["file"]), filename=row["filename"] or "collage.webp")
        await channel.send(**kwargs)

    @post_weekly_collages.before_loop
    async def before_post_weekly_collages(self):
        await self.bot.wait_until_ready()
