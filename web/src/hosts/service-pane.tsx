import { useRef, useState } from "preact/hooks";

import { api } from "../api";
import { type BarMark, Bars, Strip } from "../charts";
import { clock, count, dateOf, midnight, plural } from "../format";
import { PinQuestion, quieter } from "../issues/evidence";
import { useMedia } from "../media";
import { Pane } from "../pane";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { amendToast, useToast } from "../toast";
import { SelectField } from "../fields";
import { ContainerIcon } from "../icons";
import { Chip, ErrorAlert, type Kind, messageOf, State } from "../ui";
import { PartsWaiting, Together, useLanded } from "../together";
import {
  lastDay,
  spansOf,
  type Sum,
  troubleCells,
  troubleWords,
  type Update,
} from "./cells";
import { OpenCount, Part, Rate, StateChip } from "./frame";
import { weekTime } from "./model";
import { type Read, useRead } from "./reads";
import { cadence, line } from "./routines";
import { useRoutines } from "./routines-panel";
import type { HostReach, HoursBody, Pin, PinOrigin, StreamView } from "./views";

const H = 3_600_000;
// How many open issues the pane lists before it leaves the rest to Issues.
const ISSUES = 6;

export type ServiceContext = {
  host: { id: number; name: string };
  hostHref: string;
  state: { kind: Kind; word: string } | { kind: null; word: string };
  // Its lines an hour; null where it is not being read.
  rate: number | null;
  reach: Read<HostReach | undefined>;
  // Its trouble in each of the last 24 hours; null until it is read.
  trouble: Read<Sum[] | undefined>;
  // What was updated in it, each with its time and words.
  updates: Update[];
  now: number;
  // Changes when the page reads again.
  refresh: unknown;
  issuesHref: string;
  onClose: () => void;
  onPinned: () => void;
};

type OpenIssue = {
  id: number;
  title: string;
  // Written by a model: shown only as text.
  topic: string | null;
  hard_rule: boolean;
  first_seen_ms: number;
  bucket?: string | null;
};

const BUCKETS: Record<string, [Kind, string]> = {
  needs: ["needs", "Needs you"],
  live: ["ongoing", "Ongoing"],
  wait: ["ongoing", "Ongoing"],
  stopped: ["quiet", "Gone quiet"],
  aside: ["aside", "Set aside"],
};

function issueState(issue: OpenIssue): [Kind, string] {
  if (issue.bucket === "needs" && issue.hard_rule)
    return ["serious", "Serious"];
  return BUCKETS[issue.bucket ?? ""] ?? ["ongoing", "Open"];
}

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function hourWords(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

// When the service last wrote a line: the time alone today, with its day
// this week and its date before.
function lastLine(ms: number | null, now: number): string {
  if (ms === null) return " No line yet.";
  const said = weekTime(ms, now);
  return ms >= midnight(now) ? ` Last line at ${said}.` : ` Last line ${said}.`;
}

function Volume(props: { stream: StreamView; context: ServiceContext }) {
  const { stream, context } = props;
  const { now } = context;
  const hours = useRead<HoursBody>(
    `/api/sources/${String(context.host.id)}/hours?hours=24`,
    context.refresh,
  );
  useLanded(hours.body !== null || hours.failed);
  const narrow = useMedia("(max-width: 820px)");
  const values = lastDay(hours.body ?? undefined, stream.id);
  const first = now - (now % H) - 23 * H;
  const marks: BarMark[] = context.updates
    .filter((u) => u.at_ms >= first)
    .map((u) => ({
      at: Math.floor((u.at_ms - first) / H),
      words: `${u.words}, ${hourWords(u.at_ms)}`,
    }));
  return (
    <Part title="Lines read, last 24 hours">
      {values === null ? (
        <p class="hs-note">
          {hours.failed || hours.body !== null
            ? "Its lines by the hour could not be read."
            : "Reading the last 24 hours."}
        </p>
      ) : (
        <Bars
          values={values}
          // Drawn at the pane's width, so that the ticks keep their size.
          width={narrow ? 320 : 406}
          height={narrow ? 100 : 110}
          marks={marks}
          ticks={[0, 6, 12, 18, 23].map((at) => ({
            at,
            words: at === 23 ? "now" : hourWords(first + at * H),
          }))}
          label={`${plural(
            values.reduce((sum, n) => sum + n, 0),
            "line",
          )} read in the last 24 hours`}
        />
      )}
      <p class="hs-note">
        {`About ${count(stream.events_per_hour)} an hour.${lastLine(stream.last_event_ms, now)}`}
      </p>
    </Part>
  );
}

function Trouble(props: { context: ServiceContext }) {
  const { context } = props;
  const { now, trouble } = context;
  useLanded(trouble.body !== null || trouble.failed);
  if (trouble.failed) {
    return (
      <Part title="Trouble, last 24 hours">
        <p class="hs-note">The last 24 hours could not be read.</p>
      </Part>
    );
  }
  const cells = troubleCells({
    period: "24h",
    spans: spansOf("24h", now),
    now,
    sums: trouble.body ?? undefined,
    reach: context.reach.body ?? undefined,
    updates: context.updates,
    href: context.issuesHref,
  });
  return (
    <Part title="Trouble, last 24 hours">
      <Strip oneStop cells={cells} label={`${troubleWords(cells, "24h")}.`} />
    </Part>
  );
}

function Issues(props: { stream: StreamView; context: ServiceContext }) {
  const { context } = props;
  const read = useRead<{ issues: OpenIssue[]; total: number }>(
    `/api/issues/table?stream_id=${String(props.stream.id)}&status=open&limit=${String(ISSUES)}`,
    context.refresh,
  );
  const body = read.body;
  useLanded(body !== null || read.failed);
  return (
    <Part title="Open issues" list>
      {read.failed && <p class="hs-note">Its open issues could not be read.</p>}
      {body !== null &&
        (body.issues.length === 0 ? (
          <p class="hs-note">None.</p>
        ) : (
          <ul class="hs-issues">
            {body.issues.map((issue) => {
              const [kind, word] = issueState(issue);
              return (
                <li
                  key={issue.id}
                  class={
                    kind === "serious" || kind === "needs" ? kind : undefined
                  }
                >
                  <State kind={kind} />
                  <div>
                    <Link href={`/issues/${String(issue.id)}`}>
                      {issue.topic !== null && issue.topic !== "" ? (
                        issue.topic
                      ) : (
                        <Pattern text={issue.title} />
                      )}
                    </Link>
                    <p>{`Since ${clock(issue.first_seen_ms, context.now)}`}</p>
                  </div>
                  <Chip
                    tone={
                      kind === "serious"
                        ? "red"
                        : kind === "needs"
                          ? "amber"
                          : undefined
                    }
                  >
                    {word}
                  </Chip>
                </li>
              );
            })}
          </ul>
        ))}
      {body !== null && body.total > body.issues.length && (
        <p class="hs-note">
          <Link href={context.issuesHref}>
            {`All ${count(body.total)} in Issues`}
          </Link>
        </p>
      )}
    </Part>
  );
}

type RoutinePattern = {
  issue_id: number;
  // A pattern of the service's lines: shown only as text.
  template: string;
  count: number;
  last_seen_ms: number;
};

type RoutineLines = {
  kinds: number;
  lines: number;
  since_ms: number | null;
  top: RoutinePattern[];
};

// What the service writes that asks nothing of the owner: a reassurance, not
// a list to work through, so it carries no state and nothing to act on, and
// a service that has none has no such section.
function RoutineActivity(props: {
  stream: StreamView;
  context: ServiceContext;
}) {
  const { stream, context } = props;
  const read = useRead<RoutineLines>(
    `/api/streams/${String(stream.id)}/routine-lines`,
    context.refresh,
  );
  const body = read.body;
  useLanded(body !== null || read.failed);
  if (read.failed) {
    return (
      <Part title="Routine activity">
        <p class="hs-note">Its routine lines could not be read.</p>
      </Part>
    );
  }
  if (body === null || body.kinds === 0) return null;
  const rest = body.kinds - body.top.length;
  const since =
    body.since_ms === null
      ? ""
      : ` since ${dateOf(body.since_ms, context.now)}`;
  return (
    <Part title="Routine activity">
      <p>
        {`${plural(body.kinds, "kind")} of routine line, ${plural(body.lines, "line")}${since}.`}
      </p>
      {body.top.length > 0 && (
        <ul class="hs-issues hs-usual">
          {body.top.map((row) => (
            <li key={row.issue_id}>
              <div>
                <Link href={`/issues/${String(row.issue_id)}`}>
                  <Pattern text={row.template} />
                </Link>
                <p>{`Last seen ${clock(row.last_seen_ms, context.now)}`}</p>
              </div>
              <span class="hs-many">{plural(row.count, "line")}</span>
            </li>
          ))}
        </ul>
      )}
      {rest > 0 && (
        <p class="hs-note">
          {body.top.length > 0
            ? `And ${plural(rest, "more kind")}, counted only.`
            : "Panoptes keeps the text of a line only once it became an issue."}
        </p>
      )}
    </Part>
  );
}

// The routine learned for this service, or one offered for it; nothing
// where there is neither.
function Routine(props: { stream: StreamView; context: ServiceContext }) {
  const { context } = props;
  const [shown] = useRoutines(context.host.id, context.now, context.refresh);
  useLanded(shown.kind !== "loading");
  if (shown.kind !== "shown") return null;
  const own = shown.body.routines.filter(
    (r) => r.stream.id === props.stream.id,
  );
  const offered = shown.body.offered.filter(
    (r) => r.stream.id === props.stream.id,
  );
  if (own.length === 0 && offered.length === 0) return null;
  return (
    <Part title="Its routine">
      {own.map((routine) => (
        <p key={routine.id}>
          <b>
            {routine.name}, {cadence(routine.schedule)}.
          </b>{" "}
          {`${line(routine, context.now)}. `}
          <Link href={context.hostHref}>Change what a missed run does</Link>
        </p>
      ))}
      {offered.map((routine) => (
        <p key={`offered-${String(routine.suggestion_id)}`}>
          <b>
            {routine.name}, {cadence(routine.schedule)}.
          </b>{" "}
          Offered in <Link href="/tuning">Tuning</Link>, not yet accepted.
        </p>
      ))}
    </Part>
  );
}

type Fact = {
  id: number;
  scope: "hub" | "source" | "stream";
  source_id: number | null;
  stream_id: number | null;
  text: string;
};

type Rule = {
  id: number;
  kind: string;
  value: string;
  stream: { id: number; name: string } | null;
  note: string | null;
};

type QuietHours = {
  id: number;
  scope: "source" | "stream";
  source_id: number;
  stream_id: number | null;
  weekdays: number;
  start_minute: number;
  minutes: number;
};

// Monday first, as the hub counts the days of quiet hours.
const WEEKDAYS = [
  "Mondays",
  "Tuesdays",
  "Wednesdays",
  "Thursdays",
  "Fridays",
  "Saturdays",
  "Sundays",
];
const EVERY_DAY = 0b1111111;

function minuteWords(minute: number): string {
  const day = minute % 1440;
  return `${two(Math.floor(day / 60))}:${two(day % 60)}`;
}

function quietWords(hours: QuietHours): string {
  const named = WEEKDAYS.filter((_, bit) => (hours.weekdays >> bit) & 1);
  const last = named.pop() ?? "";
  const days =
    hours.weekdays === EVERY_DAY
      ? "Every day"
      : named.length === 0
        ? last
        : `${named.join(", ")} and ${last}`;
  // Hours that run past midnight end on the next day's clock.
  return `${days} ${minuteWords(hours.start_minute)} to ${minuteWords(hours.start_minute + hours.minutes)}`;
}

// A rule's pattern is the owner's own text, set as text in the log face.
function RuleWords(props: { rule: Rule }) {
  const { rule } = props;
  if (rule.kind === "stream") return <span>Everything from it is ignored</span>;
  if (rule.kind !== "regex") {
    return <span>One of its patterns is ignored</span>;
  }
  return (
    <span>
      Lines matching <code class="hs-print">{rule.value}</code> are ignored
    </span>
  );
}

// What the owner has told Panoptes that names this service or its host as a
// whole: facts, ignore rules and quiet hours, each kept in Tuning.
function Told(props: { stream: StreamView; context: ServiceContext }) {
  const { stream, context } = props;
  const facts = useRead<{ facts: Fact[] }>("/api/facts", context.refresh);
  const rules = useRead<{ rules: Rule[] }>(
    "/api/ignore-rules",
    context.refresh,
  );
  const quiet = useRead<{ quiet_hours: QuietHours[] }>(
    "/api/quiet-hours",
    context.refresh,
  );
  const about = (row: { stream_id: number | null; source_id: number | null }) =>
    row.stream_id === stream.id ||
    (row.stream_id === null && row.source_id === context.host.id);
  const ownFacts = (facts.body?.facts ?? []).filter(
    (f) => f.scope !== "hub" && about(f),
  );
  const ownRules = (rules.body?.rules ?? []).filter(
    (r) => r.stream?.id === stream.id,
  );
  const ownQuiet = (quiet.body?.quiet_hours ?? []).filter(about);
  const failed = facts.failed || rules.failed || quiet.failed;
  const read =
    facts.body !== null && rules.body !== null && quiet.body !== null;
  useLanded(read || failed);
  const none =
    ownFacts.length === 0 && ownRules.length === 0 && ownQuiet.length === 0;
  const whole = (row: { stream_id: number | null }) =>
    row.stream_id === null ? ` (all of ${context.host.name})` : "";
  return (
    <Part title="What Panoptes has been told about it" list>
      {failed && (
        <p class="hs-note">Not all of what it was told could be read.</p>
      )}
      {!none && (
        <ul class="hs-told">
          {ownFacts.map((fact) => (
            <li key={`fact-${String(fact.id)}`}>
              <span>{`${fact.text}${whole(fact)}`}</span>
              <Chip href="/tuning/facts">Fact</Chip>
            </li>
          ))}
          {ownRules.map((rule) => (
            <li key={`rule-${String(rule.id)}`}>
              <RuleWords rule={rule} />
              <Chip href="/tuning/rules">Ignore rule</Chip>
            </li>
          ))}
          {ownQuiet.map((hours) => (
            <li key={`quiet-${String(hours.id)}`}>
              <span>{`${quietWords(hours)}${whole(hours)}`}</span>
              <Chip href="/tuning/quiet-hours">Quiet hours</Chip>
            </li>
          ))}
        </ul>
      )}
      {read && none && (
        <p class="hs-note">
          No facts, ignore rules or quiet hours name this service.
          {/* A fact about a container that is gone would never be sent. */}
          {!stream.gone && (
            <>
              {" "}
              <Link href="/tuning/facts">Add a fact</Link>
            </>
          )}
        </p>
      )}
    </Part>
  );
}

const PINS: [string, string][] = [
  ["", "As assessed"],
  ["alert", "Always alert"],
  ["digest", "Digest only"],
  ["ignore", "Noise"],
];

const ORIGINS: Record<PinOrigin, string> = {
  owner: "Set by you.",
  suggestion:
    "Set from a suggestion you accepted. It applies to log issues only: container and host problems keep their own severity.",
  trial:
    "Set by Panoptes on trial: it applies to log issues only, lets go of one that gets worse, and is taken back if the service does. You can keep or undo it under Tuning.",
};

function Severity(props: { stream: StreamView; context: ServiceContext }) {
  const { stream } = props;
  // What the owner chose here, drawn at once and until the page reads the
  // stream again; a refusal puts back what was there.
  const [chosen, setChosen] = useState<{ pin: Pin | null } | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Each choice is sent after the one before has been answered.
  const queue = useRef<Promise<unknown>>(Promise.resolve());
  // A choice that tells the owner less, asked about before it is made.
  const [asking, setAsking] = useState<Pin | null>(null);
  const toast = useToast();
  const pin = chosen === null ? stream.pin : chosen.pin;
  const origin: PinOrigin | null =
    chosen === null ? stream.pin_origin : chosen.pin === null ? null : "owner";

  function choose(value: string) {
    const next = value === "" ? null : (value as Pin);
    if (next === pin) {
      setAsking(null);
      return;
    }
    if (next !== null && quieter(pin, next)) {
      setAsking(next);
      return;
    }
    setAsking(null);
    change(next);
  }

  function change(next: Pin | null) {
    const before = chosen;
    setChosen({ pin: next });
    setError(null);
    const said =
      next === null
        ? `${stream.name} is as assessed again.`
        : `Everything on ${stream.name} is now ${(PINS.find(([v]) => v === next)?.[1] ?? next).toLowerCase()}.`;
    toast(said);
    const sent = queue.current.then(() =>
      api("POST", `/api/streams/${String(stream.id)}/pin`, { pin: next }),
    );
    queue.current = sent.catch(() => undefined);
    sent.then(
      () => {
        props.context.onPinned();
      },
      (caught: unknown) => {
        setChosen((now) => (now?.pin === next ? before : now));
        setError(messageOf(caught));
        amendToast(said, messageOf(caught), true);
      },
    );
  }

  return (
    <section class="inset hs-part">
      <SelectField
        label={`Severity for everything on ${stream.name}`}
        value={asking ?? pin ?? ""}
        options={PINS}
        hint={
          pin === null || origin === null
            ? "Each issue is assessed on its own. An issue's own choice wins over this one."
            : `${ORIGINS[origin]} An issue's own choice wins over this one.`
        }
        onChange={choose}
      />
      {asking !== null && (
        <PinQuestion
          key={asking}
          pin={asking}
          subject={`everything on ${stream.name}`}
          of={{ stream: stream.id }}
          onPin={() => {
            setAsking(null);
            change(asking);
          }}
          onCancel={() => {
            setAsking(null);
          }}
        />
      )}
      <ErrorAlert message={error} />
    </section>
  );
}

// When its container was last listed: the time alone today, with its day
// this week and its date before.
function lastListed(ms: number | undefined, now: number): string {
  if (ms === undefined) return "";
  const said = weekTime(ms, now);
  return ms >= midnight(now)
    ? ` It was last listed at ${said}.`
    : ` It was last listed ${said}.`;
}

// The chosen service: its state and what runs, its logs a step away, its
// lines and trouble over the day, its open issues, what it writes that asks
// nothing of the owner, its routine, what
// Panoptes was told about it and the severity of everything on it. One whose
// container is gone says so in place of its logs, and keeps what is still
// true of it: nothing is read from it, and a severity would apply to nothing.
export function ServicePane(props: {
  stream: StreamView;
  context: ServiceContext;
}) {
  const { stream, context } = props;
  const what = stream.version ?? stream.image;
  return (
    <Pane
      key={stream.id}
      label="The chosen service"
      title={stream.name}
      onClose={context.onClose}
      emblem={<ContainerIcon />}
      where={
        <p class="hs-sub">
          On <Link href={context.hostHref}>{context.host.name}</Link>
          {what != null && what !== "" && (
            <>
              , <span class="mono">{what}</span>
            </>
          )}
        </p>
      }
      lead={
        <>
          <div class="hs-chips">
            <StateChip {...context.state} />
            {context.rate !== null && <Rate n={context.rate} />}
            {stream.open_issues > 0 && <OpenCount n={stream.open_issues} />}
          </div>
          {stream.gone ? (
            <p class="hs-error">
              {`Its container is gone, and its logs can no longer be read.${lastListed(stream.last_listed_ms, context.now)}`}
            </p>
          ) : (
            <>
              {stream.error !== null && <p class="hs-error">{stream.error}</p>}
              {stream.no_logs !== null && (
                <p class="hs-error">{stream.no_logs}</p>
              )}
              <div class="hs-acts">
                <Link
                  class="btn primary"
                  href={`/logs?stream=${String(stream.id)}`}
                >
                  Read its logs
                </Link>
                <Link
                  class="btn"
                  href={`/timeline?range=30d&host=${String(context.host.id)}&service=${String(stream.id)}`}
                >
                  This service's history
                </Link>
              </div>
            </>
          )}
        </>
      }
    >
      <Together subject={String(stream.id)} waiting={<PartsWaiting />}>
        {!stream.gone && <Volume stream={stream} context={context} />}
        <Trouble context={context} />
        <Issues stream={stream} context={context} />
        <RoutineActivity stream={stream} context={context} />
        <Routine stream={stream} context={context} />
        <Told stream={stream} context={context} />
        {!stream.gone && <Severity stream={stream} context={context} />}
      </Together>
    </Pane>
  );
}
