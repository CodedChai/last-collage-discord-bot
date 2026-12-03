import asyncio
import logging
from typing import Optional

from services.lastfm_service import fetch_user_track_playcount
from services.summary_service import (
    GroupSummary,
    Suggestion,
    UserListeningData,
    suggestion_candidates,
)

logger = logging.getLogger("lastfm_collage_bot.suggestion_service")

# Last.fm lookups allowed per suggestion before giving up on that direction.
MAX_LOOKUPS_PER_SUGGESTION = 5


async def _pick_suggestion(
    session, giver: UserListeningData, receiver: UserListeningData
) -> Optional[Suggestion]:
    if not receiver.lastfm_username:
        return None
    for candidate in suggestion_candidates(giver, receiver)[:MAX_LOOKUPS_PER_SUGGESTION]:
        try:
            count = await fetch_user_track_playcount(
                session, receiver.lastfm_username, candidate.artist, candidate.track
            )
        except Exception:
            logger.warning(
                f"Could not check {receiver.lastfm_username}'s plays of "
                f"{candidate.artist} - {candidate.track}",
                exc_info=True,
            )
            continue
        if count == 0:
            return candidate
    return None


async def add_suggestions(
    session, summary: GroupSummary, users: list[UserListeningData]
) -> None:
    """Give the most in-sync pair one track each that the other has never played."""
    pair = summary.most_overlapping
    if pair is None:
        return
    by_name = {u.display_name: u for u in users}
    a, b = by_name.get(pair.user_a), by_name.get(pair.user_b)
    if a is None or b is None:
        return
    picks = await asyncio.gather(
        _pick_suggestion(session, a, b),
        _pick_suggestion(session, b, a),
    )
    summary.suggestions = [p for p in picks if p is not None]
