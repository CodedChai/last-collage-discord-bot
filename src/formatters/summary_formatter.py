from typing import Optional
from urllib.parse import quote_plus

from services.summary_service import GroupAnthem, GroupSummary, MatchHighlight


def _youtube_url(query: str) -> str:
    return f"https://www.youtube.com/results?search_query={quote_plus(query)}"


def _highlight_label(h: MatchHighlight) -> str:
    if h.kind == "album":
        return f"*{h.name}* by {h.artist}"
    if h.kind == "track":
        return f"\"{h.name}\" by {h.artist}"
    return h.artist


def _format_highlights(highlights: list[MatchHighlight]) -> str:
    parts = []
    for i, h in enumerate(highlights):
        suffix = " plays" if i == 0 else ""
        parts.append(f"{_highlight_label(h)} ({h.plays_a} & {h.plays_b}{suffix})")
    if len(parts) == 1:
        return parts[0]
    return ", ".join(parts[:-1]) + f" and {parts[-1]}"


def _format_anthem(anthem: GroupAnthem) -> str:
    if anthem.kind == "track":
        url = _youtube_url(f"{anthem.artist} {anthem.name}")
        subject = f"**[{anthem.name}](<{url}>)** by {anthem.artist}"
    elif anthem.kind == "album":
        subject = f"**{anthem.name}** by {anthem.artist}"
    else:
        subject = f"**{anthem.artist}**"
    return (
        f"🔥 {len(anthem.listeners)} people had {subject} on rotation this week "
        f"({anthem.total_plays} plays combined)!"
    )


# Discord rejects messages longer than this.
DISCORD_MESSAGE_LIMIT = 2000
MAX_FAVORITES = 3


def _anthem_entry(anthem: Optional[GroupAnthem]) -> Optional[tuple[str, str]]:
    """The favorites entry the anthem line already covers, as (kind, name)."""
    if anthem is None:
        return None
    if anthem.kind == "artist":
        return ("artist", anthem.artist)
    return (anthem.kind, f"{anthem.artist} - {anthem.name}")


def _format_favorites(
    heading: str,
    items: list[tuple[str, list[str]]],
    skip: Optional[tuple[str, str]],
    kind: str,
    link: bool = False,
) -> list[str]:
    shown = [(name, users) for name, users in items if (kind, name) != skip]
    shown = shown[:MAX_FAVORITES]
    if not shown:
        return []
    lines = [f"\n{heading}"]
    for name, user_list in shown:
        users_str = ", ".join(user_list)
        if link:
            lines.append(f"• [{name}](<{_youtube_url(name.replace(' - ', ' '))}>) ({users_str})")
        else:
            lines.append(f"• {name} ({users_str})")
    return lines


def split_message(text: str, limit: int = DISCORD_MESSAGE_LIMIT) -> list[str]:
    """Split text into chunks Discord will accept, breaking between lines."""
    chunks: list[str] = []
    current = ""
    for line in text.split("\n"):
        while len(line) > limit:
            if current:
                chunks.append(current)
                current = ""
            chunks.append(line[:limit])
            line = line[limit:]
        candidate = f"{current}\n{line}" if current else line
        if len(candidate) > limit:
            chunks.append(current)
            current = line
        else:
            current = candidate
    if current.strip():
        chunks.append(current)
    return chunks


def format_summary_text(summary: GroupSummary) -> str:
    lines: list[str] = []

    lines.append("**Weekly Group Summary**\n")

    if summary.group_anthem:
        lines.append(_format_anthem(summary.group_anthem))

    if summary.most_overlapping:
        o = summary.most_overlapping
        line = f"🎵 **{o.user_a}** and **{o.user_b}** are {o.percent}% in sync!"
        if o.highlights:
            line += f" Mostly {_format_highlights(o.highlights)}."
        lines.append(line)
    else:
        lines.append("🎵 Everyone has pretty unique taste — no overlap found!")

    if summary.biggest_outlier:
        outlier = summary.biggest_outlier
        percent = outlier.average_overlap * 100
        if outlier.average_overlap <= 0:
            detail = "Zero overlap with anyone. True musical rebel!"
        elif percent < 1:
            detail = "Less than 1% in sync with the crew on average!"
        else:
            detail = f"Only {round(percent)}% in sync with the crew on average!"
        lines.append(f"🦄 **{outlier.name}** marches to their own beat! {detail}")

    skip = _anthem_entry(summary.group_anthem)
    lines.extend(
        _format_favorites(
            "🏆 **Group Favorite Artists:**", summary.popular_artists, skip, "artist"
        )
    )
    lines.extend(
        _format_favorites(
            "💿 **Group Favorite Albums:**", summary.popular_albums, skip, "album"
        )
    )
    lines.extend(
        _format_favorites(
            "🎶 **Group Favorite Tracks:**", summary.popular_tracks, skip, "track",
            link=True,
        )
    )

    if summary.hidden_gem:
        user, track_name, playcount = summary.hidden_gem
        youtube_url = f"https://www.youtube.com/results?search_query={quote_plus(track_name.replace(' - ', ' '))}"
        lines.append(
            f"\n💎 **Hidden Gem:**\n"
            f"**{user}** has [{track_name}](<{youtube_url}>) on repeat ({playcount} plays)!"
        )

    lines.append(f"\n---\n*{summary.user_count} participants this week*")

    return "\n".join(lines)
