from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

SUCCESS_FACE_DISTANCE_MAX = 0.45
SUCCESS_RATE_WINDOW = 50


async def update_template_success_metrics(
    db: AsyncSession,
    *,
    template_id: int,
) -> None:
    """Increment `generation_count` and recompute `success_rate` in SQL over the
    last 50 closed jobs for `template_id` (success = status='ready' AND face_distance <= 0.45).
    """
    sql = text(
        """
        UPDATE templates
        SET
            generation_count = generation_count + 1,
            success_rate = (
                SELECT AVG(
                    CASE
                        WHEN sub.status = 'ready'
                             AND sub.face_distance IS NOT NULL
                             AND sub.face_distance <= :max_dist
                        THEN 1.0
                        ELSE 0.0
                    END
                )
                FROM (
                    SELECT status, face_distance
                    FROM jobs
                    WHERE template_id = :tid
                      AND status IN ('ready', 'failed', 'needs_review')
                    ORDER BY created_at DESC, id DESC
                    LIMIT :win
                ) AS sub
            )
        WHERE id = :tid
        """
    )
    await db.execute(
        sql,
        {
            "tid": int(template_id),
            "max_dist": SUCCESS_FACE_DISTANCE_MAX,
            "win": SUCCESS_RATE_WINDOW,
        },
    )
    await db.commit()
    db.expire_all()
