"""Query parameters read by hand, so that a wrong one is refused with a sentence that names it."""

from fastapi import HTTPException, Request

# The largest id SQLite stores; a larger one would fail in the database rather than here.
MAX_ID = 2**63 - 1


def whole_number(request: Request, name: str, low: int, high: int, problem: str) -> int | None:
    """The parameter as a number in [low, high], None when it is absent, or a 422 saying
    `problem`."""
    raw = request.query_params.get(name)
    if raw is None:
        return None
    # isdigit alone accepts digits from other scripts, which int() then refuses.
    if not (raw.isascii() and raw.isdigit()) or len(raw) > len(str(high)):
        raise HTTPException(status_code=422, detail=problem)
    value = int(raw)
    if not low <= value <= high:
        raise HTTPException(status_code=422, detail=problem)
    return value


def choice(request: Request, name: str, allowed: tuple[str, ...], problem: str) -> str | None:
    raw = request.query_params.get(name)
    if raw is None:
        return None
    if raw not in allowed:
        raise HTTPException(status_code=422, detail=problem)
    return raw


def path_id(raw: str, problem: str) -> int:
    """The id named in a path, or a 404 saying `problem` for anything that cannot be one."""
    if not (raw.isascii() and raw.isdigit()) or len(raw) > len(str(MAX_ID)):
        raise HTTPException(status_code=404, detail=problem)
    value = int(raw)
    if not 1 <= value <= MAX_ID:
        raise HTTPException(status_code=404, detail=problem)
    return value
