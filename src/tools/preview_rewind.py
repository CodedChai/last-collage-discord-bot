"""Render Rewind cards locally for a list of Last.fm users.

    cd src && python -m tools.preview_rewind user1 user2 user3 --out /tmp/rewind

Needs LAST_FM_API_KEY. Uses Last.fm usernames as display names.
"""

import argparse
import asyncio
import datetime
import os
from pathlib import Path

import aiohttp

from services.rewind_service import Member, build_rewind
from utils.rewind_cards import download_images, image_urls, render_cards


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("users", nargs="+")
    parser.add_argument("--out", default="rewind_preview")
    parser.add_argument("--year", type=int, default=datetime.date.today().year)
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    async with aiohttp.ClientSession(headers={"User-Agent": "LastFmCollageDiscordBot/1.0"}) as session:
        data = await build_rewind(session, args.year, [Member(u, u) for u in args.users])
        if data is None:
            print("Not enough listening data.")
            return
        images = await download_images(session, image_urls(data))
    for k, card in enumerate(render_cards(data, images), start=1):
        path = out / f"{k:02d}_{card.slug}.png"
        path.write_bytes(card.png)
        print(path)


if __name__ == "__main__":
    os.environ.setdefault("OTEL_SDK_DISABLED", "true")
    asyncio.run(main())
