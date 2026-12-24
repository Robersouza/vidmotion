from __future__ import annotations

import asyncio
import logging
import subprocess
import sys

from sqlalchemy import text

from app.config import get_settings
from app.db import create_engine_and_sessionmaker
from app.logging_config import configure_logging

logger = logging.getLogger(__name__)
MIGRATION_LOCK_KEY = 4287410091


async def wait_for_db_and_migrate() -> None:
    settings = get_settings()
    configure_logging(level=settings.log_level, service_name="migrate")
    engine, _ = create_engine_and_sessionmaker(settings)

    try:
        for attempt in range(1, 31):
            try:
                async with engine.begin() as conn:
                    await conn.execute(text("SELECT 1"))
                break
            except Exception as exc:
                logger.warning(
                    "Waiting for PostgreSQL before migrations",
                    extra={"attempt": attempt, "error": str(exc)},
                )
                if attempt == 30:
                    raise
                await asyncio.sleep(1)

        if settings.database_url.startswith("postgresql"):
            async with engine.connect() as raw_conn:
                conn = await raw_conn.execution_options(isolation_level="AUTOCOMMIT")
                await conn.execute(
                    text("SELECT pg_advisory_lock(:key)"),
                    {"key": MIGRATION_LOCK_KEY},
                )
                try:
                    proc = subprocess.run(
                        [sys.executable, "-m", "alembic", "upgrade", "head"],
                        check=False,
                    )
                    if proc.returncode != 0:
                        raise RuntimeError(
                            f"alembic upgrade head failed with code {proc.returncode}"
                        )
                finally:
                    await conn.execute(
                        text("SELECT pg_advisory_unlock(:key)"),
                        {"key": MIGRATION_LOCK_KEY},
                    )
        else:
            proc = subprocess.run(
                [sys.executable, "-m", "alembic", "upgrade", "head"],
                check=False,
            )
            if proc.returncode != 0:
                raise RuntimeError(
                    f"alembic upgrade head failed with code {proc.returncode}"
                )

        logger.info("Database migrations up to date")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    asyncio.run(wait_for_db_and_migrate())
