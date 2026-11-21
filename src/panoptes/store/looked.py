"""When the owner last looked at the Issues page, so that a return can say what changed."""

from sqlalchemy import case, update
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import account

# A look this long after the last one starts a new visit; a closer one is the same visit.
LOOK_GAP_MS = 1_800_000


async def record_look(conn: AsyncConnection, now_ms: int) -> int | None:
    """Note a look at `now_ms` and give the time the owner looked before this visit, or None when
    there was no earlier visit, never later than `now_ms`. One statement, so that two looks at once
    have one order; a clock set back moves nothing stored, and the answer is held to it."""
    looked = account.c.issues_looked_ms
    before = account.c.issues_looked_before_ms
    result = await conn.execute(
        update(account)
        .values(
            issues_looked_before_ms=case(
                (looked.is_not(None) & (now_ms - looked > LOOK_GAP_MS), looked), else_=before
            ),
            issues_looked_ms=case((looked.is_(None) | (now_ms >= looked), now_ms), else_=looked),
        )
        .returning(account.c.issues_looked_before_ms)
    )
    row = result.first()
    stored_before = None if row is None else row[0]
    return None if stored_before is None else min(stored_before, now_ms)
