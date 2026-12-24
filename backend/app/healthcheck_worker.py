from __future__ import annotations

import asyncio
import shutil
import sys

from app.config import get_settings
from app.redis_client import WORKER_HEARTBEAT_KEY, create_redis_client


async def _check() -> int:
    if not shutil.which("ffmpeg"):
        print("ffmpeg binary not found in worker container", file=sys.stderr)
        return 1

    settings = get_settings()
    redis = create_redis_client(settings)
    try:
        pong = await redis.ping()
        if not pong:
            print("Redis ping failed", file=sys.stderr)
            return 1
        heartbeat = await redis.get(WORKER_HEARTBEAT_KEY)
        if not heartbeat:
            print("Worker heartbeat key missing", file=sys.stderr)
            return 1
        return 0
    finally:
        await redis.aclose()


def main() -> None:
    raise SystemExit(asyncio.run(_check()))


if __name__ == "__main__":
    main()
