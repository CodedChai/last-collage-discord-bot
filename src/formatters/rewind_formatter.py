"""Text that goes with each Rewind card."""

from urllib.parse import quote_plus

from services.rewind_service import RewindData


def _youtube_url(query: str) -> str:
    return f"https://www.youtube.com/results?search_query={quote_plus(query)}"


def intro_text(data: RewindData) -> str:
    total = sum(data.scrobbles)
    return (
        f"🎁 **Rewind {data.year}** is here! {len(data.members)} of us, "
        f"{total:,} scrobbles. Here's our year in music."
    )


def _song(artist: str, track: str) -> str:
    return f"[{artist} - {track}](<{_youtube_url(f'{artist} {track}')}>)"


def caption(slug: str, data: RewindData) -> str:
    """Only what the card can't do: clickable song links. Everything else is on the image."""
    if slug == "group_favorites" and data.anthem:
        return _song(data.anthem.artist, data.anthem.track)
    if slug == "unlikely_overlap" and data.unlikely and data.unlikely.kind == "track":
        return _song(data.unlikely.artist, data.unlikely.title)
    if slug == "pass_it_on":
        names = [m.display_name for m in data.members]
        return "\n".join(f"**{names[p.who]}**: {_song(p.artist, p.track)}" for p in data.pass_it_on)
    return ""
