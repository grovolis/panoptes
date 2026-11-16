import { Fragment } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import type { Ref } from "../dashboard/dashboard";
import { clock, count, rate, times } from "../format";
import { Link } from "../router";
import {
  Badge,
  Button,
  ErrorAlert,
  messageOf,
  PageHead,
  Panel,
  useAction,
  useTitle,
} from "../ui";

export type Pin = "alert" | "digest" | "ignore";

export type IssueRow = {
  id: number;
  title: string;
  kind: string;
  status: string;
  hard_rule: boolean;
  level: number | null;
  count: number;
  first_seen_ms: number;
  last_seen_ms: number;
  source: Ref;
  stream: Ref | null;
  muted_until_ms: number | null;
  muted: boolean;
  pin: string | null;
  severity: Pin | null;
  stream_pin: Pin | null;
  flapping: boolean;
  during_learning: boolean;
  alert_sent_ms: number | null;
};

// Every key can be null: the hub passes on what the stored verdict holds.
export type Assessment = {
  summary: string | null;
  cause: string | null;
  next_step: string | null;
  by: string | null;
  model: string | null;
  note: string | null;
  at_ms: number | null;
  model_severity: Pin | null;
  base: Pin | null;
};

type Sample = { at_ms: number; slot: string; text: string };
type HourCount = { hour_ms: number; count: number };
type Happening = {
  at_ms: number;
  type: string;
  detail: Record<string, unknown>;
};
type Change = { at_ms: number; kind: string; detail: Record<string, unknown> };

export type IssueDetail = IssueRow & {
  samples: Sample[];
  hours: HourCount[];
  baseline_per_hour: number | null;
  events: Happening[];
  changes: Change[];
  first_logged_ms: number | null;
  last_logged_ms: number | null;
  assessment: Assessment | null;
};

type Shown =
  | { kind: "loading" }
  | { kind: "missing" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; issue: IssueDetail };

export type Tone = "ok" | "att" | "ser" | "neu";

const STATUSES: Record<string, [Tone, string]> = {
  new: ["att", "New"],
  untriaged: ["att", "Untriaged"],
  open: ["att", "Open"],
  worse: ["att", "Worse"],
  returned: ["att", "Returned"],
  resolved: ["ok", "Resolved"],
};

export const LEVELS: Record<number, string> = {
  10: "Debug",
  20: "Info",
  30: "Warning",
  40: "Error",
  50: "Critical",
};

const SEVERITIES: Record<Pin, [Tone, string]> = {
  alert: ["att", "Alert"],
  digest: ["neu", "Digest"],
  ignore: ["neu", "Ignore"],
};

const PINS: [string, string][] = [
  ["", "No pin"],
  ["alert", "Always alert"],
  ["digest", "Always digest"],
  ["ignore", "Ignore"],
];

const MUTES: [string, number | null][] = [
  ["1 hour", 60],
  ["1 day", 1440],
  ["1 week", 10080],
  ["Until I unmute", null],
];

const CHANGES: Record<string, string> = {
  created: "Started as a new container",
  image_changed: "Image changed",
  checkpoint_reset: "Log read again from its last event",
  updated: "Updated",
};

// What the change says of itself: an update names the versions it moved
// between, which are the source's own text and shown as text.
function changeWords(change: Change): string {
  const { from, to } = change.detail;
  if (
    change.kind === "updated" &&
    typeof from === "string" &&
    typeof to === "string" &&
    from !== "" &&
    to !== ""
  ) {
    return `Updated from ${from} to ${to}`;
  }
  return CHANGES[change.kind] ?? change.kind;
}

// Five minutes either side of the newest sample.
const AROUND_MS = 5 * 60_000;

export function statusWord(status: string): [Tone, string] {
  return STATUSES[status] ?? ["neu", status];
}

export function severityWord(severity: Pin): [Tone, string] {
  return SEVERITIES[severity];
}

function pinned(pin: Pin | null): string {
  if (pin === null) return "Pin removed.";
  const label = (PINS.find(([value]) => value === pin) ?? ["", pin])[1];
  return `Pinned to ${label.charAt(0).toLowerCase()}${label.slice(1)}.`;
}

function mutedWord(issue: IssueRow): string {
  return issue.muted_until_ms === null
    ? "Muted until you unmute"
    : `Muted until ${clock(issue.muted_until_ms)}`;
}

function happened(event: Happening): string {
  switch (event.type) {
    case "created":
      return "First seen";
    case "escalated":
      return "Got worse";
    case "resolved":
      return event.detail.by === "owner" ? "Marked resolved" : "Resolved";
    case "returned":
      return "Came back";
    case "flapping":
      return "Keeps coming back";
    case "pinned":
      return typeof event.detail.pin === "string"
        ? `Pinned to ${event.detail.pin}`
        : "Unpinned";
    case "ignored":
      return "Pattern ignored";
    case "muted":
      return typeof event.detail.until_ms !== "number" ||
        event.detail.until_ms >= Number.MAX_SAFE_INTEGER
        ? "Muted until you unmute"
        : `Muted until ${clock(event.detail.until_ms)}`;
    case "unmuted":
      return "Unmuted";
    default: {
      const words = event.type.replace(/_/g, " ");
      return words.charAt(0).toUpperCase() + words.slice(1);
    }
  }
}

// A redaction shows as a muted mark inside the text, never as markup.
export function Redacted(props: { text: string }) {
  const parts = props.text.split("[redacted]");
  return (
    <>
      {parts.map((part, index) => (
        <Fragment key={index}>
          {index > 0 && <span class="redacted">[redacted]</span>}
          {part}
        </Fragment>
      ))}
    </>
  );
}

function Tags(props: { issue: IssueRow }) {
  const { issue } = props;
  const [tone, word] = statusWord(issue.status);
  return (
    <div class="badges">
      <Badge tone={tone}>{word}</Badge>
      {issue.hard_rule && <Badge tone="ser">Serious</Badge>}
      {issue.muted && <Badge tone="neu">{mutedWord(issue)}</Badge>}
      {issue.pin !== null && (
        <Badge tone="neu">{`Pinned to ${issue.pin}`}</Badge>
      )}
      {issue.flapping && <Badge tone="neu">Keeps coming back</Badge>}
      {issue.during_learning && <Badge tone="neu">Seen while learning</Badge>}
      {issue.alert_sent_ms !== null && (
        <Badge tone="neu" plain>
          {`Alert sent ${clock(issue.alert_sent_ms)}`}
        </Badge>
      )}
    </div>
  );
}

// Lines are logged a little before a pass sees them; only a longer gap is worth saying, as
// when the first pass reads a backlog.
const LOGGED_EARLIER_MS = 5 * 60_000;

function Where(props: { issue: IssueDetail }) {
  const { issue } = props;
  const logged = issue.first_logged_ms;
  const first =
    logged !== null && logged < issue.first_seen_ms - LOGGED_EARLIER_MS
      ? `first logged ${clock(logged)}, seen ${times(issue.count)} since`
      : `first seen ${clock(issue.first_seen_ms)}, ${times(issue.count)} since`;
  if (issue.stream === null) {
    return (
      <>
        <b>{issue.source.name}</b> · {first}
      </>
    );
  }
  return (
    <>
      <b>{issue.stream.name}</b> on {issue.source.name} · {first}
    </>
  );
}

function surrounding(issue: IssueDetail): string | null {
  if (issue.stream === null || issue.samples.length === 0) return null;
  const newest = Math.max(...issue.samples.map((s) => s.at_ms));
  const query = new URLSearchParams({
    stream: String(issue.stream.id),
    from: String(newest - AROUND_MS),
    to: String(newest + AROUND_MS),
  });
  return `/logs?${query.toString()}`;
}

function PinSelect(props: {
  label: string;
  value: Pin | null;
  busy?: boolean;
  hint?: string;
  onChange: (pin: Pin | null) => void;
}) {
  const id = useId();
  const hintId = useId();
  return (
    <div class="field pin">
      <label for={id}>{props.label}</label>
      <select
        id={id}
        class="input"
        value={props.value ?? ""}
        aria-disabled={props.busy === true ? "true" : undefined}
        aria-describedby={props.hint === undefined ? undefined : hintId}
        onChange={(event) => {
          // Left enabled so that it keeps the focus; the change is not taken,
          // and the select goes back to the pin as it is.
          if (props.busy === true) {
            event.currentTarget.value = props.value ?? "";
            return;
          }
          const chosen = event.currentTarget.value;
          props.onChange(chosen === "" ? null : (chosen as Pin));
        }}
      >
        {PINS.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </select>
      {props.hint !== undefined && (
        <p id={hintId} class="hint">
          {props.hint}
        </p>
      )}
    </div>
  );
}

function Actions(props: {
  issue: IssueDetail;
  onStart: () => void;
  onDone: (row: IssueRow, text: string) => void;
}) {
  const { issue } = props;
  const action = useAction();
  const [menu, setMenu] = useState<"mute" | "ignore" | null>(null);
  // The first button of the row is always there, as Mute… or Unmute, so the
  // focus can rest on it when the control that had it goes away.
  const first = useRef<HTMLButtonElement>(null);
  const ignoreButton = useRef<HTMLButtonElement>(null);
  const firstChoice = useRef<HTMLDivElement>(null);
  const confirmHeading = useRef<HTMLHeadingElement>(null);
  const settled = useRef(false);
  const menuId = useId();
  const confirmId = useId();
  const headingId = useId();
  const path = `/api/issues/${String(issue.id)}`;
  const logs = surrounding(issue);
  const resolved = issue.status === "resolved";
  const ignorable = issue.kind === "log" && issue.stream !== null && !resolved;

  useEffect(() => {
    if (menu === "mute") {
      firstChoice.current?.querySelector<HTMLElement>("button")?.focus();
    } else if (menu === "ignore") {
      confirmHeading.current?.focus();
    }
  }, [menu]);

  // After an action the button that was pressed may have gone (a menu item,
  // Mute… turned into Unmute, Mark resolved once resolved).
  useEffect(() => {
    if (action.busy || !settled.current) return;
    settled.current = false;
    const active = document.activeElement;
    if (active === null || active === document.body || !active.isConnected) {
      first.current?.focus();
    }
  });

  function close() {
    const trigger = menu === "ignore" ? ignoreButton.current : first.current;
    setMenu(null);
    trigger?.focus();
  }

  function post(what: string, text: (row: IssueRow) => string, body?: unknown) {
    if (menu !== null) close();
    props.onStart();
    settled.current = true;
    void action.run(async () => {
      const row = await api<IssueRow>("POST", `${path}/${what}`, body);
      props.onDone(row, text(row));
    });
  }

  function onKeyDown(event: KeyboardEvent) {
    if (event.key !== "Escape" || menu === null) return;
    event.preventDefault();
    close();
  }

  const muteMenu = menu === "mute" && (
    <div
      id={menuId}
      ref={firstChoice}
      class="menu"
      role="group"
      aria-label="Mute for"
    >
      {MUTES.map(([label, minutes]) => (
        <Button
          key={label}
          onClick={() => {
            post(
              "mute",
              (row) =>
                row.muted_until_ms === null
                  ? "Muted until you unmute."
                  : `Muted until ${clock(row.muted_until_ms)}.`,
              { for_minutes: minutes },
            );
          }}
        >
          {label}
        </Button>
      ))}
    </div>
  );

  const confirm = menu === "ignore" && issue.stream !== null && (
    <div
      id={confirmId}
      class="confirm"
      role="group"
      aria-labelledby={headingId}
    >
      <h3 id={headingId} ref={confirmHeading} tabIndex={-1}>
        Ignore this pattern?
      </h3>
      <p>
        Panoptes stops raising this pattern on {issue.stream.name} and resolves
        this issue. The rule can be removed in{" "}
        <Link href="/ignore-rules">Ignore rules</Link>.
      </p>
      <div class="actions">
        <Button
          primary
          onClick={() => {
            const name = issue.stream?.name ?? "";
            post(
              "ignore",
              () =>
                `This pattern is ignored on ${name} from now on, and the issue is resolved.`,
            );
          }}
        >
          Ignore the pattern
        </Button>
        <Button quiet onClick={close}>
          Cancel
        </Button>
      </div>
    </div>
  );

  return (
    <div class="issue-actions" onKeyDown={onKeyDown}>
      {/* Each menu comes straight after its button, so that it is next in the
          tab order; it takes a line of its own in the row. */}
      <div class="actions">
        {issue.muted ? (
          <button
            ref={first}
            type="button"
            class="btn primary"
            aria-disabled={action.busy ? "true" : undefined}
            onClick={() => {
              if (!action.busy) post("unmute", () => "Unmuted.");
            }}
          >
            Unmute
          </button>
        ) : (
          <button
            ref={first}
            type="button"
            class="btn primary"
            aria-expanded={menu === "mute" ? "true" : "false"}
            aria-controls={menuId}
            aria-disabled={action.busy ? "true" : undefined}
            onClick={() => {
              if (action.busy) return;
              if (menu === "mute") close();
              else setMenu("mute");
            }}
          >
            Mute…
          </button>
        )}
        {muteMenu}
        {ignorable && (
          <button
            ref={ignoreButton}
            type="button"
            class="btn"
            aria-expanded={menu === "ignore" ? "true" : "false"}
            aria-controls={confirmId}
            aria-disabled={action.busy ? "true" : undefined}
            onClick={() => {
              if (action.busy) return;
              if (menu === "ignore") close();
              else setMenu("ignore");
            }}
          >
            Ignore this pattern
          </button>
        )}
        {confirm}
        {!resolved && (
          <Button
            disabled={action.busy}
            onClick={() => {
              post("resolve", () => "Marked resolved.");
            }}
          >
            Mark resolved
          </Button>
        )}
        {logs !== null && (
          <Link href={logs} class="btn quiet">
            Surrounding logs
          </Link>
        )}
        <PinSelect
          label="Pin"
          value={issue.pin as Pin | null}
          busy={action.busy}
          onChange={(pin) => {
            post("pin", () => pinned(pin), { pin });
          }}
        />
      </div>
      <ErrorAlert message={action.error} />
    </div>
  );
}

function when(at: number | null): string {
  return at === null ? "" : ` ${clock(at)}.`;
}

// Who decided the verdict and when, then any note the hub kept with it.
function provenance(verdict: Assessment): string[] {
  const { note } = verdict;
  const lines: string[] = [];
  switch (verdict.by) {
    case "model":
      lines.push(
        `Assessed by ${verdict.model ?? "the model"}${when(verdict.at_ms) || "."}`,
      );
      break;
    case "template":
      lines.push(
        `Written by Panoptes from a fixed template, since the model was not asked.${when(verdict.at_ms)}`,
      );
      break;
    case "rule":
      lines.push(
        note === null ? "Decided by a rule." : `Decided by a rule. ${note}`,
      );
      return lines;
    case "owner":
      lines.push(`Decided by your pin.${when(verdict.at_ms)}`);
      break;
    case "fallback":
      lines.push(note ?? "Triage failed, so this was put in the digest.");
      return lines;
  }
  if (note !== null) lines.push(note);
  return lines;
}

function Terms(props: { verdict: Assessment }) {
  const { summary, cause, next_step: next } = props.verdict;
  return (
    <dl class="body assess">
      {summary !== null && (
        <div>
          <dt>What happened</dt>
          <dd>{summary}</dd>
        </div>
      )}
      {cause !== null && (
        <div>
          <dt>Likely cause</dt>
          <dd>{cause}</dd>
        </div>
      )}
      {next !== null && next.trim() !== "" && (
        <div class="next">
          <dt>Next step</dt>
          <dd>{next}</dd>
        </div>
      )}
    </dl>
  );
}

function AssessmentPanel(props: { issue: IssueDetail }) {
  const { severity, assessment: verdict } = props.issue;
  if (verdict === null) {
    return (
      <Panel title="Assessment">
        <p class="body">
          Not assessed yet. It is assessed when a run uses the model. See{" "}
          <Link href="/settings/model">Settings</Link>.
        </p>
      </Panel>
    );
  }
  const badge = severity === null ? undefined : severityWord(severity);
  const lines = provenance(verdict);
  return (
    <Panel
      title="Assessment"
      aside={badge && <Badge tone={badge[0]}>{badge[1]}</Badge>}
    >
      {severity === null && (
        <p class="notice assess-stale">
          It changed since this assessment, which the next run will make again.
        </p>
      )}
      <Terms verdict={verdict} />
      {lines.length > 0 && (
        <div class="provenance">
          {lines.map((line) => (
            <p key={line}>{line}</p>
          ))}
        </div>
      )}
    </Panel>
  );
}

function Occurrences(props: { issue: IssueDetail }) {
  const { hours, baseline_per_hour: usual, status } = props.issue;
  const counts = hours.map((h) => h.count);
  const largest = Math.max(1, usual ?? 0, ...counts);
  const total = counts.reduce((a, b) => a + b, 0);
  const last = counts[counts.length - 1] ?? 0;
  const first = hours[0];
  const label = `Occurrences per hour over the last 24 hours: ${count(total)} in all, ${count(last)} in the last hour.`;
  // Only the hours that made it worse take colour.
  const hot = (n: number) => status === "worse" && usual !== null && n > usual;
  return (
    <Panel title="Occurrences" aside="last 24 hours">
      <div class="chart">
        <div class="bars" role="img" aria-label={label}>
          {hours.map((h) => (
            <span
              key={h.hour_ms}
              class={hot(h.count) ? "bar hot" : "bar"}
              style={{ height: `${String((h.count / largest) * 100)}%` }}
            />
          ))}
          {usual !== null && (
            <i
              class="baseline"
              style={{ bottom: `${String((usual / largest) * 100)}%` }}
            />
          )}
        </div>
        <div class="axis" aria-hidden="true">
          <span>{first === undefined ? "" : clock(first.hour_ms)}</span>
          <span>now</span>
        </div>
        <p class="legend">
          {usual === null
            ? `${count(last)} in the last hour. No usual rate is known yet.`
            : `${count(last)} in the last hour, against a usual ${rate(usual)}.`}
        </p>
      </div>
    </Panel>
  );
}

function Samples(props: { issue: IssueDetail }) {
  const { samples } = props.issue;
  return (
    <Panel
      title="Samples"
      aside={`redacted · ${count(samples.length)} of ${count(props.issue.count)}`}
    >
      {samples.length === 0 ? (
        <p class="body muted">No samples were kept.</p>
      ) : (
        samples.map((sample, index) => (
          <div key={`${String(sample.at_ms)}-${String(index)}`}>
            <div class="slabel">
              {samples[index - 1]?.slot !== sample.slot && (
                <span>
                  {sample.slot === "first" ? "First seen" : "Most recent"}
                </span>
              )}
              <time dateTime={new Date(sample.at_ms).toISOString()}>
                {clock(sample.at_ms)}
              </time>
            </div>
            <pre class="sample">
              <Redacted text={sample.text} />
            </pre>
          </div>
        ))
      )}
    </Panel>
  );
}

function Details(props: {
  issue: IssueDetail;
  onStart: () => void;
  onPinned: (pin: Pin | null) => void;
}) {
  const { issue } = props;
  const [, word] = statusWord(issue.status);
  const action = useAction();
  return (
    <Panel title="Details">
      <dl class="facts">
        <dt>Status</dt>
        <dd>{word}</dd>
        <dt>Kind</dt>
        <dd>{issue.kind === "log" ? "Log pattern" : "Observation"}</dd>
        {issue.level !== null && (
          <>
            <dt>Level</dt>
            <dd>{LEVELS[issue.level] ?? String(issue.level)}</dd>
          </>
        )}
        <dt>Occurrences</dt>
        <dd>{count(issue.count)}</dd>
        {issue.kind === "log" && (
          <>
            <dt>Usual rate</dt>
            <dd>{rate(issue.baseline_per_hour)}</dd>
          </>
        )}
        {issue.first_logged_ms !== null && (
          <>
            <dt>First logged</dt>
            <dd>{clock(issue.first_logged_ms)}</dd>
          </>
        )}
        {issue.last_logged_ms !== null && (
          <>
            <dt>Last logged</dt>
            <dd>{clock(issue.last_logged_ms)}</dd>
          </>
        )}
        <dt>First seen</dt>
        <dd>{clock(issue.first_seen_ms)}</dd>
        <dt>Last seen</dt>
        <dd>{clock(issue.last_seen_ms)}</dd>
        {issue.stream !== null && (
          <>
            <dt>Stream</dt>
            <dd>
              <Link href={`/logs?stream=${String(issue.stream.id)}`}>
                {issue.stream.name}
              </Link>
            </dd>
          </>
        )}
        <dt>Source</dt>
        <dd>{issue.source.name}</dd>
      </dl>
      {issue.stream !== null && (
        <div class="pin-stream">
          <PinSelect
            label="Stream pin"
            value={issue.stream_pin}
            busy={action.busy}
            hint={`Applies to every issue on ${issue.stream.name}. A pin on the issue beats it.`}
            onChange={(pin) => {
              const stream = issue.stream;
              if (stream === null) return;
              props.onStart();
              void action.run(async () => {
                await api("POST", `/api/streams/${String(stream.id)}/pin`, {
                  pin,
                });
                props.onPinned(pin);
              });
            }}
          />
          <ErrorAlert message={action.error} />
        </div>
      )}
    </Panel>
  );
}

function Changes(props: { changes: Change[] }) {
  return (
    <Panel title="Related changes">
      {props.changes.length === 0 ? (
        <p class="body muted">
          No changes to this stream since a week before it was first seen.
        </p>
      ) : (
        <ul class="changes">
          {props.changes.map((change, index) => (
            <li key={`${String(change.at_ms)}-${String(index)}`}>
              <span>
                <b>{changeWords(change)}</b>{" "}
                <time dateTime={new Date(change.at_ms).toISOString()}>
                  {clock(change.at_ms)}
                </time>
              </span>
              {typeof change.detail.image === "string" && (
                <span class="muted mono">{change.detail.image}</span>
              )}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

// Ochre marks a worsening and indigo an alert Panoptes sent.
const DOTS: Record<string, string> = {
  escalated: " att",
  alert_sent: " acc",
};

function History(props: { events: Happening[] }) {
  return (
    <Panel title="History">
      {props.events.length === 0 ? (
        <p class="body muted">Nothing has happened to this issue yet.</p>
      ) : (
        <ol class="timeline">
          {props.events.map((event, index) => (
            <li key={`${String(event.at_ms)}-${String(index)}`}>
              <span class={`dot${DOTS[event.type] ?? ""}`} aria-hidden="true" />
              <span>
                <span>{happened(event)}</span>
                <time dateTime={new Date(event.at_ms).toISOString()}>
                  {clock(event.at_ms)}
                </time>
              </span>
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

function Crumbs(props: { here?: string }) {
  return (
    <nav class="crumbs" aria-label="Breadcrumb">
      <Link href="/issues">Issues</Link>
      <span aria-hidden="true">/</span>
      {props.here !== undefined && <span class="here">{props.here}</span>}
    </nav>
  );
}

function Loaded(props: {
  issue: IssueDetail;
  onStart: () => void;
  onDone: (row: IssueRow, text: string) => void;
  onStreamPinned: (pin: Pin | null) => void;
  result: string | null;
}) {
  const { issue } = props;
  return (
    <>
      <PageHead title={issue.title} meta={<Where issue={issue} />}>
        <Crumbs here={issue.stream?.name ?? issue.source.name} />
        <Tags issue={issue} />
      </PageHead>
      <div class="issue-head">
        <Actions issue={issue} onStart={props.onStart} onDone={props.onDone} />
        {/* One region, always present, so that each result is announced. */}
        <p
          role="status"
          aria-live="polite"
          class={props.result === null ? "result" : "result notice ok"}
        >
          {props.result}
        </p>
      </div>
      <div class="columns">
        <div class="col">
          <AssessmentPanel issue={issue} />
          {issue.kind === "log" && <Occurrences issue={issue} />}
          <Samples issue={issue} />
        </div>
        <div class="col">
          <Details
            issue={issue}
            onStart={props.onStart}
            onPinned={props.onStreamPinned}
          />
          {issue.stream !== null && <Changes changes={issue.changes} />}
          <History events={issue.events} />
        </div>
      </div>
    </>
  );
}

function Plain(props: { title: string }) {
  useTitle(props.title);
  return null;
}

export function Issue(props: { id: string }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [result, setResult] = useState<string | null>(null);
  const live = useRef(true);

  async function load(quiet = false) {
    if (!quiet) setShown({ kind: "loading" });
    try {
      const issue = await api<IssueDetail>(
        "GET",
        `/api/issues/${encodeURIComponent(props.id)}`,
      );
      if (live.current) setShown({ kind: "shown", issue });
    } catch (caught) {
      if (!live.current || quiet) return;
      if (caught instanceof ApiError && caught.status === 404) {
        setShown({ kind: "missing" });
      } else {
        setShown({ kind: "failed", message: messageOf(caught) });
      }
    }
  }

  useEffect(() => {
    live.current = true;
    setResult(null);
    void load();
    return () => {
      live.current = false;
    };
  }, [props.id]);

  switch (shown.kind) {
    case "loading":
      return (
        <>
          <Plain title="Issue" />
          <Crumbs />
          <p role="status" class="muted">
            Reading the issue
          </p>
        </>
      );
    case "missing":
      return (
        <>
          <PageHead title="No such issue">
            <Crumbs />
          </PageHead>
          <section class="panel">
            <p class="body muted">
              There is no issue at this address.{" "}
              <Link href="/issues">Go to the issues</Link>
            </p>
          </section>
        </>
      );
    case "failed":
      return (
        <>
          <PageHead title="Issue">
            <Crumbs />
          </PageHead>
          <ErrorAlert message={shown.message} />
          <div class="actions">
            <Button
              onClick={() => {
                void load();
              }}
            >
              Try again
            </Button>
          </div>
        </>
      );
    case "shown":
      return (
        <Loaded
          issue={shown.issue}
          result={result}
          onStart={() => {
            setResult(null);
          }}
          onStreamPinned={(pin) => {
            setShown({
              kind: "shown",
              issue: { ...shown.issue, stream_pin: pin },
            });
            setResult(pinned(pin));
            void load(true);
          }}
          onDone={(row, text) => {
            setShown({ kind: "shown", issue: { ...shown.issue, ...row } });
            setResult(text);
            // The history and the counts move with the action.
            void load(true);
          }}
        />
      );
  }
}
