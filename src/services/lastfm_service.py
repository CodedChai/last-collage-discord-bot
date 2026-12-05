import json
import logging
import os
import time

import asyncio

import aiohttp
from dotenv import load_dotenv
from pydantic import BaseModel
from tenacity import (
    retry,
    stop_after_attempt,
    wait_exponential,
    retry_if_exception_type,
    before_sleep_log,
)

from models import TopTracksModel, TopAlbumsModel, TopArtistsModel
from services.metrics_service import LASTFM_REQUEST_LATENCY, LASTFM_REQUEST_COUNT

_testing = os.getenv("TESTING", "").lower() in ("1", "true")
_RETRY_ATTEMPTS = 2 if _testing else 5
_RETRY_WAIT_MIN = 0 if _testing else 1
_RETRY_WAIT_MAX = 0 if _testing else 10

load_dotenv()

logger = logging.getLogger("lastfm_collage_bot.lastfm_service")

# Overridable so acceptance tests can point the bot at a mock Last.fm.
BASE_URL = os.getenv("LAST_FM_API_URL", "http://ws.audioscrobbler.com/2.0/")

# Artists and tracks feed overlap scoring, so fetch deeper than Last.fm's default of 50.
OVERLAP_FETCH_LIMIT = 200

DEFAULT_PARAMS = {
    "api_key": os.getenv("LAST_FM_API_KEY"),
    "format": "json",
}

LASTFM_ERROR_MESSAGES = {
    6: "User not found. Please check the username and try again.",
    8: "Last.fm is experiencing issues. Please try again later.",
    10: "Invalid API key. Please contact the bot administrator.",
    11: "Last.fm is temporarily offline. Please try again later.",
    16: "A temporary error occurred on Last.fm. Please try again.",
    26: "The API key has been suspended. Please contact the bot administrator.",
    29: "Too many requests. Please wait a moment and try again.",
    33: "Last.fm now requires a Pro subscription for this bot's API key. Please contact the bot administrator.",
}


class LastFmError(Exception):
    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message
        super().__init__(self.message)


def _check_for_errors(data: dict):
    if "error" in data:
        code = data["error"]
        message = LASTFM_ERROR_MESSAGES.get(
            code, data.get("message", "An unknown Last.fm error occurred.")
        )
        raise LastFmError(code, message)


# Last.fm error codes that are temporary and worth retrying.
RETRYABLE_LASTFM_ERRORS = {8, 11, 16, 29}
# HTTP statuses that won't succeed on retry when Last.fm gives no error code.
NON_RETRYABLE_STATUSES = {400, 401, 403, 404}


def _parse_error_body(body: str) -> dict | None:
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if isinstance(data, dict) and "error" in data:
        return data
    return None


class RetryableLastFmError(Exception):
    """Raised for non-200 responses that should be retried."""

    def __init__(self, status: int, method: str, username: str):
        self.status = status
        super().__init__(f"HTTP {status} fetching {method} for {username}")


@retry(
    stop=stop_after_attempt(_RETRY_ATTEMPTS),
    wait=wait_exponential(multiplier=1, min=_RETRY_WAIT_MIN, max=_RETRY_WAIT_MAX),
    retry=retry_if_exception_type((aiohttp.ClientError, RetryableLastFmError, asyncio.TimeoutError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
async def _fetch_lastfm(
    session: aiohttp.ClientSession,
    method: str,
    username: str,
    period: str,
    model_cls: type[BaseModel],
    limit: int | None = None,
) -> BaseModel | None:
    params = {
        **DEFAULT_PARAMS,
        "method": method,
        "user": username,
        "period": period,
    }
    if limit is not None:
        params["limit"] = limit
    start = time.perf_counter()
    status = "error"
    try:
        async with session.get(BASE_URL, params=params) as response:
            if response.status == 200:
                data = await response.json()
                _check_for_errors(data)
                result = model_cls.model_validate(data)
                logger.info(f"Successfully fetched {method} for {username}")
                status = "success"
                return result
            body = await response.text(errors="replace")
            error_data = _parse_error_body(body)
            logger.warning(
                f"Failed to fetch {method} for {username}: HTTP {response.status} "
                f"body={body[:300]!r}"
            )
            if error_data is not None and error_data["error"] not in RETRYABLE_LASTFM_ERRORS:
                _check_for_errors(error_data)
            if response.status in NON_RETRYABLE_STATUSES and error_data is None:
                raise LastFmError(
                    response.status,
                    f"Last.fm rejected the request (HTTP {response.status}).",
                )
            raise RetryableLastFmError(response.status, method, username)
    except LastFmError:
        raise
    except (aiohttp.ClientError, RetryableLastFmError, asyncio.TimeoutError):
        raise
    except Exception as e:
        logger.error(
            f"Unexpected error fetching {method} for {username}: {e}", exc_info=True
        )
        return None
    finally:
        duration = time.perf_counter() - start
        LASTFM_REQUEST_LATENCY.record(duration, {"method": method})
        LASTFM_REQUEST_COUNT.add(1, {"method": method, "status": status})


async def fetch_top_tracks(
    session: aiohttp.ClientSession,
    username: str,
    period: str = "7day",
    limit: int = OVERLAP_FETCH_LIMIT,
) -> TopTracksModel | None:
    return await _fetch_lastfm(
        session, "user.getTopTracks", username, period, TopTracksModel, limit
    )


async def fetch_top_albums(
    session: aiohttp.ClientSession, username: str, period: str = "7day"
) -> TopAlbumsModel | None:
    return await _fetch_lastfm(
        session, "user.getTopAlbums", username, period, TopAlbumsModel
    )


async def fetch_top_artists(
    session: aiohttp.ClientSession,
    username: str,
    period: str = "7day",
    limit: int = OVERLAP_FETCH_LIMIT,
) -> TopArtistsModel | None:
    return await _fetch_lastfm(
        session, "user.getTopArtists", username, period, TopArtistsModel, limit
    )


@retry(
    stop=stop_after_attempt(_RETRY_ATTEMPTS),
    wait=wait_exponential(multiplier=1, min=_RETRY_WAIT_MIN, max=_RETRY_WAIT_MAX),
    retry=retry_if_exception_type((aiohttp.ClientError, RetryableLastFmError, asyncio.TimeoutError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
async def fetch_user_track_playcount(
    session: aiohttp.ClientSession, username: str, artist: str, track: str
) -> int | None:
    """How many times a user has ever played a track, or None if Last.fm didn't say."""
    params = {
        **DEFAULT_PARAMS,
        "method": "track.getInfo",
        "username": username,
        "artist": artist,
        "track": track,
        "autocorrect": 0,
    }
    start = time.perf_counter()
    status = "error"
    try:
        async with session.get(BASE_URL, params=params) as response:
            if response.status == 200:
                data = await response.json()
                _check_for_errors(data)
                count = data.get("track", {}).get("userplaycount")
                status = "success"
                return int(count) if count is not None else None
            body = await response.text(errors="replace")
            error_data = _parse_error_body(body)
            logger.warning(
                f"Failed to fetch track.getInfo for {username}: HTTP {response.status} "
                f"body={body[:300]!r}"
            )
            if error_data is not None and error_data["error"] not in RETRYABLE_LASTFM_ERRORS:
                _check_for_errors(error_data)
            if response.status in NON_RETRYABLE_STATUSES and error_data is None:
                raise LastFmError(
                    response.status,
                    f"Last.fm rejected the request (HTTP {response.status}).",
                )
            raise RetryableLastFmError(response.status, "track.getInfo", username)
    except (LastFmError, aiohttp.ClientError, RetryableLastFmError, asyncio.TimeoutError):
        raise
    except Exception as e:
        logger.error(
            f"Unexpected error fetching track.getInfo for {username}: {e}", exc_info=True
        )
        return None
    finally:
        duration = time.perf_counter() - start
        LASTFM_REQUEST_LATENCY.record(duration, {"method": "track.getInfo"})
        LASTFM_REQUEST_COUNT.add(1, {"method": "track.getInfo", "status": status})


@retry(
    stop=stop_after_attempt(_RETRY_ATTEMPTS),
    wait=wait_exponential(multiplier=1, min=_RETRY_WAIT_MIN, max=_RETRY_WAIT_MAX),
    retry=retry_if_exception_type((aiohttp.ClientError, RetryableLastFmError, asyncio.TimeoutError)),
    before_sleep=before_sleep_log(logger, logging.WARNING),
    reraise=True,
)
async def fetch_lastfm_json(session: aiohttp.ClientSession, params: dict) -> dict:
    """Call any Last.fm method and return the raw JSON, with the usual retries and errors."""
    method = params.get("method", "?")
    label = params.get("user") or params.get("artist") or ""
    start = time.perf_counter()
    status = "error"
    try:
        async with session.get(BASE_URL, params={**DEFAULT_PARAMS, **params}) as response:
            if response.status == 200:
                data = await response.json()
                _check_for_errors(data)
                status = "success"
                return data
            body = await response.text(errors="replace")
            error_data = _parse_error_body(body)
            logger.warning(
                f"Failed to fetch {method} for {label}: HTTP {response.status} body={body[:300]!r}"
            )
            if error_data is not None and error_data["error"] not in RETRYABLE_LASTFM_ERRORS:
                _check_for_errors(error_data)
            if response.status in NON_RETRYABLE_STATUSES and error_data is None:
                raise LastFmError(
                    response.status, f"Last.fm rejected the request (HTTP {response.status})."
                )
            raise RetryableLastFmError(response.status, method, label)
    finally:
        duration = time.perf_counter() - start
        LASTFM_REQUEST_LATENCY.record(duration, {"method": method})
        LASTFM_REQUEST_COUNT.add(1, {"method": method, "status": status})
