"""The changes linked to an issue, read from the changes and outages the passes recorded."""

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine

from panoptes.db import schema
from panoptes.store.linked import linked_changes
from seed import DAY, MIN, Seed


async def test_an_issue_is_linked_to_changes_on_its_stream_its_host_and_a_host_it_names(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, 1_767_323_045_000)
    nas = await seed.source("nas")
    router = await seed.source("gateway")
    other = await seed.source("far")
    app = await seed.stream(nas, "app")
    db = await seed.stream(nas, "db")
    dns = await seed.stream(router, "dns")
    lone = await seed.stream(other, "lone")
    onset = seed.now_ms - 10 * MIN
    issue = await seed.issue(nas, app, "ERROR cannot reach gateway", onset_ms=onset)
    for stream, minutes, kind in (
        (app, 40, "image_changed"),
        (db, 15, "created"),
        (dns, 5, "updated"),
        (lone, 3, "image_changed"),
        (app, 1, "checkpoint_reset"),
    ):
        await seed.insert(
            schema.stream_changes,
            stream_id=stream,
            at_ms=onset - minutes * MIN,
            kind=kind,
            detail={"image": "example/app:2"},
        )
    await seed.insert(
        schema.outages, source_id=router, start_ms=onset - 30 * MIN, end_ms=onset - 20 * MIN
    )
    # Long before it began, so not linked.
    await seed.insert(
        schema.stream_changes, stream_id=app, at_ms=onset - DAY, kind="created", detail={}
    )

    async with engine.connect() as conn:
        found = (await linked_changes(conn, [issue]))[issue]

    assert [(c.relation, c.kind, c.host, c.stream) for c in found] == [
        ("stream", "image_changed", "nas", "app"),
        ("host", "created", "nas", "db"),
        ("named", "updated", "gateway", "dns"),
    ]
    assert found[0].detail == {"image": "example/app:2"}
    assert found[0].at_ms == onset - 40 * MIN


async def test_a_host_coming_back_is_linked_with_how_long_it_was_out(engine: AsyncEngine) -> None:
    seed = Seed(engine, 1_767_323_045_000)
    nas = await seed.source("nas")
    app = await seed.stream(nas, "app")
    onset = seed.now_ms - 10 * MIN
    issue = await seed.issue(nas, app, "ERROR x", onset_ms=onset)
    await seed.insert(
        schema.outages, source_id=nas, start_ms=onset - 50 * MIN, end_ms=onset - 5 * MIN
    )
    # Still out, so it has not come back.
    other = await seed.source("other")
    await seed.insert(schema.outages, source_id=other, start_ms=onset - 5 * MIN)

    async with engine.connect() as conn:
        [back] = (await linked_changes(conn, [issue]))[issue]

    assert (back.kind, back.relation, back.stream, back.detail) == (
        "host_back",
        "host",
        None,
        {"minutes_out": "45"},
    )


async def test_no_issues_link_nothing(engine: AsyncEngine) -> None:
    async with engine.connect() as conn:
        assert await linked_changes(conn, []) == {}
        assert await linked_changes(conn, [999]) == {}


async def test_many_issues_are_linked_as_each_alone_in_a_fixed_number_of_queries(
    engine: AsyncEngine,
) -> None:
    seed = Seed(engine, 1_767_323_045_000)
    hosts = [await seed.source(f"host-{n}") for n in range(4)]
    streams = [await seed.stream(host, f"app-{n}") for n, host in enumerate(hosts)]
    issues = []
    for n in range(12):
        host, stream = hosts[n % 4], streams[n % 4]
        # Onsets days apart, so that each issue's lookback holds changes the others' do not.
        onset = seed.now_ms - n * DAY - 10 * MIN
        named = f"host-{(n + 1) % 4}"
        issues.append(
            await seed.issue(host, stream, f"ERROR {n} cannot reach {named}", onset_ms=onset)
        )
        await seed.insert(
            schema.stream_changes,
            stream_id=streams[(n + 1) % 4],
            at_ms=onset - (n + 2) * MIN,
            kind="image_changed",
            detail={"image": f"example/app:{n}"},
        )
        await seed.insert(
            schema.stream_changes,
            stream_id=stream,
            at_ms=onset - 3 * MIN,
            kind="updated",
            detail={},
        )
        await seed.insert(
            schema.outages, source_id=host, start_ms=onset - 30 * MIN, end_ms=onset - 20 * MIN
        )

    async with engine.connect() as conn:
        alone = {issue: (await linked_changes(conn, [issue]))[issue] for issue in issues}
        statements: list[str] = []

        def count(*args: object) -> None:
            statements.append(str(args[2]))

        sync = engine.sync_engine
        event.listen(sync, "before_cursor_execute", count)
        try:
            together = await linked_changes(conn, issues)
        finally:
            event.remove(sync, "before_cursor_execute", count)

    assert together == alone
    assert any(found for found in together.values())
    # The issues, the hosts, the samples, the changes and the outages: none read per issue.
    assert len(statements) <= 5
