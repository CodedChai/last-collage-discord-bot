import asyncio
import logging

import discord

from services.collage_service import generate_collage
from services.lastfm_service import fetch_top_tracks, fetch_top_albums, fetch_top_artists
from services.metrics_service import track_command
from utils.collage_utils import resolve_grid_size, build_artist_rank_map, sort_with_artist_tiebreak
from utils.embed_utils import build_collage_embed

logger = logging.getLogger("lastfm_collage_bot.messaging")


@track_command("collage")
async def fetch_and_send_collage(
    destination,
    session,
    username: str,
    period: str,
    title: str,
    grid_size_str: str = "dynamic",
) -> bool:
    """Fetch Last.fm data and send a collage. Returns True if data was found and sent."""
    top_tracks, top_albums, top_artists = await asyncio.gather(
        fetch_top_tracks(session, username, period),
        fetch_top_albums(session, username, period),
        fetch_top_artists(session, username, period),
    )

    has_albums = top_albums and top_albums.albums
    has_tracks = top_tracks and top_tracks.tracks

    if not has_albums and not has_tracks:
        return False

    artist_rank_map = build_artist_rank_map(top_artists)
    if has_tracks:
        top_tracks.tracks = sort_with_artist_tiebreak(top_tracks.tracks, artist_rank_map)
    if has_albums:
        top_albums.albums = sort_with_artist_tiebreak(top_albums.albums, artist_rank_map)

    grid_size = resolve_grid_size(
        grid_size_str, top_albums.albums if has_albums else None
    )

    embed = build_collage_embed(title, top_tracks, period)
    await send_collage(destination, session, embed, top_albums, grid_size)
    return True


async def send_collage(destination, session, embed, top_albums, grid_size):
    has_albums = top_albums and top_albums.albums
    if has_albums:
        buffer = await generate_collage(session, top_albums.albums, grid_size)
        embed.set_image(url="attachment://collage.webp")
        await destination.send(
            embed=embed,
            file=discord.File(buffer, filename="collage.webp"),
        )
    else:
        await destination.send(embed=embed)


def build_collage_parts(title: str, top_tracks, top_albums, top_artists=None, grid_size_str: str = "dynamic"):
    """Sort the week's data and return (embed, album list for the image, grid size)."""
    has_albums = top_albums and top_albums.albums
    has_tracks = top_tracks and top_tracks.tracks

    artist_rank_map = build_artist_rank_map(top_artists)
    if has_tracks:
        top_tracks.tracks = sort_with_artist_tiebreak(top_tracks.tracks, artist_rank_map)
    if has_albums:
        top_albums.albums = sort_with_artist_tiebreak(top_albums.albums, artist_rank_map)

    grid_size = resolve_grid_size(
        grid_size_str, top_albums.albums if has_albums else None
    )
    embed = build_collage_embed(title, top_tracks, "7day")
    return embed, (top_albums.albums if has_albums else None), grid_size


@track_command("weekly_collage")
async def render_collage_message(session, title: str, top_tracks, top_albums, top_artists=None):
    """Render a weekly collage ahead of time: (embed as a dict, webp bytes or None)."""
    embed, albums, grid_size = build_collage_parts(title, top_tracks, top_albums, top_artists)
    if not albums:
        return embed.to_dict(), None
    buffer = await generate_collage(session, albums, grid_size)
    embed.set_image(url="attachment://collage.webp")
    return embed.to_dict(), buffer.getvalue()


async def dm_owner(bot, text: str) -> None:
    """DM the bot's owner (the team owner if the app belongs to a team)."""
    app = await bot.application_info()
    owner = app.team.owner if app.team and app.team.owner else app.owner
    # A team owner is a TeamMember, which can't be messaged; fetch the real user.
    user = bot.get_user(owner.id) or await bot.fetch_user(owner.id)
    await user.send(text)
