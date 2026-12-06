import { StoryPart } from "./story-part";
import { type ComponentChildren, Fragment } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import type { Ref } from "../dashboard/dashboard";
import { clock, count, rate, times } from "../format";
import { BarsIcon, ClockIcon, CopyIcon, EyeIcon } from "../icons";
import { LearnMore } from "../learning-note";
import {
  afterWords,
  type MaintenanceRef,
  maintenanceHref,
} from "../maintenance";
import { type ModelStatus, ModelLine } from "../model-status";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { issueState, statusWord } from "../states";
import { useToast } from "../toast";
import type { Mark } from "../ui";
import {
  Button,
  CopyButton,
  ErrorAlert,
  Fact,
  messageOf,
  PageHead,
  Panel,
  State,
  useAction,
  useTitle,
} from "../ui";
import {
  Actions,
  pinName,
  pinned,
  PinSelect,
  SUGGESTED_PIN_NOTE,
} from "./actions";
import { type ListAction, outcomeText, runAction } from "./list-actions";

export type Pin = "alert" | "digest" | "ignore";
export type PinOrigin = "owner" | "suggestion";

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
  stream_pin_origin: PinOrigin | null;
  flapping: boolean;
  during_learning: boolean;
  alert_sent_ms: number | null;
  // Written by a model, so shown only as text.
  summary: string | null;
  // The fold the issue would be shown in when there are enough of its kind.
  fold: string | null;
  // The model's name for the underlying problem, shown only as text.
  topic: string | null;
  // How many other issues on the hub share its topic and are not resolved.
  related: number;
  // The group of the Issues page it belongs to by its own state; null once
  // resolved.
  bucket?: string | null;
  // Its last 24 clock hours, oldest first: sightings of a log pattern.
  last_day?: number[];
  // For an observation, whether its condition held in each of those hours.
  present?: boolean[] | null;
  // The model's suggestion when the row can act on it.
  action?: string | null;
  action_reason?: string | null;
  // Sightings an hour before the issue got worse.
  baseline_per_hour?: number | null;
  // The window of maintenance that explained how it began.
  maintenance?: MaintenanceRef | null;
  // Its story, when two or more of the issues that began with it are open and
  // not set aside; the title may be a model's, shown only as text.
  story?: { id: number; shown: number; title: string } | null;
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
  // One the page can act on, else null; never applied by the page.
  action: string | null;
  action_reason: string | null;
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
  source_learning_until_ms: number;
  model?: ModelStatus;
  agent_details?: string | null;
  // The other issues on the hub with its topic, not resolved.
  related_issues?: IssueRow[];
};

type Shown =
  | { kind: "loading" }
  | { kind: "missing" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; issue: IssueDetail };

export const LEVELS: Record<number, string> = {
  10: "Debug",
  20: "Info",
  30: "Warning",
  40: "Error",
  50: "Critical",
};

const SEVERITIES: Record<Pin, string> = {
  alert: "Alert",
  digest: "Digest",
  ignore: "Noise",
};

const CHANGES: Record<string, string> = {
  created: "Started as a new container",
  image_changed: "Image changed",
  checkpoint_reset: "Log read again from its last event",
  updated: "Updated",
};

// The event that put an issue in its status, where the status has one: an
// issue triaged from new to open records none, and a new one's is its first
// sighting, which the line already gives.
const ENTERED: Record<string, string> = {
  worse: "escalated",
  returned: "returned",
  resolved: "resolved",
};

// A history's marks: a worsening, a sighting, and every other finished step.
const HISTORY_MARKS: Record<string, Mark> = {
  escalated: "worse",
  created: "new",
  returned: "new",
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

export function severityWord(severity: Pin): string {
  return SEVERITIES[severity];
}

// A pin as a severity in a sentence; one the hub added later in its own words.
function mutedWord(issue: IssueRow): string {
  return issue.muted_until_ms === null
    ? "Muted until you unmute"
    : `Muted until ${clock(issue.muted_until_ms)}`;
}

// The name the owner gave the token an assistant used, kept with the event,
// since the token itself may since have been deleted.
function grantName(event: Happening): string {
  const { name } = event.detail;
  return typeof name === "string" && name !== "" ? name : "an assistant";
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
        ? `Pinned to ${pinName(event.detail.pin)}`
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
    case "noted":
      return `Noted through ${grantName(event)}`;
    case "acknowledged":
      return `Acknowledged through ${grantName(event)}`;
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

// Lines are logged a little before a pass sees them; only a longer gap is worth saying, as
// when the first pass reads a backlog.
const LOGGED_EARLIER_MS = 5 * 60_000;

// The pill is amber while the issue wants the owner, quiet once it does not,
// and red only where the state mapping says the issue is serious.
function pillClass(mark: Mark): string {
  if (mark === "down") return "pill down";
  return mark === "done" || mark === "quiet" ? "pill done" : "pill";
}

// The line under the title: the state and since when, first seen and how
// often with their icons, then what else is true of the issue.
function Line(props: { issue: IssueDetail }) {
  const { issue } = props;
  const [mark, word] = issueState(issue);
  const entered = ENTERED[issue.status];
  const since = issue.events.find((event) => event.type === entered);
  const logged = issue.first_logged_ms;
  const backlog =
    logged !== null && logged < issue.first_seen_ms - LOGGED_EARLIER_MS
      ? logged
      : null;
  const facts = [
    issue.hard_rule && <Fact>Serious</Fact>,
    typeof issue.topic === "string" && issue.topic !== "" && (
      <Fact>{`Topic: ${issue.topic}`}</Fact>
    ),
    issue.muted && <Fact>{mutedWord(issue)}</Fact>,
    issue.pin !== null && <Fact>{`Pinned to ${pinName(issue.pin)}`}</Fact>,
    issue.flapping && <Fact>Keeps coming back</Fact>,
    issue.alert_sent_ms !== null && (
      <Fact sent>{`Alert sent ${clock(issue.alert_sent_ms)}`}</Fact>
    ),
  ].filter((fact) => fact !== false);
  return (
    <>
      <span class={pillClass(mark)}>
        <i aria-hidden="true" />
        {word}
      </span>
      {since !== undefined && (
        <>
          {" "}
          <span>since {clock(since.at_ms)}</span>
        </>
      )}{" "}
      <span class="meta-item">
        <ClockIcon />
        {backlog === null
          ? `First seen ${clock(issue.first_seen_ms)}`
          : `First logged ${clock(backlog)}`}
      </span>{" "}
      <span class="meta-item">
        <BarsIcon />
        {backlog === null
          ? `${times(issue.count)} since`
          : `seen ${times(issue.count)} since`}
      </span>
      {issue.during_learning && (
        <>
          {" "}
          <span class="meta-item">
            <EyeIcon />
            Seen while learning
          </span>
        </>
      )}
      {facts.map((fact, index) => (
        <Fragment key={index}> {fact}</Fragment>
      ))}
    </>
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
      lines.push(
        note ?? "The assessment failed, so this was put in the digest.",
      );
      return lines;
  }
  if (note !== null) lines.push(note);
  return lines;
}

function Terms(props: { verdict: Assessment }) {
  const { summary, cause, next_step: next } = props.verdict;
  return (
    <dl class="assess">
      {summary !== null && (
        <div>
          <dt>What happened</dt>
          <dd>{summary}</dd>
        </div>
      )}
      {cause !== null && (
        <div>
          <dt>Cause</dt>
          <dd>{cause}</dd>
        </div>
      )}
      {next !== null && next.trim() !== "" && (
        <div class="next">
          <dt>Next step</dt>
          <dd>
            <strong>{next}</strong>
          </dd>
        </div>
      )}
    </dl>
  );
}

const SUGGESTIONS: Record<string, string> = {
  mute_hour: "Mute for an hour",
  mute_day: "Mute for a day",
  mute_week: "Mute for a week",
  ignore_pattern: "Ignore this pattern…",
  pin_ignore: "Set to Noise",
  pin_digest: "Set to Digest only",
  pin_alert: "Set to Always alert",
  resolve: "Resolve",
  fix: "Copy details for your agent",
};

const AGENT_NOTE =
  "Holds this issue's host and container names and sample log lines. It leaves Panoptes only when you paste it somewhere.";

// Off or a dry run sends nothing; a failing provider may still answer.
export function canAssess(model: ModelStatus | undefined): boolean {
  return (
    model === undefined || model.state === "on" || model.state === "failing"
  );
}

export function AssessButton(props: {
  issue: IssueDetail;
  again: boolean;
  onAssessed: (issue: IssueDetail) => void;
  // Set among other controls, as an opened row's are: the button alone, in
  // the class given, with its sentences after it.
  bare?: string;
  // The row's headline, which tells a bare button from every other row's.
  describedBy?: string;
}) {
  const action = useAction();
  const { model } = props.issue;
  const able = canAssess(model);
  const disabled = !able || action.busy;
  function assess() {
    void action.run(async () => {
      const issue = await api<IssueDetail>(
        "POST",
        `/api/issues/${String(props.issue.id)}/assess`,
      );
      props.onAssessed(issue);
    });
  }
  const label = action.busy
    ? "Assessing…"
    : props.again
      ? "Assess again"
      : "Assess now";
  const lines = (
    <>
      {!able && model?.state === "dry_run" && (
        <p class="muted model-line">
          Dry run is on, so Assess now sends nothing to the model. See{" "}
          <Link href="/settings/dry-run">Dry run</Link>.
        </p>
      )}
      {!able && model !== undefined && model.state !== "dry_run" && (
        <ModelLine status={model} />
      )}
      <ErrorAlert message={action.error} />
    </>
  );
  if (props.bare !== undefined) {
    return (
      <>
        <button
          type="button"
          class={props.bare}
          aria-describedby={props.describedBy}
          aria-disabled={disabled ? "true" : undefined}
          onClick={() => {
            if (!disabled) assess();
          }}
        >
          {label}
        </button>
        {lines}
      </>
    );
  }
  return (
    <div class="assess-now">
      <div class="actions">
        <Button disabled={disabled} onClick={assess}>
          {label}
        </Button>
      </div>
      {lines}
    </div>
  );
}

function Suggestion(props: { issue: IssueDetail; verdict: Assessment }) {
  const { action, action_reason: reason } = props.verdict;
  const said = action === null ? undefined : SUGGESTIONS[action];
  if (said === undefined) return null;
  const details = props.issue.agent_details ?? null;
  return (
    <div class="body suggestion">
      <p>
        <strong>{`Suggested: ${said}`}</strong>
        {reason !== null && reason !== "" && <> {reason}</>}
      </p>
      {action === "fix" && details !== null && (
        <>
          <CopyButton text={details} label="Copy details for your agent" />
          <p class="hint">{AGENT_NOTE}</p>
          <textarea
            class="agent-details"
            aria-label="Details for your agent"
            readOnly
            rows={6}
            value={details}
          />
        </>
      )}
    </div>
  );
}

function AssessmentPanel(props: {
  issue: IssueDetail;
  onAssessed: (issue: IssueDetail) => void;
}) {
  const { severity, assessment: verdict } = props.issue;
  const until = props.issue.source_learning_until_ms;
  const button = (
    <AssessButton
      issue={props.issue}
      again={verdict !== null}
      onAssessed={props.onAssessed}
    />
  );
  if (verdict === null && until > Date.now()) {
    return (
      <Panel title="Assessment">
        <p class="body">
          {`Not assessed yet. ${props.issue.source.name} is still learning until ${clock(until)}: what its logs show is recorded but not sent to the model until then. Once learning ends this is assessed, and it alerts only if it gets worse or comes back. `}
          <LearnMore />
        </p>
        {button}
      </Panel>
    );
  }
  if (verdict === null) {
    return (
      <Panel title="Assessment">
        <p class="body">
          Not assessed yet. It is assessed when a run uses the model. See{" "}
          <Link href="/settings/model">Model providers</Link>.
        </p>
        {button}
      </Panel>
    );
  }
  const severityName = severity === null ? undefined : severityWord(severity);
  const [who, ...more] = provenance(verdict);
  return (
    <Panel
      title="Assessment"
      aside={
        severityName === undefined ? undefined : <Fact>{severityName}</Fact>
      }
    >
      {severity === null && (
        <p class="notice assess-stale">
          It changed since this assessment, which the next run will make again.
        </p>
      )}
      <Terms verdict={verdict} />
      <Suggestion issue={props.issue} verdict={verdict} />
      {button}
      {who !== undefined && (
        <div class="provenance byline">
          {[who, ...more].map((line) => (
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
  // Only the hours that made it worse take colour, so that an issue that is
  // not worse leaves the chart grey.
  const hot = (n: number) => status === "worse" && usual !== null && n > usual;
  return (
    <Panel title="Occurrences" aside="the last 24 hours">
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
        <div class="occ-axis" aria-hidden="true">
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

// The index of the newest of the recent samples, which alone says it is the
// most recent.
function newestRecent(samples: Sample[]): number {
  let newest = -1;
  samples.forEach((sample, index) => {
    if (sample.slot === "first") return;
    const best = samples[newest];
    if (best === undefined || sample.at_ms >= best.at_ms) newest = index;
  });
  return newest;
}

// A sample is as many lines as it holds; a final newline ends the last one
// rather than starting another.
export function linesOf(text: string): string[] {
  return text.replace(/\n+$/, "").split("\n");
}

function Samples(props: { issue: IssueDetail }) {
  const { samples, stream, source } = props.issue;
  const newest = newestRecent(samples);
  const why = (sample: Sample, index: number) =>
    sample.slot === "first"
      ? "First seen"
      : index === newest
        ? "Most recent"
        : "Recent";
  const lines = samples.map((sample) => linesOf(sample.text));
  // Numbers run on from one sample to the next, so that a line is found by
  // its number alone.
  const firsts = lines.map((_, index) =>
    lines.slice(0, index).reduce((n, own) => n + own.length, 0),
  );
  const total = lines.reduce((n, own) => n + own.length, 0);
  return (
    <Panel
      title="Samples"
      aside={`redacted on the hub, ${count(samples.length)} of ${count(props.issue.count)} kept`}
    >
      {samples.length === 0 ? (
        <p class="body muted">No samples were kept.</p>
      ) : (
        <div class="code">
          <div class="code-h">
            <span>{stream?.name ?? source.name}</span>
            <CopyButton
              text={lines.flat().join("\n")}
              label="Copy"
              copied={`Copied ${count(total)} sample ${total === 1 ? "line" : "lines"}`}
              icon={<CopyIcon />}
              quiet
            />
          </div>
          <div class="code-body">
            {samples.map((sample, index) => (
              <div
                class="issue-sample"
                key={`${String(sample.at_ms)}-${String(index)}`}
              >
                <p class="when">
                  <time dateTime={new Date(sample.at_ms).toISOString()}>
                    {clock(sample.at_ms)}
                  </time>
                  <span class="why">{why(sample, index)}</span>
                </p>
                <pre class="sample">
                  {(lines[index] ?? []).map((line, at) => (
                    <span class="ln" key={at}>
                      <span class="no" aria-hidden="true">
                        {(firsts[index] ?? 0) + at + 1}
                      </span>
                      <span class="txt">
                        <Redacted text={line} />
                      </span>
                    </span>
                  ))}
                </pre>
              </div>
            ))}
          </div>
        </div>
      )}
    </Panel>
  );
}

function Row(props: { label: string; children: ComponentChildren }) {
  return (
    <div>
      <dt>{props.label}</dt>
      <dd>{props.children}</dd>
    </div>
  );
}

function Details(props: {
  issue: IssueDetail;
  busy: boolean;
  onStart: () => boolean;
  onSettled: () => void;
  onDone: (
    row: IssueRow,
    text: string,
    undo?: () => void,
    reason?: (why: string) => Promise<string>,
  ) => void;
  onStreamPinned: (pin: Pin | null) => void;
}) {
  const { issue } = props;
  const action = useAction();
  const stream = issue.stream;

  function pinIssue(pin: Pin | null) {
    if (!props.onStart()) return;
    void action
      .run(async () => {
        const row = await api<IssueRow>(
          "POST",
          `/api/issues/${String(issue.id)}/pin`,
          { pin },
        );
        props.onDone(row, pinned(pin));
      })
      .then(props.onSettled);
  }

  function pinStream(pin: Pin | null) {
    if (stream === null || !props.onStart()) return;
    void action
      .run(async () => {
        await api("POST", `/api/streams/${String(stream.id)}/pin`, { pin });
        props.onStreamPinned(pin);
      })
      .then(props.onSettled);
  }

  return (
    <Panel title="Details">
      <dl class="facts">
        <Row label="Host">
          <Link href={`/hosts/${String(issue.source.id)}`}>
            {issue.source.name}
          </Link>
        </Row>
        {stream !== null && (
          <Row label="Stream">
            <Link href={`/logs?stream=${String(stream.id)}`}>
              {stream.name}
            </Link>
          </Row>
        )}
        <Row label="Status">{statusWord(issue.status)}</Row>
        <Row label="Kind">
          {issue.kind === "log" ? "Log pattern" : "Observation"}
        </Row>
        {issue.level !== null && (
          <Row label="Level">{LEVELS[issue.level] ?? String(issue.level)}</Row>
        )}
        <Row label="Occurrences">{count(issue.count)}</Row>
        {issue.kind === "log" && (
          <Row label="Usual rate">{rate(issue.baseline_per_hour)}</Row>
        )}
        {issue.first_logged_ms !== null && (
          <Row label="First logged">{clock(issue.first_logged_ms)}</Row>
        )}
        {issue.last_logged_ms !== null && (
          <Row label="Last logged">{clock(issue.last_logged_ms)}</Row>
        )}
        <Row label="First seen">{clock(issue.first_seen_ms)}</Row>
        <Row label="Last seen">{clock(issue.last_seen_ms)}</Row>
      </dl>
      <div class="severity">
        <PinSelect
          label="Severity for this issue"
          value={issue.pin as Pin | null}
          suggested={issue.assessment?.action?.startsWith("pin_") === true}
          busy={props.busy}
          onChange={pinIssue}
        />
        {stream !== null && (
          <PinSelect
            label={`Severity for everything on ${stream.name}`}
            value={issue.stream_pin}
            busy={props.busy}
            hint={
              issue.stream_pin_origin === "suggestion"
                ? `The issue's own choice wins over the stream's. ${SUGGESTED_PIN_NOTE}`
                : "The issue's own choice wins over the stream's."
            }
            onChange={pinStream}
          />
        )}
        <ErrorAlert message={action.error} />
      </div>
    </Panel>
  );
}

// How many related issues the panel lists before linking to the rest.
const RELATED_SHOWN = 5;

// Where the related issues are listed as a set.
export function relatedHref(issue: IssueRow): string {
  const query = new URLSearchParams({
    topic: issue.topic ?? "",
    group: "none",
  });
  return `/issues?${query.toString()}`;
}

// The other issues on the hub the model gave the same topic. Once this one
// is resolved, those still open are offered for resolving too, never done
// without the owner's word.
function Related(props: {
  issue: IssueDetail;
  onResolved: (text: string) => void;
}) {
  const { issue } = props;
  const related = issue.related_issues ?? [];
  const action = useAction();
  if (related.length === 0 || !issue.topic) return null;
  const offer = issue.status === "resolved";
  return (
    <Panel title="Related issues" aside={issue.topic}>
      {offer && (
        <div
          class="related-offer"
          role="group"
          aria-label="Related issues still open"
        >
          <p>
            {related.length === 1
              ? "1 related issue is still open."
              : `${count(related.length)} related issues are still open.`}
          </p>
          <div class="actions">
            <Button
              disabled={action.busy}
              onClick={() => {
                void action.run(async () => {
                  const resolve: ListAction = { kind: "resolve" };
                  const outcome = await runAction(related, resolve);
                  props.onResolved(outcomeText(resolve, outcome));
                });
              }}
            >
              Resolve them too
            </Button>
            <Link href={relatedHref(issue)}>Show them</Link>
          </div>
          <ErrorAlert message={action.error} />
        </div>
      )}
      <ul class="related">
        {related.slice(0, RELATED_SHOWN).map((other) => {
          const [mark, word] = issueState(other);
          return (
            <li key={other.id}>
              {/* The assessment's one line reads better in a narrow column
                  than a masked log line; the title stands in without one. */}
              <Link href={`/issues/${String(other.id)}`}>
                {other.summary ?? <Pattern text={other.title} />}
              </Link>
              <span class="m">
                <State mark={mark}>{word}</State>
                <span>{other.source.name}</span>
                {other.stream !== null && <span>{other.stream.name}</span>}
              </span>
            </li>
          );
        })}
      </ul>
      {issue.related > RELATED_SHOWN && (
        <p class="related-more">
          <Link href={relatedHref(issue)}>Show all {count(issue.related)}</Link>
        </p>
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

function History(props: { events: Happening[] }) {
  return (
    <Panel title="History">
      {props.events.length === 0 ? (
        <p class="body muted">Nothing has happened to this issue yet.</p>
      ) : (
        <ol class="history">
          {props.events.map((event, index) => (
            <li key={`${String(event.at_ms)}-${String(index)}`}>
              <time dateTime={new Date(event.at_ms).toISOString()}>
                {clock(event.at_ms)}
              </time>
              <span
                class={`mark ${HISTORY_MARKS[event.type] ?? "done"}`}
                aria-hidden="true"
              />
              <span class="said">{happened(event)}</span>
              {typeof event.detail.reason === "string" && (
                <q class="why">{event.detail.reason}</q>
              )}
              {event.type === "noted" &&
                typeof event.detail.text === "string" && (
                  <q class="why">{event.detail.text}</q>
                )}
            </li>
          ))}
        </ol>
      )}
    </Panel>
  );
}

// The list this issue was opened from, which the list keeps with the page.
function cameFrom(): string | null {
  const state: unknown = window.history.state;
  if (typeof state !== "object" || state === null || !("from" in state)) {
    return null;
  }
  const { from } = state;
  return typeof from === "string" && /^\/issues(\?|$)/.test(from) ? from : null;
}

function Crumbs(props: { issue?: IssueRow }) {
  const { issue } = props;
  const from = cameFrom();
  return (
    <nav class="crumbs" aria-label="Breadcrumb">
      <Link
        href={from ?? "/issues"}
        onClick={(event) => {
          // Back to the very entry the list left, with its rows and place. A
          // modified click opens the list elsewhere, as any link does.
          if (
            from === null ||
            event.button !== 0 ||
            event.metaKey ||
            event.ctrlKey ||
            event.shiftKey ||
            event.altKey
          ) {
            return;
          }
          event.preventDefault();
          window.history.back();
        }}
      >
        <span aria-hidden="true">←</span>
        Issues
      </Link>
      {issue !== undefined && (
        <>
          <span aria-hidden="true">/</span>
          <Link href={`/hosts/${String(issue.source.id)}`}>
            {issue.source.name}
          </Link>
          {issue.stream !== null && (
            <>
              <span aria-hidden="true">/</span>
              <span class="here">{issue.stream.name}</span>
            </>
          )}
        </>
      )}
    </nav>
  );
}

function Loaded(props: {
  issue: IssueDetail;
  onStart: () => void;
  onDone: (
    row: IssueRow,
    text: string,
    undo?: () => void,
    reason?: (why: string) => Promise<string>,
  ) => void;
  onStreamPinned: (pin: Pin | null) => void;
  onAssessed: (issue: IssueDetail) => void;
  onRelatedResolved: (text: string) => void;
  result: string | null;
}) {
  const { issue } = props;
  // One request at a time across the actions and the severity choices, so
  // that no result is written over another's. The ref answers at once, for
  // a second start within the same event.
  const [busy, setBusy] = useState(false);
  const running = useRef(false);
  function start(): boolean {
    if (running.current) return false;
    running.current = true;
    setBusy(true);
    props.onStart();
    return true;
  }
  function settled() {
    running.current = false;
    setBusy(false);
  }
  return (
    <div class="issue-page">
      <Crumbs issue={issue} />
      <div class="issue-head">
        <PageHead
          title={issue.title}
          heading={<Pattern text={issue.title} />}
          meta={<Line issue={issue} />}
        />
        <Actions
          issue={issue}
          busy={busy}
          onStart={start}
          onSettled={settled}
          onDone={props.onDone}
        />
      </div>
      <StoryPart story={issue.story} class="maint-after" />
      {issue.maintenance != null && (
        <p class="maint-after">
          {`${afterWords(issue.maintenance)}.`}{" "}
          <Link href={maintenanceHref(issue.maintenance.id)}>
            Show its issues
          </Link>
        </p>
      )}
      {/* One region, always present, so that each result is announced. The
          toast shows it, so the region itself is never seen; a refusal is an
          alert of its own and stays visible. */}
      <p role="status" aria-live="polite" class="result sr">
        {props.result}
      </p>
      <div class="issue-cols">
        <div class="issue-main">
          <AssessmentPanel issue={issue} onAssessed={props.onAssessed} />
          {issue.kind === "log" && <Occurrences issue={issue} />}
          <History events={issue.events} />
          <Samples issue={issue} />
        </div>
        <div class="issue-side">
          <Details
            issue={issue}
            busy={busy}
            onStart={start}
            onSettled={settled}
            onDone={props.onDone}
            onStreamPinned={props.onStreamPinned}
          />
          <Related issue={issue} onResolved={props.onRelatedResolved} />
          {issue.stream !== null && <Changes changes={issue.changes} />}
        </div>
      </div>
    </div>
  );
}

function Plain(props: { title: string }) {
  useTitle(props.title);
  return null;
}

export function Issue(props: { id: string }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [result, setResult] = useState<string | null>(null);
  const toast = useToast();
  const live = useRef(true);
  // The issue the page is on now. A request for another, started before the
  // owner moved on, must not write over it.
  const current = useRef(props.id);
  current.current = props.id;
  const id = props.id;
  const here = () => live.current && current.current === id;

  async function load(quiet = false) {
    if (!quiet) setShown({ kind: "loading" });
    try {
      const issue = await api<IssueDetail>(
        "GET",
        `/api/issues/${encodeURIComponent(id)}`,
      );
      if (here()) setShown({ kind: "shown", issue });
    } catch (caught) {
      if (!here() || quiet) return;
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
            Reading the issue.
          </p>
        </>
      );
    case "missing":
      return (
        <>
          <PageHead title="No such issue">
            <Crumbs />
          </PageHead>
          <section class="panel surface">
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
            if (!here()) return;
            setShown({
              kind: "shown",
              issue: {
                ...shown.issue,
                stream_pin: pin,
                stream_pin_origin: pin === null ? null : "owner",
              },
            });
            setResult(pinned(pin));
            // The live region says it, so the toast does not.
            toast(pinned(pin), undefined, { announce: false });
            void load(true);
          }}
          onRelatedResolved={(text) => {
            if (!here()) return;
            setResult(text);
            toast(text, undefined, { announce: false });
            // The panel and its button go once the others are resolved, so the focus
            // goes to the page's heading rather than nowhere.
            void load(true).then(() => {
              const heading =
                document.querySelector<HTMLElement>(".page-head h1");
              heading?.setAttribute("tabindex", "-1");
              heading?.focus();
            });
          }}
          onAssessed={(issue) => {
            if (!here()) return;
            setShown({ kind: "shown", issue });
            setResult("Assessed.");
            toast("Assessed.", undefined, { announce: false });
          }}
          onDone={(row, text, undo, reason) => {
            if (!here()) return;
            setShown({ kind: "shown", issue: { ...shown.issue, ...row } });
            setResult(text);
            toast(text, undo, {
              announce: false,
              ...(reason === undefined ? {} : { reason }),
            });
            // The history and the counts move with the action.
            void load(true);
          }}
        />
      );
  }
}
