import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from alembic import command
from sqlalchemy.dialects import sqlite
from sqlalchemy.ext.asyncio import AsyncEngine
from test_migrate import current_revision

from panoptes.db import schema
from panoptes.db.migrate import _config, upgrade_to_head

SQLITE = sqlite.dialect()

TABLES = [
    "sources",
    "streams",
    "stream_hours",
    "stream_changes",
    "patterns",
    "issues",
    "issue_hours",
    "issue_samples",
    "issue_events",
    "runs",
    "ignore_rules",
    "settings",
]


def upgrade_to(db: Path, revision: str) -> None:
    command.upgrade(_config(db), revision)


def downgrade_to(db: Path, revision: str) -> None:
    command.downgrade(_config(db), revision)


def affinity(type_name: str) -> str:
    """SQLite's own rules for the affinity a declared column type receives."""
    name = type_name.upper()
    if "INT" in name:
        return "INTEGER"
    if any(word in name for word in ("CHAR", "CLOB", "TEXT")):
        return "TEXT"
    if "BLOB" in name or not name:
        return "BLOB"
    if any(word in name for word in ("REAL", "FLOA", "DOUB")):
        return "REAL"
    return "NUMERIC"


def describe_type(column_type: sa.types.TypeEngine[Any]) -> str:
    # The compiled name is compared as well as the affinity: BOOLEAN and JSON share NUMERIC
    # affinity, but SQLAlchemy reads them back differently.
    name = column_type.compile(dialect=SQLITE)
    return f"{affinity(name)}/{name}"


def describe_default(default: object) -> str | None:
    if default is None:
        return None
    if isinstance(default, sa.DefaultClause):
        argument = default.arg
        default = (
            argument
            if isinstance(argument, str)
            else str(argument.compile(dialect=SQLITE, compile_kwargs={"literal_binds": True}))
        )
    text = str(default).strip()
    while text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return text.strip("'\"").lower()


def declared(table: sa.Table) -> dict[str, Any]:
    return {
        "columns": {
            column.name: (
                describe_type(column.type),
                column.nullable,
                describe_default(column.server_default),
            )
            for column in table.columns
        },
        "primary_key": [column.name for column in table.primary_key.columns],
        "unique": sorted(
            (
                (c.name, [column.name for column in c.columns])
                for c in table.constraints
                if isinstance(c, sa.UniqueConstraint)
            ),
            key=repr,
        ),
        "indexes": sorted(
            (
                (i.name, [column.name for column in i.columns], bool(i.unique))
                for i in table.indexes
            ),
            key=repr,
        ),
        "foreign_keys": sorted(
            (
                (
                    list(c.column_keys),
                    c.referred_table.name,
                    [element.column.name for element in c.elements],
                    c.ondelete,
                )
                for c in table.foreign_key_constraints
            ),
            key=repr,
        ),
    }


def reflected(inspector: sa.Inspector, name: str) -> dict[str, Any]:
    return {
        "columns": {
            column["name"]: (
                describe_type(column["type"]),
                column["nullable"],
                describe_default(column["default"]),
            )
            for column in inspector.get_columns(name)
        },
        "primary_key": inspector.get_pk_constraint(name)["constrained_columns"],
        "unique": sorted(
            ((u["name"], list(u["column_names"])) for u in inspector.get_unique_constraints(name)),
            key=repr,
        ),
        "indexes": sorted(
            (
                (i["name"], list(i["column_names"]), bool(i["unique"]))
                for i in inspector.get_indexes(name)
            ),
            key=repr,
        ),
        "foreign_keys": sorted(
            (
                (
                    list(f["constrained_columns"]),
                    f["referred_table"],
                    list(f["referred_columns"]),
                    f["options"].get("ondelete"),
                )
                for f in inspector.get_foreign_keys(name)
            ),
            key=repr,
        ),
    }


def facet_differences(label: str, left: Any, right: Any) -> list[str]:
    if isinstance(left, dict):
        # Columns are compared one by one, so that a failure names the column.
        return [
            f"{label}.{key}: declared {left.get(key)!r}, migrated {right.get(key)!r}"
            for key in sorted(left.keys() | right.keys())
            if left.get(key) != right.get(key)
        ]
    return [f"{label}: declared {left!r}, migrated {right!r}"] if left != right else []


def differences(db: Path, metadata: sa.MetaData) -> list[str]:
    """Every way the migrated database and the declared metadata disagree, in either direction."""
    engine = sa.create_engine(sa.URL.create("sqlite", database=str(db)))
    try:
        with engine.connect() as connection:
            inspector = sa.inspect(connection)
            migrated = set(inspector.get_table_names()) - {"alembic_version"}
            found = [
                f"table {name} is declared but not migrated"
                for name in metadata.tables
                if name not in migrated
            ]
            found += [
                f"table {name} is migrated but not declared"
                for name in migrated
                if name not in metadata.tables
            ]
            for name in migrated & set(metadata.tables):
                left, right = declared(metadata.tables[name]), reflected(inspector, name)
                for facet in left:
                    found += facet_differences(f"{name}.{facet}", left[facet], right[facet])
    finally:
        engine.dispose()
    return found


def test_migration_creates_exactly_the_declared_schema(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db)
    assert sorted(schema.metadata.tables) == sorted(TABLES)
    assert differences(db, schema.metadata) == []
    assert current_revision(db) == "0002"


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("ALTER TABLE streams DROP COLUMN finished_ms", "streams.columns"),
        ("ALTER TABLE streams ADD COLUMN extra TEXT", "streams.columns"),
        ("DROP INDEX ix_issues_status", "issues.indexes"),
        ("CREATE INDEX ix_extra ON runs (started_ms)", "runs.indexes"),
        ("CREATE TABLE stray (id INTEGER)", "table stray is migrated but not declared"),
        ("DROP TABLE settings", "table settings is declared but not migrated"),
    ],
)
def test_comparison_fails_when_the_migrated_database_drifts(
    tmp_path: Path, statement: str, expected: str
) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(statement)
    assert any(expected in line for line in differences(db, schema.metadata))


def _flip_nullable(metadata: sa.MetaData) -> None:
    metadata.tables["sources"].c.kind.nullable = True


def _change_type(metadata: sa.MetaData) -> None:
    metadata.tables["sources"].c.name.type = sa.Integer()


def _change_default(metadata: sa.MetaData) -> None:
    metadata.tables["sources"].c.enabled.server_default = sa.DefaultClause(sa.false())


def _drop_default(metadata: sa.MetaData) -> None:
    metadata.tables["issues"].c.clear_runs.server_default = None


def _change_on_delete(metadata: sa.MetaData) -> None:
    for constraint in metadata.tables["streams"].foreign_key_constraints:
        constraint.ondelete = "SET NULL"


def _drop_unique(metadata: sa.MetaData) -> None:
    table = metadata.tables["streams"]
    table.constraints -= {c for c in table.constraints if isinstance(c, sa.UniqueConstraint)}


def _drop_foreign_key(metadata: sa.MetaData) -> None:
    metadata.tables["issue_hours"].foreign_keys.clear()


def _change_primary_key(metadata: sa.MetaData) -> None:
    table = metadata.tables["patterns"]
    table.c.fingerprint.primary_key = False
    table.append_constraint(sa.PrimaryKeyConstraint("stream_id"))


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (_flip_nullable, "sources.columns"),
        (_change_type, "sources.columns"),
        (_change_default, "sources.columns"),
        (_drop_default, "issues.columns"),
        (_change_on_delete, "streams.foreign_keys"),
        (_drop_unique, "streams.unique"),
        (_drop_foreign_key, "issue_hours.foreign_keys"),
        (_change_primary_key, "patterns.primary_key"),
    ],
)
def test_comparison_fails_when_the_declared_metadata_drifts(
    tmp_path: Path, mutate: Callable[[sa.MetaData], None], expected: str
) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db)
    changed = sa.MetaData()
    for table in schema.metadata.tables.values():
        table.to_metadata(changed)
    mutate(changed)
    assert any(expected in line for line in differences(db, changed))


def test_upgrades_a_milestone_1_database(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0001")
    assert current_revision(db) == "0001"
    upgrade_to_head(db)
    assert current_revision(db) == "0002"
    assert differences(db, schema.metadata) == []


def test_downgrade_removes_the_tables_and_upgrade_restores_them(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db)
    downgrade_to(db, "0001")
    assert current_revision(db) == "0001"
    with closing(sqlite3.connect(db)) as conn:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert names == {"alembic_version"}
    upgrade_to_head(db)
    assert differences(db, schema.metadata) == []


async def _insert(engine: AsyncEngine, table: sa.Table, **values: Any) -> int:
    async with engine.begin() as conn:
        result = await conn.execute(sa.insert(table).values(**values))
    key = result.inserted_primary_key
    assert key is not None
    return int(key[0])


async def _count(engine: AsyncEngine, table: sa.Table) -> int:
    async with engine.connect() as conn:
        return int((await conn.execute(sa.select(sa.func.count()).select_from(table))).scalar_one())


async def _seed_source(engine: AsyncEngine, name: str) -> dict[str, int]:
    """One source with a row in every table that hangs off it, directly or through a stream."""
    source = await _insert(
        engine,
        schema.sources,
        kind="docker",
        name=name,
        config={},
        created_ms=1,
        learning_until_ms=2,
    )
    stream = await _insert(
        engine,
        schema.streams,
        source_id=source,
        key=f"{name}-web",
        name="web",
        container_id="c1",
        image="example/web:1",
        image_id="sha256:aa",
        created_ms=1,
        log_driver="json-file",
        logs_available=True,
        ignored=False,
        status="running",
        restart_count=0,
        restart_samples=[],
        first_seen_ms=1,
        last_listed_ms=1,
        gone=False,
    )
    issue = await _insert(
        engine,
        schema.issues,
        source_id=source,
        stream_id=stream,
        kind="log",
        key="k",
        title="t",
        hard_rule=False,
        status="new",
        flapping=False,
        during_learning=False,
        first_seen_ms=1,
        last_seen_ms=1,
        count=1,
        episode_started_ms=1,
        returns=[],
    )
    await _insert(engine, schema.issue_hours, issue_id=issue, hour_ms=3_600_000, count=1)
    await _insert(engine, schema.issue_samples, issue_id=issue, at_ms=1, slot="first", text="x")
    await _insert(engine, schema.issue_events, issue_id=issue, at_ms=1, type="opened", detail={})
    await _insert(
        engine, schema.stream_hours, stream_id=stream, hour_ms=3_600_000, events=1, candidates=1
    )
    await _insert(
        engine, schema.stream_changes, stream_id=stream, at_ms=1, kind="created", detail={}
    )
    await _insert(
        engine,
        schema.patterns,
        stream_id=stream,
        fingerprint="f" * 32,
        count=1,
        first_seen_ms=1,
        last_seen_ms=1,
    )
    await _insert(
        engine, schema.ignore_rules, kind="stream", stream_id=stream, value="web", created_ms=1
    )
    return {"source": source, "stream": stream, "issue": issue}


SEEDED = [
    t for t in (getattr(schema, name) for name in TABLES) if t.name not in ("runs", "settings")
]


async def test_cascade_removes_a_sources_rows(engine: AsyncEngine) -> None:
    doomed = await _seed_source(engine, "alpha")
    await _seed_source(engine, "beta")
    assert {await _count(engine, table) for table in SEEDED} == {2}
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == doomed["source"]))
    for table in SEEDED:
        assert await _count(engine, table) == 1, table.name


async def test_cascade_removes_a_streams_rows_but_not_its_sources(engine: AsyncEngine) -> None:
    doomed = await _seed_source(engine, "alpha")
    source_level = await _insert(
        engine,
        schema.issues,
        source_id=doomed["source"],
        stream_id=None,
        kind="observation",
        key="source:unreachable",
        title="t",
        hard_rule=True,
        status="new",
        flapping=False,
        during_learning=False,
        first_seen_ms=1,
        last_seen_ms=1,
        count=1,
        episode_started_ms=1,
        returns=[],
    )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == doomed["stream"]))
    for table in [schema.streams, schema.stream_hours, schema.stream_changes, schema.patterns]:
        assert await _count(engine, table) == 0, table.name
    assert await _count(engine, schema.ignore_rules) == 0
    assert await _count(engine, schema.sources) == 1
    async with engine.connect() as conn:
        remaining = (await conn.execute(sa.select(schema.issues.c.id))).scalars().all()
    assert remaining == [source_level]
    assert {
        await _count(engine, t)
        for t in (schema.issue_hours, schema.issue_samples, schema.issue_events)
    } == {0}
