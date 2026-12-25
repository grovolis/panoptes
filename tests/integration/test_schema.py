import sqlite3
import warnings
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

from accounts import KEY
from panoptes.db import schema
from panoptes.db.migrate import _config, head_revision, upgrade_to_head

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
    "issue_windows",
    "observation_spells",
    "issue_events",
    "runs",
    "ignore_rules",
    "settings",
    "account",
    "recovery_codes",
    "sessions",
    "sign_in_failures",
    "passkeys",
    "secrets",
    "model_calls",
    "spend_events",
    "placeholders",
    "spend_months",
    "channels",
    "digests",
    "notifications",
    "notification_issues",
    "deliveries",
    "network_drops",
    "network_drop_hosts",
    "alert_queue",
    "pending_streams",
    "maintenance_windows",
    "maintenance_events",
    "suggestions",
    "quiet_hours",
    "stream_read_hours",
    "facts",
    "outages",
    "spot_checks",
    "conversations",
    "conversation_turns",
    "stories",
    "story_members",
    "bursts",
    "spikes",
    "dependencies",
    "routines",
    "routine_runs",
    "grants",
    "grant_tokens",
    "mcp_audit",
    "proposal_submissions",
    "oauth_clients",
    "oauth_codes",
    "watches",
    "fixes",
]


def upgrade_to(db: Path, revision: str) -> None:
    command.upgrade(_config(db, KEY), revision)


def downgrade_to(db: Path, revision: str) -> None:
    command.downgrade(_config(db, KEY), revision)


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
        "autoincrement": bool(table.kwargs.get("sqlite_autoincrement")),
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
                (
                    i.name,
                    [_part(part) for part in i.expressions],
                    bool(i.unique),
                    _condition(i.dialect_options["sqlite"].get("where")),
                )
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


def _condition(where: Any) -> str | None:
    """The condition of a partial index, written the same way from either side."""
    return None if where is None else " ".join(str(where).split()).upper()


def reflected(connection: sa.Connection, inspector: sa.Inspector, name: str) -> dict[str, Any]:
    # Reflection cannot see AUTOINCREMENT, so it is read from the statement that made the table.
    statement = connection.exec_driver_sql(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).scalar_one()
    return {
        "autoincrement": "AUTOINCREMENT" in statement.upper(),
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
            ((u["name"], list(u["column_names"])) for u in _uniques(inspector, name)),
            key=repr,
        ),
        "indexes": sorted(
            [
                (
                    i["name"],
                    list(i["column_names"]),
                    bool(i["unique"]),
                    _condition(i.get("dialect_options", {}).get("sqlite_where")),
                )
                for i in _indexes(inspector, name)
            ]
            + _expression_indexes(connection, name),
            key=repr,
        ),
        "foreign_keys": _foreign_keys(connection, name),
    }


def _foreign_keys(connection: Any, table: str) -> list[Any]:
    """The foreign keys as SQLite enforces them. SQLAlchemy's reflection reads `ON DELETE` only
    from a table constraint, and a column added by ALTER TABLE declares its key inline."""
    keys: dict[int, tuple[list[str], str, list[str], str | None]] = {}
    rows = connection.exec_driver_sql(f"PRAGMA foreign_key_list({table})")
    for key, _seq, referred, column, referred_column, _update, on_delete, _match in rows:
        found = keys.setdefault(
            key, ([], referred, [], None if on_delete == "NO ACTION" else on_delete)
        )
        found[0].append(column)
        found[2].append(referred_column)
    return sorted(keys.values(), key=repr)


def facet_differences(label: str, left: Any, right: Any) -> list[str]:
    if isinstance(left, dict):
        # Columns are compared one by one, so that a failure names the column.
        return [
            f"{label}.{key}: declared {left.get(key)!r}, migrated {right.get(key)!r}"
            for key in sorted(left.keys() | right.keys())
            if left.get(key) != right.get(key)
        ]
    return [f"{label}: declared {left!r}, migrated {right!r}"] if left != right else []


def _indexes(inspector: sa.Inspector, name: str) -> list[Any]:
    # Reflection warns that it skips an index on an expression; `_expression_indexes` reads it.
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Skipped unsupported reflection", sa.exc.SAWarning)
        return list(inspector.get_indexes(name))


def _uniques(inspector: sa.Inspector, name: str) -> list[Any]:
    with warnings.catch_warnings():
        warnings.filterwarnings("ignore", "Skipped unsupported reflection", sa.exc.SAWarning)
        return list(inspector.get_unique_constraints(name))


def _part(part: Any) -> str:
    """A declared index's column by its name, or its expression as written."""
    return part.name if isinstance(part, sa.Column) else str(part.text)


def _expression_indexes(connection: Any, table: str) -> list[Any]:
    """The indexes on an expression, which SQLAlchemy's reflection skips, read from SQLite's own
    record of them: their parts as written, uniqueness and any condition."""
    found = []
    rows = connection.exec_driver_sql(
        "SELECT name, sql FROM sqlite_master WHERE type = 'index' AND tbl_name = ? "
        "AND sql IS NOT NULL",
        (table,),
    )
    for name, sql in rows:
        body = sql[sql.index("(", sql.upper().index(" ON ")) + 1 :]
        depth, parts, current = 0, [], ""
        for char in body:
            if char == "(":
                depth += 1
            elif char == ")":
                if depth == 0:
                    break
                depth -= 1
            if char == "," and depth == 0:
                parts.append(current.strip())
                current = ""
            else:
                current += char
        parts.append(current.strip())
        if all("(" not in part for part in parts):
            continue
        where = sql.upper().split(" WHERE ", 1)
        found.append(
            (
                name,
                parts,
                sql.upper().startswith("CREATE UNIQUE"),
                _condition(where[1] if len(where) > 1 else None),
            )
        )
    return found


def differences(db: Path, metadata: sa.MetaData) -> list[str]:
    """The ways the migrated database and the declared metadata disagree, in either direction,
    in the facets compared: tables, columns with their types, nullability and defaults, keys,
    indexes with their conditions, foreign keys and AUTOINCREMENT. CHECK constraints and other
    table options are not compared; the one the schema declares, on the account's id, has a test
    of its own."""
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
                left, right = (
                    declared(metadata.tables[name]),
                    reflected(connection, inspector, name),
                )
                for facet in left:
                    found += facet_differences(f"{name}.{facet}", left[facet], right[facet])
    finally:
        engine.dispose()
    return found


def test_migration_creates_exactly_the_declared_schema(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    assert sorted(schema.metadata.tables) == sorted(TABLES)
    assert differences(db, schema.metadata) == []
    assert current_revision(db) == head_revision()


@pytest.mark.parametrize(
    ("statement", "expected"),
    [
        ("ALTER TABLE streams DROP COLUMN finished_ms", "streams.columns"),
        ("ALTER TABLE streams ADD COLUMN extra TEXT", "streams.columns"),
        ("DROP INDEX ix_issues_status", "issues.indexes"),
        ("DROP INDEX ix_issue_samples_issue_id", "issue_samples.indexes"),
        ("DROP INDEX ix_issues_stream_id", "issues.indexes"),
        ("DROP INDEX ix_issues_lower_topic", "issues.indexes"),
        ("CREATE INDEX ix_extra ON runs (started_ms)", "runs.indexes"),
        ("DROP INDEX ux_issues_source_kind_key", "issues.indexes"),
        (
            "DROP INDEX ux_issues_stream_kind_key; CREATE UNIQUE INDEX ux_issues_stream_kind_key "
            "ON issues (source_id, stream_id, kind, key)",
            "issues.indexes",
        ),
        ("CREATE TABLE stray (id INTEGER)", "table stray is migrated but not declared"),
        ("DROP TABLE settings", "table settings is declared but not migrated"),
    ],
)
def test_comparison_fails_when_the_migrated_database_drifts(
    tmp_path: Path, statement: str, expected: str
) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.executescript(statement)
    assert any(expected in line for line in differences(db, schema.metadata))


def test_comparison_fails_when_the_migrated_table_lacks_autoincrement(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("PRAGMA writable_schema = ON")
        conn.execute(
            "UPDATE sqlite_master SET sql = replace(sql, ' AUTOINCREMENT', '') WHERE name = 'runs'"
        )
        conn.execute("PRAGMA writable_schema = OFF")
    assert any("runs.autoincrement" in line for line in differences(db, schema.metadata))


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


def _drop_autoincrement(metadata: sa.MetaData) -> None:
    del metadata.tables["issues"].kwargs["sqlite_autoincrement"]


def _drop_an_index(metadata: sa.MetaData) -> None:
    table = metadata.tables["ignore_rules"]
    table.indexes -= {i for i in table.indexes if i.name == "ix_ignore_rules_stream_id"}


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
        (_drop_autoincrement, "issues.autoincrement"),
        (_drop_an_index, "ignore_rules.indexes"),
    ],
)
def test_comparison_fails_when_the_declared_metadata_drifts(
    tmp_path: Path, mutate: Callable[[sa.MetaData], None], expected: str
) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    changed = sa.MetaData()
    for table in schema.metadata.tables.values():
        table.to_metadata(changed)
    mutate(changed)
    assert any(expected in line for line in differences(db, changed))


def test_upgrades_a_milestone_1_database(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0001")
    assert current_revision(db) == "0001"
    upgrade_to_head(db, KEY)
    assert current_revision(db) == head_revision()
    assert differences(db, schema.metadata) == []


def test_downgrade_removes_the_tables_and_upgrade_restores_them(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    downgrade_to(db, "0001")
    assert current_revision(db) == "0001"
    with closing(sqlite3.connect(db)) as conn:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    # SQLite keeps its own sequence table once any AUTOINCREMENT table has existed.
    assert names - {"sqlite_sequence"} == {"alembic_version"}
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []


def _stream_columns(db: Path) -> dict[str, str]:
    with closing(sqlite3.connect(db)) as conn:
        return {row[1]: row[2] for row in conn.execute("PRAGMA table_info(streams)")}


def test_the_stream_checkpoint_becomes_text(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0002")
    assert _stream_columns(db)["checkpoint_ns"] == "BIGINT"
    upgrade_to_head(db, KEY)
    columns = _stream_columns(db)
    assert columns["checkpoint"] == "TEXT" and "checkpoint_ns" not in columns
    downgrade_to(db, "0002")
    columns = _stream_columns(db)
    assert columns["checkpoint_ns"] == "BIGINT" and "checkpoint" not in columns
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []


_ISSUE = (
    "INSERT INTO issues (source_id, stream_id, kind, key, title, status, first_seen_ms, "
    "last_seen_ms, count, episode_started_ms, returns) VALUES (?, ?, ?, ?, 't', 'untriaged', "
    "1, 1, 1, 1, '[]')"
)


def _rows_at_0003(db: Path) -> None:
    """A 0003 database holding two issues for the same key of a stream, and two for the same
    key of the source as a whole, as only two runs without the lease could have made."""
    upgrade_to(db, "0003")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (id, kind, name, config, created_ms, learning_until_ms) "
            "VALUES (1, 'docker_local', 'local', '{}', 1, 1)"
        )
        conn.execute(
            "INSERT INTO streams (id, source_id, key, name, container_id, image, image_id, "
            "created_ms, log_driver, logs_available, ignored, status, restart_count, "
            "restart_samples, first_seen_ms, last_listed_ms, gone) VALUES (1, 1, 'web', 'web', "
            "'c', 'i', 'sha256:aa', 1, 'json-file', 1, 0, 'running', 0, '[]', 1, 1, 0)"
        )
        for stream_id, kind, key in [
            (1, "log", "aa"),
            (1, "log", "aa"),
            (1, "log", "bb"),
            (None, "observation", "obs:unreachable"),
            (None, "observation", "obs:unreachable"),
            (1, "observation", "obs:unreachable"),
        ]:
            conn.execute(_ISSUE, (1, stream_id, kind, key))
        conn.execute(
            "INSERT INTO issue_samples (issue_id, at_ms, slot, text) VALUES (2, 1, 'first', 'x')"
        )


def _issue_keys(db: Path) -> list[tuple[int, int | None, str, str]]:
    with closing(sqlite3.connect(db)) as conn:
        return list(conn.execute("SELECT id, stream_id, kind, key FROM issues ORDER BY id"))


def test_an_issue_key_becomes_unique_and_older_duplicates_keep_theirs(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    _rows_at_0003(db)
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []
    # The oldest issue of a key keeps it, as find_issues always chose; a later one keeps its
    # rows under a key that no fingerprint can take.
    assert _issue_keys(db) == [
        (1, 1, "log", "aa"),
        (2, 1, "log", "aa#2"),
        (3, 1, "log", "bb"),
        (4, None, "observation", "obs:unreachable"),
        (5, None, "observation", "obs:unreachable#5"),
        (6, 1, "observation", "obs:unreachable"),
    ]
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT issue_id FROM issue_samples").fetchall() == [(2,)]
        for stream_id, key in ((1, "aa"), (None, "obs:unreachable")):
            kind = "log" if stream_id else "observation"
            with pytest.raises(sqlite3.IntegrityError):
                conn.execute(_ISSUE, (1, stream_id, kind, key))
        # The same key in another kind, or for the source rather than a stream, is another issue.
        conn.execute(_ISSUE, (1, 1, "observation", "aa"))
        conn.execute(_ISSUE, (1, None, "log", "aa"))
    downgrade_to(db, "0003")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(_ISSUE, (1, 1, "log", "aa"))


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
        first_read_ms=2,
        first_look_ms=2,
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
        baseline=False,
        first_seen_ms=1,
        last_seen_ms=1,
        count=1,
        episode_started_ms=1,
        returns=[],
    )
    await _insert(engine, schema.issue_hours, issue_id=issue, hour_ms=3_600_000, count=1)
    await _insert(engine, schema.issue_samples, issue_id=issue, at_ms=1, slot="first", text="x")
    await _insert(
        engine,
        schema.issue_windows,
        issue_id=issue,
        stream_id=stream,
        onset_ms=1,
        lines=[[1, "x"]],
        before=0,
        after=0,
        last_ms=1,
        created_ms=1,
    )
    await _insert(engine, schema.issue_events, issue_id=issue, at_ms=1, type="opened", detail={})
    await _insert(
        engine, schema.observation_spells, issue_id=issue, started_ms=1, last_seen_ms=1, open=False
    )
    await _insert(
        engine, schema.stream_hours, stream_id=stream, hour_ms=3_600_000, events=1, candidates=1
    )
    await _insert(
        engine, schema.stream_changes, stream_id=stream, at_ms=1, kind="created", detail={}
    )
    await _insert(engine, schema.outages, source_id=source, start_ms=1, end_ms=2)
    await _insert(
        engine,
        schema.spikes,
        stream_id=stream,
        start_ms=1,
        last_ms=1,
        lines=500,
        usual=1,
        times_usual=500,
        top=[],
        created_ms=1,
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
    rule = await _insert(
        engine, schema.ignore_rules, kind="stream", stream_id=stream, value="web", created_ms=1
    )
    await _insert(
        engine,
        schema.suggestions,
        kind="test",
        dedupe_key=f"{name}-key",
        title="t",
        why="w",
        proposal={},
        evidence={},
        status="open",
        created_ms=1,
        source_id=source,
        stream_id=stream,
        issue_id=issue,
        rule_id=rule,
    )
    await _insert(engine, schema.spot_checks, week="2027-01-11", issue_id=issue, created_ms=1)
    conversation = await _insert(
        engine,
        schema.conversations,
        issue_id=issue,
        member_ids=[issue],
        data="{}",
        privacy="standard",
        hidden={},
        model="synthetic-model",
        created_ms=1,
        updated_ms=1,
    )
    await _insert(
        engine,
        schema.conversation_turns,
        conversation_id=conversation,
        role="owner",
        text="Why?",
        at_ms=1,
    )
    await _insert(engine, schema.pending_streams, source_id=source, key="later", rules=[])
    await _insert(
        engine,
        schema.runs,
        started_ms=1,
        events_read=0,
        candidates=0,
        patterns=0,
        known_or_ignored=0,
        new_issues=0,
        truncated_streams=0,
    )
    await _insert(engine, schema.model_calls, **_model_call(stream))
    await _insert(
        engine,
        schema.spend_events,
        month=f"2026-{name}",
        kind="warning",
        cap_micro=1_000_000,
        at_ms=1,
        spent_micro=800_000,
    )
    digest = await _insert(
        engine,
        schema.digests,
        period_start_ms=0,
        # Unique, and the source's id is too.
        period_end_ms=source,
        created_ms=1,
        kind="template",
        items=[],
        counts={},
    )
    channel = await _insert(
        engine,
        schema.channels,
        name=name,
        kind="apprise",
        alerts=True,
        digest=False,
        notices=False,
        enabled=True,
        created_ms=1,
    )
    notification = await _insert(
        engine,
        schema.notifications,
        kind="alert",
        created_ms=1,
        title="t",
        message={},
        source_id=source,
        stream_id=stream,
        digest_id=digest,
    )
    await _insert(
        engine,
        schema.notification_issues,
        notification_id=notification,
        issue_id=issue,
        role="sent",
    )
    await _insert(
        engine,
        schema.deliveries,
        notification_id=notification,
        channel_id=channel,
        status="pending",
        attempts=0,
        next_attempt_ms=1,
    )
    await _insert(engine, schema.alert_queue, issue_id=issue, queued_ms=1)
    window = await _insert(
        engine,
        schema.maintenance_windows,
        start_ms=1,
        end_ms=2,
        limit_ms=3,
        notification_id=notification,
    )
    await _insert(
        engine,
        schema.maintenance_events,
        window_id=window,
        source_id=source,
        stream_id=stream,
        kind="docker_restarted",
        at_ms=1,
        detected_ms=2,
    )
    await _insert(engine, schema.stream_read_hours, stream_id=stream, hour_ms=3_600_000)
    quiet = await _insert(
        engine,
        schema.quiet_hours,
        stream_id=stream,
        weekdays=127,
        start_minute=120,
        minutes=90,
        created_ms=1,
        origin="owner",
    )
    await _insert(
        engine,
        schema.facts,
        source_id=source,
        stream_id=stream,
        text="Backups run at night.",
        created_ms=1,
        origin="owner",
        counted_from_ms=1,
    )
    await _insert(
        engine,
        schema.watches,
        scope="stream",
        source_id=source,
        stream_id=stream,
        title="backup",
        loud="alert",
        cadence="once",
        origin="owner",
        from_issue_id=issue,
        created_ms=1,
        changed_ms=1,
    )
    await _insert(engine, schema.fixes, issue_id=issue, resolved_ms=1, at_ms=1, text="New disk.")
    story = await _insert(engine, schema.stories, began_ms=1, created_ms=1)
    await _insert(
        engine,
        schema.story_members,
        story_id=story,
        issue_id=issue,
        onset_ms=1,
        joined_by="names",
        named_source_id=source,
    )
    drop = await _insert(engine, schema.network_drops, since_ms=1, start_ms=1, story_id=story)
    await _insert(engine, schema.network_drop_hosts, drop_id=drop, source_id=source)
    await _insert(
        engine, schema.bursts, stream_id=stream, fingerprint="", start_ms=1, end_ms=2, lines=3
    )
    routine = await _insert(
        engine,
        schema.routines,
        source_id=source,
        stream_id=stream,
        fingerprint="",
        members=[],
        name="Backup",
        period_minutes=1440,
        weekdays=127,
        phase_minute=1150,
        tolerance_minutes=10,
        usual_minutes=40,
        long_minutes=55,
        on_miss="digest",
        origin="owner",
        created_ms=1,
    )
    await _insert(engine, schema.routine_runs, routine_id=routine, slot_ms=1, state="missed")
    async with engine.begin() as conn:
        await conn.execute(
            sa.update(schema.issues)
            .where(schema.issues.c.id == issue)
            .values(maintenance_id=window, quiet_hours_id=quiet, quiet_until_ms=5)
        )
    return {
        "source": source,
        "stream": stream,
        "issue": issue,
        "digest": digest,
        "channel": channel,
        "notification": notification,
        "window": window,
        "quiet": quiet,
    }


def _model_call(stream_id: int | None) -> dict[str, Any]:
    return {
        "at_ms": 1,
        "job": "triage",
        "preset": "balanced",
        "model": "example-model",
        "stream_id": stream_id,
        "outcome": "ok",
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "cost_micro": 12,
        "cost_source": "price_table",
    }


SIGN_IN_TABLES = ("account", "recovery_codes", "sessions", "sign_in_failures", "passkeys")
SEEDED = [
    t
    for t in (getattr(schema, name) for name in TABLES)
    if t.name
    not in (
        "runs",
        "settings",
        "secrets",
        "model_calls",
        "spend_events",
        "placeholders",
        "spend_months",
        # A notification outlives what it was about; see the test of what it keeps.
        "channels",
        "digests",
        "notifications",
        "deliveries",
        # A window is the hub's, not a source's; its events go with the source.
        "maintenance_windows",
        # So is a story, whose members go with their issues and which housekeeping deletes.
        "stories",
        # A drop goes with its story, and each host it lost with that host.
        "network_drops",
        *SIGN_IN_TABLES,
        # A program's grant is the owner's, as a session is.
        "grants",
        "grant_tokens",
        "mcp_audit",
        "proposal_submissions",
        # So are the clients it is made through, and their codes.
        "oauth_clients",
        "oauth_codes",
        # A dependency joins two sources; its own test shows either going takes it.
        "dependencies",
    )
]


async def test_cascade_removes_a_sources_rows(engine: AsyncEngine) -> None:
    doomed = await _seed_source(engine, "alpha")
    await _seed_source(engine, "beta")
    assert {await _count(engine, table) for table in SEEDED} == {2}
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == doomed["source"]))
    for table in SEEDED:
        assert await _count(engine, table) == 1, table.name


async def test_either_host_going_takes_its_dependencies(engine: AsyncEngine) -> None:
    hosts = [
        await _insert(engine, schema.sources, kind="docker", name=n, config={}, created_ms=1)
        for n in ("alpha", "beta", "gamma")
    ]
    for dependent, on in ((hosts[0], hosts[1]), (hosts[2], hosts[0]), (hosts[2], hosts[1])):
        await _insert(
            engine,
            schema.dependencies,
            source_id=dependent,
            on_source_id=on,
            origin="owner",
            created_ms=1,
        )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.sources).where(schema.sources.c.id == hosts[0]))
        left = (
            await conn.execute(
                sa.select(schema.dependencies.c.source_id, schema.dependencies.c.on_source_id)
            )
        ).all()
    assert [tuple(row) for row in left] == [(hosts[2], hosts[1])]


async def test_a_dependency_needs_two_hosts(engine: AsyncEngine) -> None:
    host = await _insert(engine, schema.sources, kind="docker", name="a", config={}, created_ms=1)
    with pytest.raises(sa.exc.IntegrityError):
        await _insert(
            engine,
            schema.dependencies,
            source_id=host,
            on_source_id=host,
            origin="owner",
            created_ms=1,
        )


async def test_a_window_going_takes_its_events_and_leaves_what_it_explained(
    engine: AsyncEngine,
) -> None:
    doomed = await _seed_source(engine, "alpha")
    async with engine.begin() as conn:
        await conn.execute(
            sa.delete(schema.maintenance_windows).where(
                schema.maintenance_windows.c.id == doomed["window"]
            )
        )
        issue = (
            await conn.execute(
                sa.select(schema.issues.c.maintenance_id).where(
                    schema.issues.c.id == doomed["issue"]
                )
            )
        ).one()
    assert issue.maintenance_id is None
    assert await _count(engine, schema.maintenance_events) == 0
    assert await _count(engine, schema.issues) == 1


async def test_quiet_hours_going_leave_the_issue_they_held(engine: AsyncEngine) -> None:
    doomed = await _seed_source(engine, "alpha")
    async with engine.begin() as conn:
        await conn.execute(
            sa.delete(schema.quiet_hours).where(schema.quiet_hours.c.id == doomed["quiet"])
        )
        issue = (
            await conn.execute(
                sa.select(schema.issues.c.quiet_hours_id).where(
                    schema.issues.c.id == doomed["issue"]
                )
            )
        ).one()
    assert issue.quiet_hours_id is None
    assert await _count(engine, schema.issues) == 1


async def test_a_notification_going_leaves_its_window(engine: AsyncEngine) -> None:
    doomed = await _seed_source(engine, "alpha")
    async with engine.begin() as conn:
        await conn.execute(
            sa.delete(schema.notifications).where(
                schema.notifications.c.id == doomed["notification"]
            )
        )
        window = (
            await conn.execute(
                sa.select(schema.maintenance_windows.c.notification_id).where(
                    schema.maintenance_windows.c.id == doomed["window"]
                )
            )
        ).one()
    assert window.notification_id is None


async def test_a_stream_going_takes_the_maintenance_events_that_named_it(
    engine: AsyncEngine,
) -> None:
    doomed = await _seed_source(engine, "alpha")
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == doomed["stream"]))
    assert await _count(engine, schema.maintenance_events) == 0
    assert await _count(engine, schema.maintenance_windows) == 1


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
        baseline=False,
        first_seen_ms=1,
        last_seen_ms=1,
        count=1,
        episode_started_ms=1,
        returns=[],
    )
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.streams).where(schema.streams.c.id == doomed["stream"]))
    for table in [
        schema.streams,
        schema.stream_hours,
        schema.stream_read_hours,
        schema.stream_changes,
        schema.patterns,
        schema.quiet_hours,
    ]:
        assert await _count(engine, table) == 0, table.name
    assert await _count(engine, schema.ignore_rules) == 0
    assert await _count(engine, schema.suggestions) == 0
    assert await _count(engine, schema.sources) == 1
    # What a model call cost is kept after its stream has gone.
    async with engine.connect() as conn:
        calls = (await conn.execute(sa.select(schema.model_calls.c.stream_id))).scalars().all()
    assert calls == [None]
    async with engine.connect() as conn:
        sent = (await conn.execute(sa.select(schema.notifications.c.stream_id))).scalars().all()
    assert sent == [None]
    async with engine.connect() as conn:
        remaining = (await conn.execute(sa.select(schema.issues.c.id))).scalars().all()
    assert remaining == [source_level]
    assert {
        await _count(engine, t)
        for t in (
            schema.issue_hours,
            schema.issue_samples,
            schema.issue_windows,
            schema.issue_events,
        )
    } == {0}


# The account is the one row whose id is 1, and a session's id is the hash of its token.
KEYED_BY_ID = [
    table
    for table in schema.metadata.sorted_tables
    if "id" in table.c and table.name not in ("account", "sessions")
]


def test_every_table_with_an_id_has_one_and_it_is_autoincrement() -> None:
    assert {t.name for t in KEYED_BY_ID} == {
        "sources",
        "streams",
        "stream_changes",
        "issues",
        "issue_samples",
        "issue_windows",
        "observation_spells",
        "issue_events",
        "runs",
        "ignore_rules",
        "recovery_codes",
        "passkeys",
        "maintenance_windows",
        "maintenance_events",
        "suggestions",
        "quiet_hours",
        "facts",
        "outages",
        "spot_checks",
        "conversations",
        "conversation_turns",
        "stories",
        "bursts",
        "spikes",
        "dependencies",
        "routines",
        "model_calls",
        "spend_events",
        "channels",
        "digests",
        "notifications",
        "deliveries",
        "grants",
        "mcp_audit",
        "proposal_submissions",
        "watches",
        "fixes",
        "network_drops",
    }
    for table in KEYED_BY_ID:
        assert table.kwargs.get("sqlite_autoincrement") is True, table.name


@pytest.mark.parametrize("table", KEYED_BY_ID, ids=lambda t: t.name)
async def test_an_id_is_never_reused(engine: AsyncEngine, table: sa.Table) -> None:
    alpha = await _seed_source(engine, "alpha")
    beta = await _insert(
        engine, schema.sources, kind="docker", name="beta", config={}, created_ms=1
    )
    await _insert(
        engine,
        schema.dependencies,
        source_id=alpha["source"],
        on_source_id=beta,
        origin="owner",
        created_ms=1,
    )
    await _insert(engine, schema.recovery_codes, code_hash="h", created_ms=1)
    await _insert(
        engine,
        schema.passkeys,
        name="Phone",
        credential_id=b"credential",
        public_key=b"key",
        sign_count=0,
        transports=[],
        rp_id="hub.example.org",
        created_ms=1,
    )
    await _insert(
        engine,
        schema.grants,
        kind="token",
        name="Agent",
        scopes=["read"],
        privacy="standard",
        audience="lan",
        created_ms=1,
        expires_ms=2,
    )
    await _insert(engine, schema.mcp_audit, tool="overview", outcome="ok", at_ms=1)
    await _insert(engine, schema.proposal_submissions, kind="mcp_fact", at_ms=1)
    async with engine.begin() as conn:
        row = (await conn.execute(sa.select(table).order_by(table.c.id.desc()))).first()
        assert row is not None
        values = dict(row._mapping)
        old = values.pop("id")
        await conn.execute(sa.delete(table).where(table.c.id == old))
        result = await conn.execute(sa.insert(table).values(**values))
        assert result.inserted_primary_key is not None
        assert result.inserted_primary_key[0] > old


def test_every_foreign_key_column_leads_a_key_or_an_index() -> None:
    for table in schema.metadata.sorted_tables:
        leading = {tuple(table.primary_key.columns.keys())[:1]}
        leading |= {
            tuple(c.name for c in constraint.columns)[:1]
            for constraint in table.constraints
            if isinstance(constraint, sa.UniqueConstraint)
        }
        leading |= {tuple(c.name for c in index.columns)[:1] for index in table.indexes}
        for constraint in table.foreign_key_constraints:
            first = (constraint.column_keys[0],)
            assert first in leading, f"{table.name}.{first[0]} has no index"


def test_upgrades_a_0004_database(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0004")
    assert current_revision(db) == "0004"
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO settings (key, value) VALUES ('pipeline.interval_seconds', '600')"
        )
    upgrade_to_head(db, KEY)
    assert current_revision(db) == head_revision()
    assert differences(db, schema.metadata) == []
    with closing(sqlite3.connect(db)) as conn:
        # The setting it had, the key check the upgrade wrote, and the mark for the first pass
        # to judge the open issues' stories.
        assert conn.execute("SELECT key FROM settings ORDER BY key").fetchall() == [
            ("pipeline.interval_seconds",),
            ("secrets.check",),
            ("stories:first_pass",),
        ]


def test_downgrade_from_0005_drops_only_the_sign_in_tables(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    downgrade_to(db, "0004")
    with closing(sqlite3.connect(db)) as conn:
        names = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert names.isdisjoint(SIGN_IN_TABLES)
    assert {"sources", "settings"} <= names
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []


def test_the_database_refuses_a_second_account_row(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    insert = (
        "INSERT INTO account (id, username, password_hash, totp_secret, created_ms, "
        "password_changed_ms) VALUES (?, 'owner', 'h', 'S', 1, 1)"
    )
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(insert, (1,))
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(insert, (2,))


def test_upgrades_a_0005_database_and_keeps_its_rules(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0005")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO ignore_rules (kind, value, created_ms) VALUES ('regex', 'job', 1)"
        )
    upgrade_to_head(db, KEY)
    assert current_revision(db) == head_revision()
    assert differences(db, schema.metadata) == []
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT value, problem FROM ignore_rules").fetchall() == [("job", None)]
    downgrade_to(db, "0005")
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(ignore_rules)")}
        assert "problem" not in columns
        assert conn.execute("SELECT value FROM ignore_rules").fetchall() == [("job",)]


def test_the_rule_counters_are_in_the_schema_and_the_migrated_database(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1]: row for row in conn.execute("PRAGMA table_info(ignore_rules)")}
    # name, type, not null, default
    assert columns["matches"][2:4] == ("INTEGER", 1)
    assert columns["matches"][4].strip("'") == "0"
    assert columns["last_matched_ms"][2:4] == ("BIGINT", 0)
    assert columns["counted_from_ms"][2:4] == ("BIGINT", 0)
    with closing(sqlite3.connect(db)) as conn:
        stream_columns = {row[1]: row for row in conn.execute("PRAGMA table_info(streams)")}
    assert stream_columns["error_since_ms"][2:4] == ("BIGINT", 0)
    assert stream_columns["pin_origin"][2:4] == ("TEXT", 0)


def test_upgrades_a_0007_database_and_its_runs_start_with_nothing_triaged(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0007")
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO runs (started_ms, finished_ms, events_read, candidates, patterns, "
            "known_or_ignored, new_issues, truncated_streams) VALUES (1, 2, 3, 4, 5, 6, 7, 8)"
        )
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute(
            "SELECT events_read, triaged, model_cost_micro, digest_items, alerts FROM runs"
        ).fetchall() == [(3, 0, 0, 0, 0)]
    downgrade_to(db, "0007")
    with closing(sqlite3.connect(db)) as conn:
        columns = {row[1] for row in conn.execute("PRAGMA table_info(runs)")}
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        assert conn.execute("SELECT events_read FROM runs").fetchall() == [(3,)]
    assert "triaged" not in columns
    assert tables.isdisjoint({"model_calls", "spend_events", "placeholders"})
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []


async def test_a_spend_event_and_a_placeholder_are_kept_once(engine: AsyncEngine) -> None:
    event = {"month": "2026-11", "kind": "cap", "cap_micro": 5, "at_ms": 1, "spent_micro": 5}
    await _insert(engine, schema.spend_events, **event)
    with pytest.raises(sa.exc.IntegrityError):
        await _insert(engine, schema.spend_events, **event)
    async with engine.begin() as conn:
        await conn.execute(
            sa.insert(schema.placeholders).values(
                kind="host", value="a.example.org", number=1, last_used_ms=1
            )
        )
    for clash in (
        {"value": "a.example.org", "number": 2, "last_used_ms": 1},
        {"value": "b.example.org", "number": 1, "last_used_ms": 1},
    ):
        with pytest.raises(sa.exc.IntegrityError):
            async with engine.begin() as conn:
                await conn.execute(sa.insert(schema.placeholders).values(kind="host", **clash))


async def test_a_notification_outlives_what_it_was_about(engine: AsyncEngine) -> None:
    seeded = await _seed_source(engine, "alpha")
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.channels))
        await conn.execute(sa.delete(schema.digests))
        await conn.execute(sa.delete(schema.sources))
    async with engine.connect() as conn:
        notification = (await conn.execute(sa.select(schema.notifications))).one()
        delivery = (await conn.execute(sa.select(schema.deliveries))).one()
    assert notification.id == seeded["notification"]
    assert (notification.source_id, notification.stream_id, notification.digest_id) == (
        None,
        None,
        None,
    )
    assert delivery.channel_id is None
    assert await _count(engine, schema.notification_issues) == 0
    assert await _count(engine, schema.alert_queue) == 0
    async with engine.begin() as conn:
        await conn.execute(sa.delete(schema.notifications))
    assert await _count(engine, schema.deliveries) == 0


async def test_a_dedupe_key_is_kept_once_and_none_is_no_key(engine: AsyncEngine) -> None:
    def notice(key: str | None) -> dict[str, Any]:
        return {"kind": "notice", "created_ms": 1, "title": "t", "message": {}, "dedupe_key": key}

    for key in (None, None, "spend:1"):
        await _insert(engine, schema.notifications, **notice(key))
    with pytest.raises(sa.exc.IntegrityError):
        await _insert(engine, schema.notifications, **notice("spend:1"))
    period = {"period_start_ms": 0, "period_end_ms": 5, "created_ms": 1, "kind": "template"}
    await _insert(engine, schema.digests, **period, items=[], counts={})
    with pytest.raises(sa.exc.IntegrityError):
        await _insert(engine, schema.digests, **period, items=[], counts={})
    channel = {"kind": "apprise", "alerts": True, "digest": False, "notices": False}
    await _insert(engine, schema.channels, name="Phone", **channel, created_ms=1)
    with pytest.raises(sa.exc.IntegrityError):
        await _insert(engine, schema.channels, name="Phone", **channel, created_ms=1)


def test_upgrades_a_0008_database_and_downgrade_removes_the_notification_tables(
    tmp_path: Path,
) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0008")
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []
    downgrade_to(db, "0008")
    with closing(sqlite3.connect(db)) as conn:
        tables = {
            row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
    assert tables.isdisjoint(
        {"channels", "notifications", "notification_issues", "deliveries", "alert_queue", "digests"}
    )
    assert "model_calls" in tables
    upgrade_to_head(db, KEY)
    assert differences(db, schema.metadata) == []


def test_upgrading_from_0009_leaves_the_timestamp_out_of_log_issue_titles(tmp_path: Path) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0009")
    titles = [
        ("log", "<ts> WARN x"),
        ("log", "[<ts>] WARNING: y"),
        ("log", "(<ts>) | ERROR z"),
        ("log", "<ts> <ts>"),
        ("log", "ERROR at <ts> again"),
        ("observation", "<ts> The container has gone quiet"),
        ("observation", "The container has gone quiet"),
    ]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (id, kind, name, config, created_ms, learning_until_ms) "
            "VALUES (1, 'docker_local', 'local', '{}', 1, 1)"
        )
        for number, (kind, title) in enumerate(titles):
            conn.execute(
                "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms, "
                "last_seen_ms, count, episode_started_ms, returns) "
                "VALUES (1, ?, ?, ?, 'untriaged', 1, 1, 1, 1, '[]')",
                (kind, f"k{number}", title),
            )
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        found = [row[0] for row in conn.execute("SELECT title FROM issues ORDER BY id")]
    assert found == [
        "WARN x",
        "WARNING: y",
        "ERROR z",
        "<ts> <ts>",
        "ERROR at <ts> again",
        "<ts> The container has gone quiet",
        "The container has gone quiet",
    ]
    downgrade_to(db, "0009")
    with closing(sqlite3.connect(db)) as conn:
        assert conn.execute("SELECT title FROM issues WHERE id = 1").fetchone() == ("WARN x",)


def test_upgrading_from_0010_leaves_the_opening_timestamp_out_of_log_issue_titles(
    tmp_path: Path,
) -> None:
    db = tmp_path / "p.db"
    upgrade_to(db, "0010")
    titles = [
        ("log", "[<ts> INFO x] y"),
        ("log", "[<ts>]"),
        ("log", "[WARN z] already stripped"),
        ("log", "[<ts> <ts>] w"),
        ("observation", "[<ts> INFO x] y"),
    ]
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO sources (id, kind, name, config, created_ms, learning_until_ms) "
            "VALUES (1, 'docker_local', 'local', '{}', 1, 1)"
        )
        for number, (kind, title) in enumerate(titles):
            conn.execute(
                "INSERT INTO issues (source_id, kind, key, title, status, first_seen_ms, "
                "last_seen_ms, count, episode_started_ms, returns) "
                "VALUES (1, ?, ?, ?, 'untriaged', 1, 1, 1, 1, '[]')",
                (kind, f"k{number}", title),
            )
    upgrade_to_head(db, KEY)
    expected = [
        "[INFO x] y",
        "[<ts>]",
        "[WARN z] already stripped",
        "w",
        "[<ts> INFO x] y",
    ]
    with closing(sqlite3.connect(db)) as conn:
        assert [row[0] for row in conn.execute("SELECT title FROM issues ORDER BY id")] == expected
    downgrade_to(db, "0010")
    upgrade_to_head(db, KEY)
    with closing(sqlite3.connect(db)) as conn:
        assert [row[0] for row in conn.execute("SELECT title FROM issues ORDER BY id")] == expected
