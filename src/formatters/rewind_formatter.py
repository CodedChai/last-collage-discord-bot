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


def caption(slug: str, data: RewindData) -> str:
    names = [m.display_name for m in data.members]
    if slug == "mega_collage":
        return "**The mega collage.** Every album here was a big part of someone's year."
    if slug == "whos_in_sync":
        d = data.duo
        return f"**Who's in sync.** {names[d.a]} and {names[d.b]} were the closest match all year."
    if slug == "taste_web":
        return f"**The taste web.** {names[data.glue]} held us together. {names[data.wild_card]} kept things interesting."
    if slug == "group_favorites" and data.anthem:
        a = data.anthem
        return f"**Group favorites.** Our anthem: [{a.artist} - {a.track}](<{_youtube_url(f'{a.artist} {a.track}')}>)"
    if slug == "group_favorites":
        return "**Group favorites.**"
    if slug == "mainstream_meter":
        return "**Mainstream meter.** Who's on the charts and who's digging deep."
    if slug == "patient_zero":
        return "**Patient zero.** Some taste is contagious."
    if slug == "unlikely_overlap" and data.unlikely:
        u = data.unlikely
        if u.kind == "track":
            return f"**Unlikely overlap.** [{u.artist} - {u.title}](<{_youtube_url(f'{u.artist} {u.title}')}>)"
        return f"**Unlikely overlap.** {u.artist}"
    if slug == "deepest_cut" and data.deepest:
        d = data.deepest
        return (
            f"**Deepest cut.** {names[d.who]} played {d.artist} {d.plays:,} times. "
            f"Only {d.listeners:,} people on all of Last.fm listen to them."
        )
    if slug == "deepest_cut":
        return "**Deepest cut.**"
    if slug == "time_capsule":
        return "**Time capsule.** The year, one song at a time."
    if slug == "pass_it_on":
        lines = ["**Pass it on.** One song from each of us that nobody else played:"]
        for p in data.pass_it_on:
            url = _youtube_url(f"{p.artist} {p.track}")
            lines.append(f"• **{names[p.who]}**: [{p.artist} - {p.track}](<{url}>)")
        return "\n".join(lines)
    return ""
