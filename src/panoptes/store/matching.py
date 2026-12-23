"""Which issues a pattern the owner wrote would take, read from what is kept of them: their titles
and samples. A rule being saved resolves by it and the preview before it counts by it, so that the
two agree."""

from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass
from typing import Any

import regex
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.db.schema import issue_samples, issues
from panoptes.pipeline import patterns

# A stream holds up to `max_patterns_per_stream` issues (5 000 by default) and each keeps up to
# 200 samples, so a rule that read them all could read a million rows in one request. A pass looks
# at this many issues, oldest first, in chunks that hold at most RULE_CHUNK * 200 samples.
MAX_RULE_ISSUES = 2_000
RULE_CHUNK = 25
# What the runner reads of a line when it applies a rule, so that the two agree on a match.
_SAMPLE_CHARS = 4_096


@dataclass
class Look:
    """One pass over the issues, ended at its deadline by the caller's clock."""

    clock: Any
    deadline: float
    # Whether an issue or a line was left unread, so that there may be more.
    cut_short: bool = False

    def over(self) -> bool:
        return bool(self.clock() > self.deadline)


async def matching(
    conn: AsyncConnection, compiled: regex.Pattern[str], where: Sequence[Any], look: Look
) -> AsyncIterator[int]:
    """The issues of `where` whose title or a kept sample holds the pattern, oldest first."""
    c, s = issues.c, issue_samples.c
    last_id, looked_at = 0, 0
    while True:
        # One past the most is asked for only to tell whether anything is left unread.
        size = min(RULE_CHUNK, MAX_RULE_ISSUES - looked_at) or 1
        chunk = list(
            await conn.execute(
                select(c.id, c.title).where(*where, c.id > last_id).order_by(c.id).limit(size)
            )
        )
        if not chunk:
            return
        if looked_at >= MAX_RULE_ISSUES or look.over():
            look.cut_short = True
            return
        last_id, looked_at = chunk[-1].id, looked_at + len(chunk)
        texts: dict[int, list[str]] = {row.id: [row.title] for row in chunk}
        for issue_id, text in await conn.execute(
            select(s.issue_id, func.substr(s.text, 1, _SAMPLE_CHARS))
            .where(s.issue_id.in_(texts))
            .order_by(s.issue_id, s.id)
        ):
            texts[issue_id].append(text)
        for issue_id, candidates in texts.items():
            for text in candidates:
                if look.over():
                    look.cut_short = True
                    return
                try:
                    found = patterns.search(compiled, text)
                except TimeoutError:
                    # The line is passed over, as the runner passes one over: it is neither a
                    # match nor a reason to refuse the rule.
                    look.cut_short = True
                    continue
                if found:
                    yield issue_id
                    break
