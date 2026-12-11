"""The stories: the issues that began together, each told as one row on the Issues page. Nothing
here writes; Resolve all and Mute act on each member through the issues' own routes."""

import dataclasses
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.ext.asyncio import AsyncConnection

from panoptes.api.answers import remembered
from panoptes.api.params import path_id
from panoptes.store.stories import StoryView, list_stories, read_story
from panoptes.store.views import issue_rows

NO_SUCH_STORY = "No such story."

router = APIRouter()


async def _bodies(
    conn: AsyncConnection, found: list[StoryView], now_ms: int, *, drawn_only: bool = False
) -> list[dict[str, Any]]:
    """Each story with each member's row as the list shows it, so that a story's lanes and its
    opening need no other read. With `drawn_only`, only the members the story draws carry one:
    on a busy hub most members are set aside, and their rows were most of the list's weight."""
    rows = await issue_rows(
        conn,
        {m.issue_id for story in found for m in story.members if m.shown or not drawn_only},
        now_ms=now_ms,
    )
    bodies = []
    for story in found:
        body = dataclasses.asdict(story)
        for member in body["members"]:
            row = rows.get(member["issue_id"])
            member["issue"] = None if row is None else dataclasses.asdict(row)
        bodies.append(body)
    return bodies


@router.get("/api/stories")
@remembered(30)
async def stories(request: Request) -> JSONResponse:
    """Every story with two or more members open and not set aside, the newest first."""
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await list_stories(conn, now_ms=now_ms)
        bodies = await _bodies(conn, found, now_ms, drawn_only=True)
    return JSONResponse({"stories": bodies, "now_ms": now_ms})


@router.get("/api/stories/{story_id}")
async def story(request: Request, story_id: str) -> JSONResponse:
    """One story, over or not, with all its members, for an issue's page."""
    wanted = path_id(story_id, NO_SUCH_STORY)
    now_ms = request.app.state.clock()
    async with request.app.state.engine.connect() as conn:
        found = await read_story(conn, wanted, now_ms=now_ms)
        if found is None:
            raise HTTPException(status_code=404, detail=NO_SUCH_STORY)
        [body] = await _bodies(conn, [found], now_ms)
    return JSONResponse(body)
