"""The tables, as SQLAlchemy Core metadata.

Migrations are written by hand and never import this module, so that each stays a frozen record
of what it did. tests/integration/test_schema.py keeps the two in step.

Rows keyed by `id` use AUTOINCREMENT, so that an id is never given to a second row: ids are shown to
users and passed back to commands.

Every `*_ms` column is milliseconds since the epoch, UTC. A stream's checkpoint is text that only
its source reads, since each kind of source keeps its place in its own way. Deleting a source
removes everything that hangs off it.

The owner's account is one row, and the database refuses a second. A session's id is the hash of
its token, and a grant's tokens are kept as hashes too, so that a copy of the database cannot be
used to sign in or to call the hub. The authenticator's secret and every value in `secrets` are
sealed under the hub's key (see crypto.py), so that a copy of the database alone gives neither
away.
"""

from typing import Any

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    CheckConstraint,
    Column,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)

metadata = MetaData()


def _id() -> Column[int]:
    return Column("id", Integer, primary_key=True)


def _fk(target: str) -> ForeignKey:
    return ForeignKey(target, ondelete="CASCADE")


def _latest_beginning(context: Any) -> int:
    # A row written without an onset began when its episode did, or later if it got worse, as
    # the upgrade to revision 0026 fills it.
    values = context.get_current_parameters()
    started = int(values["episode_started_ms"])
    escalated = values.get("escalated_ms")
    return started if escalated is None else max(started, int(escalated))


sources = Table(
    "sources",
    metadata,
    _id(),
    # `docker_local`, `docker_agent` or `home_assistant`.
    Column("kind", Text, nullable=False),
    Column("name", Text, nullable=False),
    # The owner's own name for where the source is, such as an office; None for none. Hosts are
    # grouped by it and it has no other effect.
    Column("network", Text),
    # Nothing for the local Docker; Home Assistant's `url`, with its token sealed apart in
    # `secrets` as `ha_token.<id>`; an agent's `address`, `port` and `cert`, with its token
    # sealed as `agent_token.<id>`.
    Column("config", JSON, nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=true()),
    Column("created_ms", BigInteger, nullable=False),
    # When a pass first read the source, null until one has: what that read found had been there
    # before Panoptes watched, and is the source's baseline.
    Column("first_read_ms", BigInteger),
    # When the one message telling the owner of that baseline was made, null until then.
    Column("first_look_ms", BigInteger),
    # When a pass first reached the source, and first read its checks, null until one has: a
    # first read lasts until the end of a later pass that read the checks again, so that what is
    # confirmed only on a second look is part of it, or for an hour from first reach at most.
    Column("first_reached_ms", BigInteger),
    Column("first_checked_ms", BigInteger),
    Column("last_ok_ms", BigInteger),
    # When a pass last read its own checks, which one that reaches it may not manage.
    Column("last_checked_ms", BigInteger),
    Column("unreachable_since_ms", BigInteger),
    Column("last_error", Text),
    # What the host last said of itself: Docker's and the kernel's versions and the boot, read
    # each pass so that a change between two passes can be told as maintenance. None until read.
    Column("facts", JSON),
    # Set by a restore: whether the source was on in the file, kept until its secret is typed
    # again and it is turned on by hand. Null for a source made any other way.
    Column("restore_enabled", Boolean),
    sqlite_autoincrement=True,
)

# A container, or for Home Assistant its core, Supervisor, host or one add-on, in the same columns:
# `container_id` holds the log target (`core`, `supervisor`, `host` or `addons/<slug>`), `image` a
# fixed label (`Home Assistant Core`, `Supervisor`, `Home Assistant OS` or the add-on's name),
# `image_id` the version and `log_driver` `journal`; the restart and health columns stay empty.
streams = Table(
    "streams",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id"), nullable=False),
    Column("key", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("container_id", Text, nullable=False),
    Column("image", Text, nullable=False),
    Column("image_id", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("log_driver", Text, nullable=False),
    Column("logs_available", Boolean, nullable=False, server_default=false()),
    Column("ignored", Boolean, nullable=False, server_default=false()),
    Column("status", Text, nullable=False),
    Column("health", Text),
    Column("restart_count", Integer, nullable=False),
    # A list of [ms, count] pairs.
    Column("restart_samples", JSON, nullable=False),
    Column("unhealthy_since_ms", BigInteger),
    # The last stop time seen, for the out-of-memory check.
    Column("finished_ms", BigInteger),
    # When the container last started, by Docker's own clock; it moves for every container of a
    # host when the daemon or the host restarts, which is how those are told from a crash.
    Column("started_ms", BigInteger),
    Column("first_seen_ms", BigInteger, nullable=False),
    Column("last_listed_ms", BigInteger, nullable=False),
    Column("gone", Boolean, nullable=False, server_default=false()),
    Column("last_event_ms", BigInteger),
    Column("last_error", Text),
    # When its logs first failed to read in the failure that `last_error` describes.
    Column("error_since_ms", BigInteger),
    # Where the next read of the stream starts, as its source wrote it.
    Column("checkpoint", Text),
    # The owner's `alert`, `digest` or `ignore` for every issue of the stream.
    Column("pin", Text),
    # `owner`, `suggestion`, or `trial` for one Panoptes set alone and has not yet kept: who set
    # the pin, null exactly when there is none.
    Column("pin_origin", Text),
    # The start of the stream's present burst, and its lines so far, null until its first line
    # after revision 0027; see `bursts`.
    Column("burst_start_ms", BigInteger),
    Column("burst_lines", Integer),
    UniqueConstraint("source_id", "key", name="uq_streams_source_id_key"),
    sqlite_autoincrement=True,
)

stream_hours = Table(
    "stream_hours",
    metadata,
    Column("stream_id", Integer, _fk("streams.id"), primary_key=True),
    Column("hour_ms", BigInteger, primary_key=True),
    Column("events", Integer, nullable=False),
    Column("candidates", Integer, nullable=False),
)

# The hours of a stream that were read whole, whatever they held: a stream not read for an hour
# says nothing of how busy or quiet it was then.
stream_read_hours = Table(
    "stream_read_hours",
    metadata,
    Column("stream_id", Integer, _fk("streams.id"), primary_key=True),
    Column("hour_ms", BigInteger, primary_key=True),
)

stream_changes = Table(
    "stream_changes",
    metadata,
    _id(),
    Column("stream_id", Integer, _fk("streams.id"), nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    # `created` or `image_changed` for a container, `updated` (with `from` and `to` in the
    # detail) for a stream that is not one, `checkpoint_reset`, or `pinned` (with `pin`, `from`
    # and `by`), which is the pin's own record and is told to no one.
    Column("kind", Text, nullable=False),
    Column("detail", JSON, nullable=False),
    Index("ix_stream_changes_stream_id", "stream_id"),
    # The timeline reads them newest first across every stream.
    Index("ix_stream_changes_at_ms", "at_ms"),
    sqlite_autoincrement=True,
)

patterns = Table(
    "patterns",
    metadata,
    Column("stream_id", Integer, _fk("streams.id"), primary_key=True),
    Column("fingerprint", String(32), primary_key=True),
    Column("level", Integer),
    Column("count", Integer, nullable=False),
    Column("first_seen_ms", BigInteger, nullable=False),
    Column("last_seen_ms", BigInteger, nullable=False),
    Column("burst_start_ms", BigInteger),
    Column("burst_lines", Integer),
    # The template lines of the pattern are told by, `<*>` where lines of the stream have shown
    # that a place varies (`pipeline/clusters.py`); null for a row from before revision 0042
    # until its pattern is seen again, and for the overflow row.
    Column("template", Text),
)

issues = Table(
    "issues",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id"), nullable=False),
    Column("stream_id", Integer, _fk("streams.id")),
    # `log` or `observation`.
    Column("kind", Text, nullable=False),
    Column("key", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("level", Integer),
    Column("hard_rule", Boolean, nullable=False, server_default=false()),
    Column("status", Text, nullable=False),
    Column("flapping", Boolean, nullable=False, server_default=false()),
    # Found by its source's first read: there before Panoptes watched.
    Column("baseline", Boolean, nullable=False, server_default=false()),
    Column("first_seen_ms", BigInteger, nullable=False),
    Column("last_seen_ms", BigInteger, nullable=False),
    Column("count", Integer, nullable=False),
    Column("baseline_per_hour", Float),
    Column("episode_started_ms", BigInteger, nullable=False),
    Column("resolved_ms", BigInteger),
    Column("escalated_ms", BigInteger),
    Column("clear_runs", Integer, nullable=False, server_default="0"),
    # A list of times, in ms.
    Column("returns", JSON, nullable=False),
    Column("muted_until_ms", BigInteger),
    Column("pin", Text),
    # `ignore`, `digest` or `alert`: the pins over the verdict's base. Null until a verdict.
    Column("severity", Text),
    # summary, cause, next_step, by, model_severity, note, model, at_ms, and base: the severity
    # before any pin, so that a pin can change without the issue being triaged again.
    Column("verdict", JSON),
    Column("triaged_ms", BigInteger),
    # The model's name for the underlying problem; issues with the same topic, on any source, are
    # related. None where no model has named one, "" where it named none.
    Column("topic", Text),
    # The maintenance window that explained the issue when it began, kept so that the page can
    # say so after the window has ended; the window going leaves the issue as it was.
    Column("maintenance_id", Integer, ForeignKey("maintenance_windows.id", ondelete="SET NULL")),
    # Whether a window held back an alert for the issue, which is then owed if the issue is
    # still there when the window settles.
    Column("maintenance_alert", Boolean, nullable=False, server_default=false()),
    # The quiet hours that held back an alert for the issue, and when they end, kept so that the
    # hold can be let out then; the hours going leaves the issue as it was.
    Column("quiet_hours_id", Integer, ForeignKey("quiet_hours.id", ondelete="SET NULL")),
    Column("quiet_until_ms", BigInteger),
    # When it last began, by the time of a line: what the rule of stories judges it by.
    # The server's 0 is for a row written outside SQLAlchemy, which has none of the hub's writers.
    Column("onset_ms", BigInteger, nullable=False, default=_latest_beginning, server_default="0"),
    Index("ix_issues_source_id_stream_id_key", "source_id", "stream_id", "key"),
    Index("ix_issues_lower_topic", text("lower(topic)")),
    # One issue for each key of a stream, and of a source as a whole, which has no stream.
    Index(
        "ux_issues_stream_kind_key",
        "source_id",
        "stream_id",
        "kind",
        "key",
        unique=True,
        sqlite_where=text("stream_id IS NOT NULL"),
    ),
    Index(
        "ux_issues_source_kind_key",
        "source_id",
        "kind",
        "key",
        unique=True,
        sqlite_where=text("stream_id IS NULL"),
    ),
    Index("ix_issues_status", "status"),
    Index("ix_issues_maintenance_id", "maintenance_id"),
    Index("ix_issues_quiet_hours_id", "quiet_hours_id"),
    Index("ix_issues_stream_id", "stream_id"),
    Index("ix_issues_onset_ms", "onset_ms"),
    sqlite_autoincrement=True,
)

issue_hours = Table(
    "issue_hours",
    metadata,
    Column("issue_id", Integer, _fk("issues.id"), primary_key=True),
    Column("hour_ms", BigInteger, primary_key=True),
    Column("count", Integer, nullable=False),
)

issue_samples = Table(
    "issue_samples",
    metadata,
    _id(),
    Column("issue_id", Integer, _fk("issues.id"), nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    # `first` or `recent`.
    Column("slot", Text, nullable=False),
    Column("text", Text, nullable=False),
    # The redacted lines around the sample, a list of strings; SQL NULL when there are none.
    Column("context", JSON(none_as_null=True)),
    Index("ix_issue_samples_issue_id", "issue_id"),
    sqlite_autoincrement=True,
)

# The episodes of an observation: from the pass that first saw what it observes to the last pass
# that did, `open` while it lasts. An observation's `count` is how many it has had, never how many
# passes saw it. Those that ended more than `store/spells.py`'s `KEEP_MS` ago are dropped.
observation_spells = Table(
    "observation_spells",
    metadata,
    _id(),
    Column("issue_id", Integer, _fk("issues.id"), nullable=False),
    Column("started_ms", BigInteger, nullable=False),
    Column("last_seen_ms", BigInteger, nullable=False),
    Column("open", Boolean, nullable=False),
    Index("ix_observation_spells_issue_id_started_ms", "issue_id", "started_ms"),
    sqlite_autoincrement=True,
)

# The redacted lines of a stream kept around the first line of a log issue that began, one row
# for each of its newest beginnings (`pipeline/windows.py`). `lines` is a list of `[at_ms, text]`,
# `before` and `after` how many come before and after the line it began with; `last_ms` is the
# time of the last, and `open_until_ms`, null once it may take no more, how long later batches may
# add lines after.
issue_windows = Table(
    "issue_windows",
    metadata,
    _id(),
    Column("issue_id", Integer, _fk("issues.id"), nullable=False),
    Column("stream_id", Integer, _fk("streams.id"), nullable=False),
    Column("onset_ms", BigInteger, nullable=False),
    Column("lines", JSON, nullable=False),
    Column("before", Integer, nullable=False),
    Column("after", Integer, nullable=False),
    Column("last_ms", BigInteger, nullable=False),
    Column("open_until_ms", BigInteger),
    Column("created_ms", BigInteger, nullable=False),
    Index("ix_issue_windows_issue_id", "issue_id"),
    Index("ix_issue_windows_stream_id_open_until_ms", "stream_id", "open_until_ms"),
    sqlite_autoincrement=True,
)

issue_events = Table(
    "issue_events",
    metadata,
    _id(),
    Column("issue_id", Integer, _fk("issues.id"), nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    Column("type", Text, nullable=False),
    Column("detail", JSON, nullable=False),
    Index("ix_issue_events_issue_id", "issue_id"),
    # The timeline reads them newest first across every issue.
    Index("ix_issue_events_at_ms", "at_ms"),
    sqlite_autoincrement=True,
)

runs = Table(
    "runs",
    metadata,
    _id(),
    Column("started_ms", BigInteger, nullable=False),
    Column("finished_ms", BigInteger),
    Column("events_read", Integer, nullable=False),
    Column("candidates", Integer, nullable=False),
    Column("patterns", Integer, nullable=False),
    Column("known_or_ignored", Integer, nullable=False),
    Column("new_issues", Integer, nullable=False),
    Column("truncated_streams", Integer, nullable=False),
    Column("error", Text),
    Column("triaged", Integer, nullable=False, server_default="0"),
    Column("model_cost_micro", Integer, nullable=False, server_default="0"),
    Column("digest_items", Integer, nullable=False, server_default="0"),
    Column("alerts", Integer, nullable=False, server_default="0"),
    # Candidate lines, where `known_or_ignored` counts patterns: those an ignore rule took, and
    # those of patterns that raised nothing new. 0 for a run from before revision 0031.
    Column("ignored_events", Integer, nullable=False, server_default="0"),
    Column("known_events", Integer, nullable=False, server_default="0"),
    sqlite_autoincrement=True,
)

# One row for each request to a model. Costs are in millionths of a dollar.
model_calls = Table(
    "model_calls",
    metadata,
    _id(),
    Column("at_ms", BigInteger, nullable=False),
    Column("job", Text, nullable=False),
    Column("preset", Text, nullable=False),
    Column("model", Text, nullable=False),
    Column("run_id", Integer),
    Column("stream_id", Integer, ForeignKey("streams.id", ondelete="SET NULL")),
    Column("outcome", Text, nullable=False),
    Column("input_tokens", Integer, nullable=False),
    Column("output_tokens", Integer, nullable=False),
    Column("cache_read_tokens", Integer, nullable=False),
    Column("cache_write_tokens", Integer, nullable=False),
    Column("cost_micro", Integer, nullable=False),
    Column("cost_source", Text, nullable=False),
    # Kept only while the owner has turned on keeping request bodies.
    Column("request_body", Text),
    Index("ix_model_calls_at_ms", "at_ms"),
    Index("ix_model_calls_stream_id", "stream_id"),
    sqlite_autoincrement=True,
)

# Each spending cap a month has reached, once.
spend_events = Table(
    "spend_events",
    metadata,
    _id(),
    Column("month", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("cap_micro", Integer, nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    Column("spent_micro", Integer, nullable=False),
    UniqueConstraint("month", "kind", "cap_micro", name="uq_spend_events_month_kind_cap_micro"),
    sqlite_autoincrement=True,
)

# The number that stands for a value in what is sent to a model, the same in every request.
placeholders = Table(
    "placeholders",
    metadata,
    Column("kind", Text, primary_key=True),
    Column("value", Text, primary_key=True),
    Column("number", Integer, nullable=False),
    # When a request last hid the value; housekeeping forgets one unused for long enough.
    Column("last_used_ms", BigInteger, nullable=False),
    UniqueConstraint("kind", "number", name="uq_placeholders_kind_number"),
)

# What the model calls of a month cost once housekeeping has pruned them, added to what
# `model_calls` still holds for it. `unpriced` says a pruned call's cost was not known.
spend_months = Table(
    "spend_months",
    metadata,
    Column("month", Text, primary_key=True),
    Column("cost_micro", Integer, nullable=False),
    Column("tokens", Integer, nullable=False),
    Column("calls", Integer, nullable=False),
    Column("unpriced", Boolean, nullable=False),
)

ignore_rules = Table(
    "ignore_rules",
    metadata,
    _id(),
    # `fingerprint`, `stream`, `regex` or `title`. A `title` rule always has a stream and holds
    # the title a log issue of it would be given, which only a restore writes.
    Column("kind", Text, nullable=False),
    Column("stream_id", Integer, _fk("streams.id")),
    Column("value", Text, nullable=False),
    Column("note", Text),
    Column("created_ms", BigInteger, nullable=False),
    # Why a run passed the rule over, as a sentence for the owner.
    Column("problem", Text),
    # Candidate events the rule has ignored, and when a pass last found it ignoring one. Only a
    # rule that existed before the counters has `counted_from_ms`, the moment they began; the
    # others are counted from `created_ms`.
    Column("matches", Integer, nullable=False, server_default="0"),
    Column("last_matched_ms", BigInteger),
    Column("counted_from_ms", BigInteger),
    Index("ix_ignore_rules_stream_id", "stream_id"),
    sqlite_autoincrement=True,
)

# What a restore holds for a stream the source has not listed yet: its pin and its ignore
# rules, as the file wrote them, applied when the stream first appears.
pending_streams = Table(
    "pending_streams",
    metadata,
    Column("source_id", Integer, _fk("sources.id"), primary_key=True),
    Column("key", Text, primary_key=True),
    Column("pin", Text),
    Column("rules", JSON, nullable=False, server_default="[]"),
    # Its quiet hours, as {weekdays, start_minute, minutes} as the store holds them.
    Column("quiet_hours", JSON, nullable=False, server_default="[]"),
    # Its facts, as a list of texts.
    Column("facts", JSON, nullable=False, server_default="[]"),
    # Its routines, as the store's columns of a routine, without its runs.
    Column("routines", JSON, nullable=False, server_default="[]"),
)

settings = Table(
    "settings",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value", JSON, nullable=False),
)

account = Table(
    "account",
    metadata,
    _id(),
    Column("username", Text, nullable=False),
    Column("password_hash", Text, nullable=False),
    Column("totp_secret", Text, nullable=False),
    # The last 30-second step a code was accepted for, so that a code works once.
    Column("totp_last_step", Integer),
    Column("created_ms", BigInteger, nullable=False),
    Column("password_changed_ms", BigInteger, nullable=False),
    # The newest look at the Issues page, and the newest look before the visit it belongs to,
    # which is what "since you last looked" counts from.
    Column("issues_looked_ms", BigInteger),
    Column("issues_looked_before_ms", BigInteger),
    CheckConstraint("id = 1", name="ck_account_single_row"),
)

recovery_codes = Table(
    "recovery_codes",
    metadata,
    _id(),
    Column("code_hash", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("used_ms", BigInteger),
    UniqueConstraint("code_hash", name="uq_recovery_codes_code_hash"),
    sqlite_autoincrement=True,
)

sessions = Table(
    "sessions",
    metadata,
    Column("id", Text, primary_key=True),
    Column("csrf", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("last_seen_ms", BigInteger, nullable=False),
    Column("via", Text, nullable=False, server_default="password"),
    Index("ix_sessions_last_seen_ms", "last_seen_ms"),
)

passkeys = Table(
    "passkeys",
    metadata,
    _id(),
    Column("name", Text, nullable=False),
    Column("credential_id", LargeBinary, nullable=False),
    Column("public_key", LargeBinary, nullable=False),
    Column("sign_count", Integer, nullable=False),
    Column("transports", JSON, nullable=False),
    Column("rp_id", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("last_used_ms", BigInteger),
    UniqueConstraint("credential_id", name="uq_passkeys_credential_id"),
    sqlite_autoincrement=True,
)

sign_in_failures = Table(
    "sign_in_failures",
    metadata,
    Column("address", Text, primary_key=True),
    Column("count", Integer, nullable=False),
    Column("last_failure_ms", BigInteger, nullable=False),
    Column("locked_until_ms", BigInteger, nullable=False),
    Index("ix_sign_in_failures_last_failure_ms", "last_failure_ms"),
)

secrets = Table(
    "secrets",
    metadata,
    Column("name", Text, primary_key=True),
    Column("value", Text, nullable=False),
    Column("updated_ms", BigInteger, nullable=False),
)

# Where notifications go. The address is a secret, sealed in `secrets` as `channel_url.<id>`.
channels = Table(
    "channels",
    metadata,
    _id(),
    Column("name", Text, nullable=False),
    # `email`, `pushover` or `apprise`.
    Column("kind", Text, nullable=False),
    Column("alerts", Boolean, nullable=False),
    Column("digest", Boolean, nullable=False),
    Column("notices", Boolean, nullable=False),
    Column("enabled", Boolean, nullable=False, server_default=true()),
    Column("created_ms", BigInteger, nullable=False),
    # As `sources.restore_enabled`: whether a restored channel was on, until its address is typed.
    Column("restore_enabled", Boolean),
    UniqueConstraint("name", name="uq_channels_name"),
    sqlite_autoincrement=True,
)

# One digest for each period, which ends at a digest time.
digests = Table(
    "digests",
    metadata,
    _id(),
    Column("period_start_ms", BigInteger, nullable=False),
    Column("period_end_ms", BigInteger, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("kind", Text, nullable=False),
    # Why the digest was made without the model: a gate's reason, `provider:<kind>`, `capped`,
    # `invalid_answer` and the like, which `digest.make.reason_sentence` reads for the owner.
    Column("reason", Text),
    Column("summary", JSON),
    Column("items", JSON, nullable=False),
    Column("counts", JSON, nullable=False),
    UniqueConstraint("period_end_ms", name="uq_digests_period_end_ms"),
    sqlite_autoincrement=True,
)

# The notification log. A notification is kept after what it was about is gone.
notifications = Table(
    "notifications",
    metadata,
    _id(),
    # `alert`, `digest`, `notice` or `test`.
    Column("kind", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("title", Text, nullable=False),
    Column("message", JSON, nullable=False),
    # A notice is raised once for each key.
    Column("dedupe_key", Text),
    Column("source_id", Integer, ForeignKey("sources.id", ondelete="SET NULL")),
    Column("stream_id", Integer, ForeignKey("streams.id", ondelete="SET NULL")),
    Column("digest_id", Integer, ForeignKey("digests.id", ondelete="SET NULL")),
    Index(
        "ux_notifications_dedupe_key",
        "dedupe_key",
        unique=True,
        sqlite_where=text("dedupe_key IS NOT NULL"),
    ),
    Index("ix_notifications_kind_created_ms", "kind", "created_ms"),
    Index("ix_notifications_source_id", "source_id"),
    Index("ix_notifications_stream_id", "stream_id"),
    Index("ix_notifications_digest_id", "digest_id"),
    sqlite_autoincrement=True,
)

notification_issues = Table(
    "notification_issues",
    metadata,
    Column("notification_id", Integer, _fk("notifications.id"), primary_key=True),
    Column("issue_id", Integer, _fk("issues.id"), primary_key=True),
    # `sent`, or `cool_down` for an issue covered by the message without being notified.
    Column("role", Text, nullable=False),
    Index("ix_notification_issues_issue_id", "issue_id"),
)

# A notification's sending to one channel.
deliveries = Table(
    "deliveries",
    metadata,
    _id(),
    Column("notification_id", Integer, _fk("notifications.id"), nullable=False),
    Column("channel_id", Integer, ForeignKey("channels.id", ondelete="SET NULL")),
    # `pending`, `sending`, `sent`, `failed` or `logged`.
    Column("status", Text, nullable=False),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("next_attempt_ms", BigInteger),
    # A sender holds a `sending` row until then; past it, the row is due again.
    Column("claimed_until_ms", BigInteger),
    Column("last_attempt_ms", BigInteger),
    Column("sent_ms", BigInteger),
    # A fixed sentence, never the channel's own answer.
    Column("error", Text),
    Index("ix_deliveries_status_next_attempt_ms", "status", "next_attempt_ms"),
    Index("ix_deliveries_notification_id", "notification_id"),
    Index("ix_deliveries_channel_id", "channel_id"),
    sqlite_autoincrement=True,
)

# The issues that are to alert and have not been planned into a message yet.
alert_queue = Table(
    "alert_queue",
    metadata,
    Column("issue_id", Integer, _fk("issues.id"), primary_key=True),
    Column("queued_ms", BigInteger, nullable=False),
    # Since when the hourly cap has held it back.
    Column("held_since_ms", BigInteger),
    # Null for a verdict's alert; for one a watch's sweep queued, its cadence: `again`, `escalate`
    # or `lasts`, which lets it out though its severity is the digest's.
    Column("why", Text),
)

# A stretch in which what the hosts did was expected: the owner's Docker or machine was being
# upgraded or restarted. It is open until `end_ms`, which moves as more is seen, and may not run
# past `limit_ms`; `settled_ms` is set once it has been closed and the issues it explained dealt
# with.
maintenance_windows = Table(
    "maintenance_windows",
    metadata,
    _id(),
    Column("start_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger, nullable=False),
    Column("limit_ms", BigInteger, nullable=False),
    Column("settled_ms", BigInteger),
    # The notice that told the owner of the window; it going leaves the window as it was.
    Column("notification_id", Integer, ForeignKey("notifications.id", ondelete="SET NULL")),
    Index("ix_maintenance_windows_notification_id", "notification_id"),
    sqlite_autoincrement=True,
)

# What a window was opened or kept open by, one row for each fact seen: a version that changed, a
# boot that was new, a container that started again together with the rest.
maintenance_events = Table(
    "maintenance_events",
    metadata,
    _id(),
    Column("window_id", Integer, _fk("maintenance_windows.id"), nullable=False),
    Column("source_id", Integer, _fk("sources.id"), nullable=False),
    Column("stream_id", Integer, _fk("streams.id")),
    Column("kind", Text, nullable=False),
    # When it happened, and when Panoptes saw it, which is later when a host was unreachable.
    Column("at_ms", BigInteger, nullable=False),
    Column("detected_ms", BigInteger, nullable=False),
    # Short facts, never log text, each cut to FACT_CHARS characters when stored.
    Column("detail", JSON, nullable=False, server_default="{}"),
    Index("ix_maintenance_events_window_id", "window_id"),
    Index("ix_maintenance_events_source_id", "source_id"),
    Index("ix_maintenance_events_stream_id", "stream_id"),
    sqlite_autoincrement=True,
)

# A period a source could not be read, from its first failed read to the read that reached it
# again; `end_ms` is null while it lasts, and a source has at most one such period open.
outages = Table(
    "outages",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id"), nullable=False),
    Column("start_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger),
    Index("ix_outages_source_id", "source_id"),
    Index(
        "ux_outages_open",
        "source_id",
        unique=True,
        sqlite_where=text("end_ms IS NULL"),
    ),
    sqlite_autoincrement=True,
)

# What the nightly step offers the owner on the Tuning page: a change to the rules, as one
# proposal they accept or dismiss. A decided row is kept, a dismissed one so that the same
# proposal is not made again for a while and an accepted one so that it can be undone, until the
# store forgets it. A suggestion about a stream, an issue or a source goes with it.
suggestions = Table(
    "suggestions",
    metadata,
    _id(),
    # Which producer made it, such as `mute_noisy_stream`.
    Column("kind", Text, nullable=False),
    # What the proposal is about, so that the same one is told from another; at most one is open
    # for a kind and key.
    Column("dedupe_key", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("why", Text, nullable=False),
    # What accepting it would do, and the facts it rests on, both as the producer wrote them.
    Column("proposal", JSON, nullable=False),
    Column("evidence", JSON, nullable=False),
    # `open`, `accepted`, `dismissed`, `expired`, `superseded`, `lapsed` or, for an assistant's
    # proposal whose acceptance the owner took back, `undone`.
    Column("status", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("decided_ms", BigInteger),
    # What accepting it changed, so that it can be put back; None until accepted.
    Column("applied", JSON(none_as_null=True)),
    # Counts the row's changes of status, so that a decision names the one it saw: an undo from a
    # page that missed a later decision is refused, even one made in the same millisecond.
    Column("revision", Integer, nullable=False, server_default="0"),
    Column("source_id", Integer, _fk("sources.id")),
    Column("stream_id", Integer, _fk("streams.id")),
    Column("issue_id", Integer, _fk("issues.id")),
    # Kept when the rule goes: a suggestion to delete a rule must outlive its own applier deleting
    # it, keeping the acceptance and what undoing it needs, and one whose rule was deleted by hand
    # is left for its applier to refuse.
    Column("rule_id", Integer, ForeignKey("ignore_rules.id", ondelete="SET NULL")),
    # The grant whose assistant proposed it, if one did; kept when the grant goes, without it.
    Column("grant_id", Integer, ForeignKey("grants.id", ondelete="SET NULL")),
    # Who accepted it: `owner`, or `panoptes` for a change it made alone. Null on a row decided
    # before that could happen, which was always the owner's.
    Column("decided_by", Text),
    # A change made alone on trial: until when, and once it has ended when and how (`kept` by the
    # owner, `clean` at its term, `worse` and taken back, `undone` by the owner, or `changed` by
    # the owner's own hand meanwhile). All null for anything that is no trial.
    Column("trial_until_ms", BigInteger),
    Column("trial_ended_ms", BigInteger),
    Column("trial_end", Text),
    Index("ix_suggestions_status_created_ms", "status", "created_ms"),
    Index(
        "ux_suggestions_open_kind_key",
        "kind",
        "dedupe_key",
        unique=True,
        sqlite_where=text("status = 'open'"),
    ),
    Index("ix_suggestions_source_id", "source_id"),
    Index("ix_suggestions_stream_id", "stream_id"),
    Index("ix_suggestions_issue_id", "issue_id"),
    Index("ix_suggestions_rule_id", "rule_id"),
    Index("ix_suggestions_grant_id", "grant_id"),
    sqlite_autoincrement=True,
)

# Recurring hours in which alerts for a source or one of its streams are held back and let out when
# the hours end, such as a nightly job that is loud by design. They are the owner's or are
# suggested, and `origin` says which (`owner`, `suggestion`, or `trial` for hours Panoptes set
# alone and has not yet kept). `weekdays` is a bit set with Monday
# as bit 0; `start_minute` is minutes after midnight in the digest's time zone and the hours last
# `minutes` of elapsed time, which may run past midnight into the next day.
quiet_hours = Table(
    "quiet_hours",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id")),
    Column("stream_id", Integer, _fk("streams.id")),
    Column("weekdays", Integer, nullable=False),
    Column("start_minute", Integer, nullable=False),
    Column("minutes", Integer, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("origin", Text, nullable=False),
    # The beginnings of issues the hours held an alert for, and those of them they resolved
    # early because the problem had stopped; both count from revision 0036.
    Column("held", Integer, nullable=False, server_default="0"),
    Column("stopped", Integer, nullable=False, server_default="0"),
    CheckConstraint("(source_id IS NULL) != (stream_id IS NULL)", name="ck_quiet_hours_one_scope"),
    Index("ix_quiet_hours_source_id", "source_id"),
    Index("ix_quiet_hours_stream_id", "stream_id"),
    sqlite_autoincrement=True,
)

# Short notes about the setup that triage is given with a stream's issues: hub-wide (neither id),
# for a source (`source_id`) or for one stream (both). A stream's fact keeps its source too, so a
# source's own facts and its streams' are found by one column. `origin` is `owner` or
# `suggestion`; `counted_from_ms` starts at `created_ms` and moves when the stream or source can be
# read again, since the time it could not be says nothing about whether a fact is still used.
facts = Table(
    "facts",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id")),
    Column("stream_id", Integer, _fk("streams.id")),
    Column("text", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("origin", Text, nullable=False),
    Column("suggestion_id", Integer, ForeignKey("suggestions.id", ondelete="SET NULL")),
    Column("last_used_ms", BigInteger),
    Column("counted_from_ms", BigInteger, nullable=False),
    # How many requests it has been sent with; 0 for a fact from before revision 0036 until its
    # next.
    Column("uses", Integer, nullable=False, server_default="0"),
    CheckConstraint(
        "stream_id IS NULL OR source_id IS NOT NULL", name="ck_facts_stream_has_source"
    ),
    Index("ix_facts_source_id", "source_id"),
    Index("ix_facts_stream_id", "stream_id"),
    Index("ix_facts_suggestion_id", "suggestion_id"),
    sqlite_autoincrement=True,
)

# The owner's watches: what to hear about beyond what Panoptes would tell by itself, how loud
# (`alert` or `digest`) and how often. A watch matches by value, not by issue, so that a pattern
# housekeeping deleted and later found again is watched as before: `issue` by the issue's unique
# key, `topic_host` by a host and a topic, `topic` by a topic anywhere, `stream` by a stream. Its
# `cadence` is `once`, `back` (every return, flapping or not), `again`, `lasts` or `escalate`, the
# last three with `every_minutes`; `title` is what the owner saw when they made it.
watches = Table(
    "watches",
    metadata,
    _id(),
    Column("scope", Text, nullable=False),
    Column("source_id", Integer, _fk("sources.id")),
    Column("stream_id", Integer, _fk("streams.id")),
    Column("kind", Text),
    Column("key", Text),
    Column("topic", Text),
    Column("title", Text, nullable=False),
    Column("loud", Text, nullable=False),
    Column("cadence", Text, nullable=False),
    Column("every_minutes", Integer),
    Column("through_quiet", Boolean, nullable=False, server_default=false()),
    Column("reason", Text),
    Column("origin", Text, nullable=False),
    Column("from_issue_id", Integer, ForeignKey("issues.id", ondelete="SET NULL")),
    Column("created_ms", BigInteger, nullable=False),
    Column("changed_ms", BigInteger, nullable=False),
    CheckConstraint(
        "(scope = 'issue' AND source_id IS NOT NULL AND kind IS NOT NULL AND key IS NOT NULL"
        " AND topic IS NULL)"
        " OR (scope = 'topic_host' AND source_id IS NOT NULL AND stream_id IS NULL"
        " AND kind IS NULL AND key IS NULL AND topic IS NOT NULL)"
        " OR (scope = 'topic' AND source_id IS NULL AND stream_id IS NULL"
        " AND kind IS NULL AND key IS NULL AND topic IS NOT NULL)"
        " OR (scope = 'stream' AND source_id IS NOT NULL AND stream_id IS NOT NULL"
        " AND kind IS NULL AND key IS NULL AND topic IS NULL)",
        name="ck_watches_scope",
    ),
    CheckConstraint(
        "(every_minutes IS NOT NULL) = (cadence IN ('again', 'lasts', 'escalate'))",
        name="ck_watches_every",
    ),
    Index("ix_watches_source_id", "source_id"),
    Index("ix_watches_stream_id", "stream_id"),
    Index("ix_watches_from_issue_id", "from_issue_id"),
    Index("ix_watches_lower_topic", text("lower(topic)")),
    sqlite_autoincrement=True,
)

# Two or more issues that began together by the rule of `pipeline/stories.py`. `title`, `cause`
# and `related` are a model's words for it, null until written; `resolved_ms` is set once every
# issue whose story it is has resolved, and housekeeping counts from it.
stories = Table(
    "stories",
    metadata,
    _id(),
    Column("began_ms", BigInteger, nullable=False),
    Column("title", Text),
    Column("cause", Text),
    Column("related", Boolean),
    Column("written_ms", BigInteger),
    # How many members shown the words were written for, so that a story that grew is worded again.
    Column("written_members", Integer),
    # How many times words were written, which is never more than twice.
    Column("wordings", Integer, nullable=False, server_default="0"),
    Column("tries", Integer, nullable=False, server_default="0"),
    Column("resolved_ms", BigInteger),
    Column("created_ms", BigInteger, nullable=False),
    Index("ix_stories_resolved_ms", "resolved_ms"),
    sqlite_autoincrement=True,
)

# An issue's place in a story for one onset. An issue's story is the one whose membership has its
# present onset; one that began again since belongs to it no more.
story_members = Table(
    "story_members",
    metadata,
    Column("story_id", Integer, _fk("stories.id"), primary_key=True),
    Column("issue_id", Integer, _fk("issues.id"), primary_key=True),
    Column("onset_ms", BigInteger, primary_key=True),
    # `together`, `names`, `depends`, `late` or, for a drop of the network, `drop`.
    Column("joined_by", Text, nullable=False),
    # The host the members name, for the rule's words; the source going leaves the membership.
    Column("named_source_id", Integer, ForeignKey("sources.id", ondelete="SET NULL")),
    Index("ix_story_members_issue_id", "issue_id"),
    Index("ix_story_members_named_source_id", "named_source_id"),
)

# Several hosts lost in one pass, told as the story `story_id`: from that pass to the one that had
# them all back, `end_ms`, null while one is away. `since_ms` is when they were last read well, from
# which what it set off can begin. Until it settles, alerts of its issues wait.
network_drops = Table(
    "network_drops",
    metadata,
    _id(),
    Column("since_ms", BigInteger, nullable=False),
    Column("start_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger),
    Column("settled_ms", BigInteger),
    Column("story_id", Integer, _fk("stories.id"), nullable=False),
    # The message that told the owner of it; it going leaves the drop as it was.
    Column("notification_id", Integer, ForeignKey("notifications.id", ondelete="SET NULL")),
    Index("ix_network_drops_story_id", "story_id", unique=True),
    Index("ix_network_drops_notification_id", "notification_id"),
    sqlite_autoincrement=True,
)

network_drop_hosts = Table(
    "network_drop_hosts",
    metadata,
    Column("drop_id", Integer, _fk("network_drops.id"), primary_key=True),
    Column("source_id", Integer, _fk("sources.id"), primary_key=True),
    Column("back_ms", BigInteger),
    # Whether what the host said of itself once back shows that it had started again.
    Column("restarted", Boolean, nullable=False, server_default=false()),
    Index("ix_network_drop_hosts_source_id", "source_id"),
)

# A closed burst of a stream's lines, or of one pattern's (`fingerprint` empty for the stream as a
# whole): from a line that came after a gap of `pipeline.bursts.GAP_MS` or more to the last line
# before the next such gap. They are what a routine is found from and judged by.
bursts = Table(
    "bursts",
    metadata,
    _id(),
    Column("stream_id", Integer, _fk("streams.id"), nullable=False),
    Column("fingerprint", Text, nullable=False),
    Column("start_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger, nullable=False),
    Column("lines", Integer, nullable=False),
    Index("ix_bursts_stream_id_fingerprint_start_ms", "stream_id", "fingerprint", "start_ms"),
    Index("ix_bursts_start_ms", "start_ms"),
    sqlite_autoincrement=True,
)

# A stream logging far more than it usually does (`pipeline/spikes.py`): from the hour it was
# first found in (`start_ms`) to the last pass that found it so (`last_ms`), and `end_ms` once a
# pass an hour later found it back under the bar. `lines` is the most one hour of it held, against
# `usual`, the median hour of the week before; `top` the patterns most counted, as a list of
# `{fingerprint, count, times_usual, example}`, the example a redacted line. Shown only.
spikes = Table(
    "spikes",
    metadata,
    _id(),
    Column("stream_id", Integer, _fk("streams.id"), nullable=False),
    Column("start_ms", BigInteger, nullable=False),
    Column("last_ms", BigInteger, nullable=False),
    Column("end_ms", BigInteger),
    Column("lines", Integer, nullable=False),
    Column("usual", Integer, nullable=False),
    Column("times_usual", Integer, nullable=False),
    Column("top", JSON, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Index("ix_spikes_stream_id_start_ms", "stream_id", "start_ms"),
    Index("ix_spikes_start_ms", "start_ms"),
    Index("ux_spikes_open", "stream_id", unique=True, sqlite_where=text("end_ms IS NULL")),
    sqlite_autoincrement=True,
)

# One host depending on another (`source_id` on `on_source_id`), as the owner said or accepted:
# what lets a story join issues on hosts whose logs never name each other, and tells the story's
# cause. `origin` is `owner` or `suggestion`, and `suggestion_id` the suggestion accepted.
dependencies = Table(
    "dependencies",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id"), nullable=False),
    Column("on_source_id", Integer, _fk("sources.id"), nullable=False),
    Column("origin", Text, nullable=False),
    Column("suggestion_id", Integer, ForeignKey("suggestions.id", ondelete="SET NULL")),
    Column("created_ms", BigInteger, nullable=False),
    CheckConstraint("source_id != on_source_id", name="ck_dependencies_two_hosts"),
    Index("ux_dependencies_pair", "source_id", "on_source_id", unique=True),
    Index("ix_dependencies_on_source_id", "on_source_id"),
    Index("ix_dependencies_suggestion_id", "suggestion_id"),
    sqlite_autoincrement=True,
)

# A job that logs on a schedule, watched once the owner accepted it. Slots fall at `phase_minute`
# minutes after midnight by the clock `frame` names (the digest's time zone or UTC), and every
# `period_minutes` after that within the day when the period is under a day, on the days
# `weekdays` holds (a bit set with Monday as bit 0); a weekly routine has a period of 10080 and
# one day. `fingerprint` is empty for a routine of the stream as a whole. `on_miss` is `digest`
# or `alert`, `origin` `suggestion` or `owner`; `judged_ms` is the end of the latest slot the
# pass has judged.
routines = Table(
    "routines",
    metadata,
    _id(),
    Column("source_id", Integer, _fk("sources.id"), nullable=False),
    Column("stream_id", Integer, _fk("streams.id"), nullable=False),
    Column("fingerprint", Text, nullable=False),
    Column("members", JSON, nullable=False),
    Column("name", Text, nullable=False),
    Column("period_minutes", Integer, nullable=False),
    Column("weekdays", Integer, nullable=False),
    Column("phase_minute", Integer, nullable=False),
    Column("tolerance_minutes", Integer, nullable=False),
    # `local`, `utc` or `either`, as `pipeline.routines` says.
    Column("frame", Text, nullable=False, server_default="local"),
    Column("learned_offset_minutes", Integer),
    Column("usual_minutes", Integer, nullable=False),
    Column("long_minutes", Integer, nullable=False),
    Column("on_miss", Text, nullable=False),
    Column("origin", Text, nullable=False),
    Column("suggestion_id", Integer, ForeignKey("suggestions.id", ondelete="SET NULL")),
    Column("created_ms", BigInteger, nullable=False),
    Column("judged_ms", BigInteger),
    UniqueConstraint("stream_id", "fingerprint", name="uq_routines_stream_id_fingerprint"),
    Index("ix_routines_source_id", "source_id"),
    Index("ix_routines_suggestion_id", "suggestion_id"),
    sqlite_autoincrement=True,
)

# Each judged slot of a routine: `slot_ms` the expected start, the run that filled it if any, and
# `ok`, `late`, `missed`, `unknown` or `running`.
routine_runs = Table(
    "routine_runs",
    metadata,
    Column("routine_id", Integer, _fk("routines.id"), primary_key=True),
    Column("slot_ms", BigInteger, primary_key=True),
    Column("start_ms", BigInteger),
    Column("end_ms", BigInteger),
    Column("state", Text, nullable=False),
)

# What a program may do through `/mcp`: an owner-made token (`kind` `token`) or, later, a client the
# owner allowed by OAuth (`oauth`, with its `client_id`). `scopes` is a sorted list of the words in
# `auth.grants.Scope`, `privacy` is `standard` or `strict`, and `audience` the listener the grant
# was made for, `lan` or `public`. A revoked grant keeps its row, so that its name still says who
# noted or proposed something; `idle_expires_ms` is null for a grant that does not lapse unused.
grants = Table(
    "grants",
    metadata,
    _id(),
    Column("kind", Text, nullable=False),
    Column("client_id", Text),
    Column("name", Text, nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("privacy", Text, nullable=False),
    Column("audience", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("last_used_ms", BigInteger),
    Column("last_address", Text),
    Column("expires_ms", BigInteger, nullable=False),
    Column("idle_expires_ms", BigInteger),
    Column("revoked_ms", BigInteger),
    sqlite_autoincrement=True,
)

# A grant's tokens, by the hash of each, as a session's id is: `type` is `owner`, `access` or
# `refresh`; refresh tokens of one line of rotation share a `family`, and a spent one is kept with
# `spent_ms` until its family ends, so that presenting it again is recognised.
grant_tokens = Table(
    "grant_tokens",
    metadata,
    Column("hash", Text, primary_key=True),
    Column("grant_id", Integer, _fk("grants.id"), nullable=False),
    Column("type", Text, nullable=False),
    Column("family", Text),
    Column("expires_ms", BigInteger, nullable=False),
    Column("spent_ms", BigInteger),
    Index("ix_grant_tokens_grant_id", "grant_id"),
)

# What programs did through `/mcp` and what they were refused, for the Access page. Never free
# text: `tool` and `target` (such as `issue:42`) name things, `outcome` is `ok` or `refused`, and
# `error_code` one of the stable codes a refusal carries. A row outlives its grant, without it.
mcp_audit = Table(
    "mcp_audit",
    metadata,
    _id(),
    Column("grant_id", Integer, ForeignKey("grants.id", ondelete="SET NULL")),
    Column("tool", Text, nullable=False),
    Column("target", Text),
    Column("result_bytes", Integer),
    Column("outcome", Text, nullable=False),
    Column("error_code", Text),
    Column("at_ms", BigInteger, nullable=False),
    Index("ix_mcp_audit_grant_id_at_ms", "grant_id", "at_ms"),
    Index("ix_mcp_audit_at_ms", "at_ms"),
    sqlite_autoincrement=True,
)

# Each proposal an assistant made through `/mcp`, kept apart from the suggestion it made: the caps
# on proposals count these, so that a proposal decided, undone or forgotten still counts for the
# day it was made. Rows are only added, and pruned once far older than any cap counts back.
proposal_submissions = Table(
    "proposal_submissions",
    metadata,
    _id(),
    Column("grant_id", Integer, ForeignKey("grants.id", ondelete="SET NULL")),
    Column("kind", Text, nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    Index("ix_proposal_submissions_at_ms", "at_ms"),
    Index("ix_proposal_submissions_grant_id", "grant_id"),
    sqlite_autoincrement=True,
)

# The OAuth clients the owner makes, by their `client_id`, which is public: `kind` is `connector`
# for one the owner makes in Settings, Access, with fixed `redirect_uris`. The clients the hub
# knows by the address of their metadata document are in `oauth/clients.py`, not here, so that
# no row can widen what a client may do; `document` and `registered` are kept for rows that only
# note a client's use, and for clients that register themselves, once the owner allows it.
oauth_clients = Table(
    "oauth_clients",
    metadata,
    Column("client_id", Text, primary_key=True),
    Column("kind", Text, nullable=False),
    Column("name", Text, nullable=False),
    Column("redirect_uris", JSON, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("last_used_ms", BigInteger),
)

# Authorisation codes, by the hash of each, bound to what the owner allowed: the client, the exact
# redirect, the PKCE challenge, the resource and listener, the scopes and the privacy level. A code
# is used once, within a minute; a used one keeps `consumed_ms` and the grant it made for a day, so
# that a replay is recognised and that grant ended. `client_id` is not a foreign key, since a client
# known by its document has no row.
oauth_codes = Table(
    "oauth_codes",
    metadata,
    Column("hash", Text, primary_key=True),
    Column("client_id", Text, nullable=False),
    Column("redirect_uri", Text, nullable=False),
    Column("challenge", Text, nullable=False),
    Column("resource", Text, nullable=False),
    # The listener the owner allowed it on, `lan` or `public`: the resource alone does not tell
    # them apart where both are published under one address.
    Column("listener", Text, nullable=False),
    Column("scopes", JSON, nullable=False),
    Column("privacy", Text, nullable=False),
    Column("grant_id", Integer, ForeignKey("grants.id", ondelete="SET NULL")),
    Column("created_ms", BigInteger, nullable=False),
    Column("expires_ms", BigInteger, nullable=False),
    Column("consumed_ms", BigInteger),
    Index("ix_oauth_codes_client_id", "client_id"),
    Index("ix_oauth_codes_expires_ms", "expires_ms"),
    Index("ix_oauth_codes_grant_id", "grant_id"),
)

# The weekly sample of what a model judged noise, drawn so that the owner can say whether each
# silence was right: an alert they quieten is counted already, a problem never told of is not.
# `week` is the ISO date of the Monday it was drawn in, in the digest's time zone. A check goes
# with its issue, as everything of a source does. `told_ms` is when a digest carried it; `answer`
# is `right` or `missed`.
spot_checks = Table(
    "spot_checks",
    metadata,
    _id(),
    Column("week", Text, nullable=False),
    Column("issue_id", Integer, _fk("issues.id"), nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("told_ms", BigInteger),
    Column("answer", Text),
    Column("answered_ms", BigInteger),
    Index("ix_spot_checks_week", "week"),
    Index("ix_spot_checks_issue_id", "issue_id"),
    sqlite_autoincrement=True,
)

# A short conversation the owner had with the model about one issue, one story, or the issues of
# one source that share a topic (`source_id` with `topic_key`, the topic in lower case). Exactly
# one of the three is set. One open thread for each; Start again closes it (`closed_ms`) and keeps
# it, read-only.
conversations = Table(
    "conversations",
    metadata,
    _id(),
    Column("issue_id", Integer, _fk("issues.id")),
    Column("story_id", Integer, _fk("stories.id")),
    Column("source_id", Integer, _fk("sources.id")),
    Column("topic_key", Text),
    # The issues it was started about, as sent: a list of ids.
    Column("member_ids", JSON, nullable=False),
    # The data section as it was sent, redacted, and hidden under Strict.
    Column("data", Text, nullable=False),
    # `standard` or `strict`, as it was when the thread began.
    Column("privacy", Text, nullable=False),
    # Under Strict, each placeholder the data handed out, token to [kind, value], so that a reply
    # naming one reads as it was meant.
    Column("hidden", JSON, nullable=False),
    Column("model", Text, nullable=False),
    Column("created_ms", BigInteger, nullable=False),
    Column("updated_ms", BigInteger, nullable=False),
    Column("closed_ms", BigInteger),
    # The owner's questions asked, and what the model calls of the thread cost.
    Column("turns_used", Integer, nullable=False, server_default="0"),
    Column("cost_micro", Integer, nullable=False, server_default="0"),
    CheckConstraint(
        "(issue_id IS NOT NULL) + (story_id IS NOT NULL) + (source_id IS NOT NULL) = 1"
        " AND (source_id IS NULL) = (topic_key IS NULL)",
        name="ck_conversations_one_subject",
    ),
    Index("ix_conversations_issue_id", "issue_id"),
    Index("ix_conversations_story_id", "story_id"),
    Index("ix_conversations_source_topic", "source_id", "topic_key"),
    sqlite_autoincrement=True,
)

conversation_turns = Table(
    "conversation_turns",
    metadata,
    _id(),
    Column("conversation_id", Integer, _fk("conversations.id"), nullable=False),
    # `owner`, `model` or `context`.
    Column("role", Text, nullable=False),
    # Redacted; a model's with Strict's placeholders put back.
    Column("text", Text, nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    # The model call that answered, for a model's turn; the call's row may be pruned first.
    Column("call_id", Integer),
    # What a model's turn offered the owner, as parsed and checked, and what became of it:
    # `open`, `accepted`, `declined` or `stale`.
    Column("offer", JSON(none_as_null=True)),
    Column("offer_state", Text),
    Column("decided_ms", BigInteger),
    Index("ix_conversation_turns_conversation_id", "conversation_id"),
    sqlite_autoincrement=True,
)

# What the owner says fixed an issue, one for each resolution of theirs, kept for as long as the
# issue's row where the resolution's own event is pruned. `returned_ms` is when a pass found the
# issue again after that resolution, null while none has.
fixes = Table(
    "fixes",
    metadata,
    _id(),
    Column("issue_id", Integer, _fk("issues.id"), nullable=False),
    Column("resolved_ms", BigInteger, nullable=False),
    Column("at_ms", BigInteger, nullable=False),
    Column("text", Text, nullable=False),
    Column("returned_ms", BigInteger),
    UniqueConstraint("issue_id", "resolved_ms", name="uq_fixes_issue_id_resolved_ms"),
    sqlite_autoincrement=True,
)
