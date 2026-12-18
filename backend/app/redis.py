"""Shared Redis client, project event bus and rate limiting."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from redis.asyncio import Redis

from app.config import get_settings

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(get_settings().redis_url, decode_responses=False)
    return _redis


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
    _redis = None


def project_channel(project_id: uuid.UUID | str) -> str:
    return f"ctx:project:{project_id}"


def user_channel(user_id: uuid.UUID | str) -> str:
    return f"ctx:user:{user_id}"


def _default(o: Any):
    if isinstance(o, uuid.UUID):
        return str(o)
    if hasattr(o, "isoformat"):
        return o.isoformat()
    if hasattr(o, "value"):
        return o.value
    raise TypeError(type(o))


def dumps(o: Any) -> str:
    return json.dumps(o, default=_default)


async def publish_project_event(project_id: uuid.UUID | str, event: str, data: dict[str, Any]) -> None:
    await get_redis().publish(project_channel(project_id), dumps({"type": event, "data": data}))


async def publish_user_event(user_id: uuid.UUID | str, event: str, data: dict[str, Any]) -> None:
    await get_redis().publish(user_channel(user_id), dumps({"type": event, "data": data}))


async def rate_limit_hit(key: str, limit: int, window_seconds: int = 60) -> tuple[bool, int]:
    """Fixed-window counter. Returns (allowed, retry_after_seconds)."""
    if not get_settings().rate_limit_enabled:
        return True, 0
    window = int(time.time() // window_seconds)
    rkey = f"ctx:rl:{key}:{window}"
    r = get_redis()
    pipe = r.pipeline()
    pipe.incr(rkey)
    pipe.expire(rkey, window_seconds + 1)
    count, _ = await pipe.execute()
    if count > limit:
        return False, window_seconds - int(time.time() % window_seconds)
    return True, 0
