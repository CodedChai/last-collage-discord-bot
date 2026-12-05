"""Test-only HTTP front door for the axx acceptance suite (see acceptance/).

Discord delivers slash commands over its gateway, which axx can't stand in for,
so this harness takes their place: each endpoint builds a stand-in interaction
and hands it to the same handler the Discord cog calls. Everything behind the
handler (Last.fm, image downloads, Redis, Postgres) is the real code.

It is never deployed: Railway starts bot.py, and this refuses to run unless
TESTING=1.
"""

import logging
import os
import sys
from io import BytesIO

if os.getenv("TESTING", "").lower() not in ("1", "true"):
    sys.exit("acceptance_harness.py only runs with TESTING=1")

import aiohttp
from aiohttp import web
from PIL import Image

from cogs.collage_cog import handle_collage_submission
from services.collage_service import close_cache, init_cache
from services.db_service import close_db, init_db

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("lastfm_collage_bot.acceptance_harness")


class _User:
    def __init__(self, user_id: int, display_name: str):
        self.id = user_id
        self.display_name = display_name

    def __str__(self) -> str:
        return self.display_name


class _Replies:
    """Collects what the bot says back to the user, in order."""

    def __init__(self):
        self.messages: list[dict] = []

    async def send_message(self, content=None, *, ephemeral=False, **_):
        self.messages.append({"content": content, "ephemeral": ephemeral})

    # interaction.followup.send records into the same list.
    send = send_message


class _Channel:
    """Collects what the bot posts to the channel."""

    def __init__(self):
        self.posts: list[dict] = []

    async def send(self, content=None, *, embed=None, file=None, **_):
        post: dict = {"content": content}
        if embed is not None:
            post["embed"] = {
                "title": embed.title,
                "description": embed.description,
                "footer": embed.footer.text,
                "image": embed.image.url,
            }
        if file is not None:
            data = file.fp.read()
            image = Image.open(BytesIO(data))
            post["attachment"] = {
                "filename": file.filename,
                "format": image.format,
                "width": image.width,
                "height": image.height,
            }
        self.posts.append(post)


class _Interaction:
    def __init__(self, user: _User):
        self.user = user
        self.channel = _Channel()
        replies = _Replies()
        self.response = replies
        self.followup = replies


async def health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok"})


async def create_collage(request: web.Request) -> web.Response:
    """Stands in for submitting the /collage form."""
    body = await request.json()
    interaction = _Interaction(
        _User(int(body["discordUserId"]), body.get("displayName", "Tester"))
    )
    await handle_collage_submission(
        interaction,
        request.app["session"],
        username=body["lastfmUsername"],
        period=body.get("period", "7day"),
        grid_size=body.get("gridSize", "dynamic"),
    )
    return web.json_response(
        {
            "replies": interaction.response.messages,
            "posts": interaction.channel.posts,
        }
    )


async def _lifecycle(app: web.Application):
    await init_db()
    await init_cache()
    # Same settings as Bot.setup_hook in bot.py.
    app["session"] = aiohttp.ClientSession(
        headers={"User-Agent": "LastFmCollageDiscordBot/1.0"},
        timeout=aiohttp.ClientTimeout(total=30, connect=10),
    )
    yield
    await app["session"].close()
    await close_cache()
    await close_db()


def make_app() -> web.Application:
    app = web.Application()
    app.cleanup_ctx.append(_lifecycle)
    app.router.add_get("/health", health)
    app.router.add_post("/collage", create_collage)
    return app


if __name__ == "__main__":
    port = int(os.getenv("HARNESS_PORT", "8080"))
    logger.info(f"Acceptance harness listening on {port}")
    web.run_app(make_app(), host="127.0.0.1", port=port, print=None)
