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

    if summary.popular_artists:
        lines.append("\n🏆 **Group Favorite Artists:**")
        for name, user_list in summary.popular_artists[:5]:
            users_str = ", ".join(user_list)
            lines.append(f"• {name} ({users_str})")

    if summary.popular_albums:
        lines.append("\n💿 **Group Favorite Albums:**")
        for name, user_list in summary.popular_albums[:5]:
            users_str = ", ".join(user_list)
            lines.append(f"• {name} ({users_str})")

    if summary.popular_tracks:
        lines.append("\n🎶 **Group Favorite Tracks:**")
        for name, user_list in summary.popular_tracks[:5]:
            users_str = ", ".join(user_list)
            youtube_url = f"https://www.youtube.com/results?search_query={quote_plus(name.replace(' - ', ' '))}"
            lines.append(f"• [{name}](<{youtube_url}>) ({users_str})")

    if summary.hidden_gem:
        user, track_name, playcount = summary.hidden_gem
        youtube_url = f"https://www.youtube.com/results?search_query={quote_plus(track_name.replace(' - ', ' '))}"
        lines.append(
            f"\n💎 **Hidden Gem:**\n"
            f"**{user}** has [{track_name}](<{youtube_url}>) on repeat ({playcount} plays)!"
        )

    lines.append(f"\n---\n*{summary.user_count} participants this week*")

    return "\n".join(lines)
