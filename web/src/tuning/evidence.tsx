import type { ComponentChildren } from "preact";

import { clock, count, dateOf, plural } from "../format";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { clockOf, DAY_NAMES, days, type Span, times, weekCells } from "./hours";
import { type Named, on } from "./parts";
import { kindWords, Matches, type Rule, ruleWhere } from "./rule";

// An assistant's proposal: the name its grant had and the reason it gave,
// both its own text, shown only as text.
export type ProposedBy = { name: string | null; reason: string | null };

export type Status = "open" | "accepted" | "dismissed" | "expired" | "undone";

export type Suggestion = {
  id: number;
  kind: string;
  status: Status;
  title: string;
  why: string;
  created_ms: number;
  decided_ms: number | null;
  // Sent back with each decision, so that one made on a page that has
  // missed a later decision is refused rather than acting on that one.
  revision: number;
  // Whether Undo is offered: an assistant's proposal, once dismissed or
  // undone, is never opened again.
  undoable: boolean;
  proposed_by?: ProposedBy | null;
  // What the hub had to add to a decision, such as an Undo that found
  // nothing left to take back.
  said?: string;
  // What accepting would change, and what it was suggested from. Each kind
  // keeps its own, so nothing in either is taken as given.
  proposal?: Record<string, unknown>;
  evidence?: Record<string, unknown>;
  source: Named | null;
  stream: Named | null;
};

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function text(value: unknown): string | null {
  return typeof value === "string" && value !== "" ? value : null;
}

// Where a suggestion applies, as far as the hub still knows the names.
export function scope(view: Suggestion): string | null {
  if (view.stream !== null) {
    return on(view.stream.name, view.source?.name ?? null);
  }
  return view.source?.name ?? null;
}

export function spanOf(view: Suggestion): Span | null {
  const weekdays = num(view.proposal?.weekdays);
  const start = num(view.proposal?.start_minute);
  const minutes = num(view.proposal?.minutes);
  if (weekdays === null || start === null || minutes === null) return null;
  return { weekdays, start_minute: start, minutes };
}

const MAX_DOTS = 56;
const SHORT_DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

// The week the quiet hours would hold: a row for each day and a cell for
// each hour. The words beside it say the same, so the cells are one image.
function WeekGrid(props: { span: Span }) {
  const week = weekCells(props.span);
  return (
    <div
      class="tu-week"
      role="img"
      aria-label={`${days(props.span.weekdays)} ${times(props.span)}`}
    >
      {week.map((row, day) => (
        // The rows are the seven days, Monday first.
        <div key={day}>
          <span>{SHORT_DAYS[day]}</span>
          {row.map((held, hour) => (
            <i key={hour} class={held ? "on" : undefined} />
          ))}
        </div>
      ))}
    </div>
  );
}

// One dot for each of `total`, the first `marked` of them told apart: darker,
// or a ring for a run that did not come. Neither is amber or red, since what
// a suggestion was drawn from asks nothing of the owner. The sentence under
// the dots says both numbers, so the dots are hidden from a screen reader.
// Past what fits, a dot stands for several.
function Dots(props: {
  total: number;
  marked: number;
  mark: "dark" | "miss";
  one: string;
  children: ComponentChildren;
}) {
  const per = Math.max(1, Math.ceil(props.total / MAX_DOTS));
  const dots = Math.ceil(props.total / per);
  const marked = Math.min(dots, Math.round(props.marked / per));
  return (
    <figure class="tu-figure">
      <div class="tu-dots" aria-hidden="true">
        {Array.from({ length: dots }, (_, at) => (
          <i key={at} class={at < marked ? props.mark : undefined} />
        ))}
      </div>
      <figcaption>
        {props.children}
        {per > 1 && ` Each dot is ${count(per)} ${props.one}.`}
      </figcaption>
    </figure>
  );
}

function list(words: string[]): string {
  if (words.length <= 1) return words.join("");
  return `${words.slice(0, -1).join(", ")} and ${words.at(-1) ?? ""}`;
}

function QuietHours(props: { view: Suggestion }) {
  const span = spanOf(props.view);
  if (span === null) return null;
  const e = props.view.evidence ?? {};
  const from = num(e.slot_start_minute);
  const hours = num(e.slot_hours);
  const between =
    from === null || hours === null
      ? null
      : `between ${clockOf(from)} and ${clockOf(from + hours * 60)}`;
  const daily = num(e.days);
  const weeks = num(e.weeks);
  const weekday = num(e.weekday);
  const outside = num(e.outside_share);
  let seen: string | null = null;
  if (between !== null && e.rhythm === "daily" && daily !== null) {
    seen = `Its problems came in bursts ${between} on ${count(daily)} of the last 7 days.`;
  } else if (between !== null && e.rhythm === "weekly" && weeks !== null) {
    const named = weekday === null ? undefined : DAY_NAMES[weekday];
    seen = `Its problems came in bursts ${between} on ${count(weeks)} of the last 4 ${named ?? "weeks"}.`;
  }
  return (
    <>
      <h3>The hours it would hold</h3>
      <WeekGrid span={span} />
      <p>Each row a day, each cell an hour from 00:00.</p>
      {seen !== null && (
        <p>
          {seen}
          {outside !== null &&
            ` ${String(Math.round(outside * 100))} % of them came at other times.`}
        </p>
      )}
    </>
  );
}

// The alerts of a stream and what the owner did after them, each alert
// counted once for the first thing done about it.
function Alerts(props: { view: Suggestion }) {
  const e = props.view.evidence ?? {};
  const alerts = num(e.alerts);
  const pinned = num(e.pinned);
  const week = num(e.from_ms);
  const when = week === null ? "30 days" : `the week from ${dateOf(week)}`;
  if (props.view.proposal?.pin === "alert") {
    if (pinned === null || pinned <= 0) return null;
    return (
      <>
        <h3>Issues you pinned to alert in {when}</h3>
        <Dots total={pinned} marked={0} mark="dark" one="issues">
          {`${plural(pinned, "issue")} of this stream.`}
        </Dots>
      </>
    );
  }
  if (alerts === null || alerts <= 0) return null;
  const parts = [
    [num(e.muted), "muted"],
    [num(e.ignored), "ignored"],
    [num(e.lowered), "pinned lower"],
  ] as const;
  const named = parts.flatMap(([n, word]) =>
    n !== null && n > 0 ? [`${count(n)} ${word}`] : [],
  );
  const acted = num(e.quieted) ?? parts.reduce((sum, [n]) => sum + (n ?? 0), 0);
  return (
    <>
      <h3>Alerts in {when}</h3>
      <Dots total={alerts} marked={acted} mark="dark" one="alerts">
        {`After ${count(acted)} of ${plural(alerts, "alert")} you quietened the issue${named.length === 0 ? "" : `: ${list(named)}`}.`}
      </Dots>
    </>
  );
}

function Routine(props: { view: Suggestion }) {
  const e = props.view.evidence ?? {};
  const judged = num(e.judged);
  const hits = num(e.hits);
  const usual = num(e.usual_minutes);
  if (judged === null || hits === null || judged <= 0) return null;
  return (
    <>
      <h3>Runs it could be judged on</h3>
      <Dots total={judged} marked={judged - hits} mark="miss" one="runs">
        {`${count(hits)} of ${count(judged)} came on time.`}
        {usual !== null && ` A run usually takes ${plural(usual, "minute")}.`}
      </Dots>
    </>
  );
}

// The reasons themselves stay with the issues they were given on; the hub
// keeps only how many the fact was drawn from.
function Reasons(props: { view: Suggestion }) {
  const ids = props.view.evidence?.event_ids;
  const reasons = Array.isArray(ids) ? ids.length : 0;
  const about = scope(props.view);
  const host = props.view.source?.name;
  return (
    <>
      <h3>From what you wrote</h3>
      {reasons > 0 && (
        <p>{`${plural(reasons, "reason")} you gave when you resolved, muted or ignored an issue${host === undefined ? "" : ` on ${host}`}.`}</p>
      )}
      {about !== null && <p>{`It would be about ${about}.`}</p>}
    </>
  );
}

function Upgrade(props: { view: Suggestion }) {
  const e = props.view.evidence ?? {};
  const at = num(e.last_ms);
  const added = num(e.new);
  const gone = num(e.gone);
  if (at === null && added === null && gone === null) return null;
  return (
    <>
      <h3>After the upgrade</h3>
      <dl class="tu-kv">
        {at !== null && (
          <>
            <dt>Upgraded</dt>
            <dd>{clock(at)}</dd>
          </>
        )}
        {added !== null && (
          <>
            <dt>New log patterns</dt>
            <dd>{count(added)}</dd>
          </>
        )}
        {gone !== null && (
          <>
            <dt>Gone</dt>
            <dd>{count(gone)}</dd>
          </>
        )}
      </dl>
    </>
  );
}

function Week(props: { view: Suggestion }) {
  const e = props.view.evidence ?? {};
  const from = num(e.from_ms);
  const to = num(e.to_ms);
  const issues = Array.isArray(e.issue_ids) ? e.issue_ids.length : 0;
  if (from === null || to === null) return null;
  return (
    <>
      <h3>From the week&apos;s review</h3>
      <p>{`The week from ${dateOf(from)} to ${dateOf(to - 1)}.`}</p>
      {issues > 0 && (
        <p>{`${plural(issues, "issue")} of it and what you did with ${issues === 1 ? "it" : "them"}.`}</p>
      )}
    </>
  );
}

function ids(value: unknown): number[] {
  return Array.isArray(value)
    ? value.filter((id): id is number => typeof id === "number")
    : [];
}

function StaleRule(props: { view: Suggestion; rules: Rule[] | null }) {
  const e = props.view.evidence ?? {};
  const wanted = ids(props.view.proposal?.delete_rules);
  if (wanted.length === 0) return null;
  const found = (props.rules ?? []).filter((rule) => wanted.includes(rule.id));
  const quiet = num(e.days);
  const matches = num(e.matches);
  const gone = num(e.last_listed_ms) !== null;
  return (
    <>
      <h3>{wanted.length === 1 ? "The rule" : "The rules"}</h3>
      {found.map((rule) => (
        <p key={rule.id} class="tu-ruled">
          <span class="tu-tag">{`${kindWords(rule)}, ${ruleWhere(rule)}`}</span>
          <Matches rule={rule} />
        </p>
      ))}
      {quiet !== null && (
        <p>
          {gone
            ? `Its stream was last listed ${plural(quiet, "day")} ago.`
            : `It has ignored ${plural(matches ?? 0, "line")}, and none for ${plural(quiet, "day")}.`}
        </p>
      )}
    </>
  );
}

function StaleFact(props: { view: Suggestion }) {
  const e = props.view.evidence ?? {};
  const held = props.view.proposal?.texts;
  const texts =
    typeof held === "object" && held !== null
      ? Object.values(held).filter((t): t is string => typeof t === "string")
      : [];
  if (texts.length === 0) return null;
  const quiet = num(e.days);
  const gone = num(e.last_listed_ms) !== null;
  return (
    <>
      <h3>{texts.length === 1 ? "The fact" : "The facts"}</h3>
      {texts.map((said, at) => (
        // The same words may be kept twice, so the place tells them apart.
        <p key={at} class="tu-said">
          {said}
        </p>
      ))}
      {quiet !== null && (
        <p>
          {gone
            ? `Its stream was last listed ${plural(quiet, "day")} ago.`
            : `Not given to triage for ${plural(quiet, "day")}.`}
        </p>
      )}
    </>
  );
}

function duration(minutes: number): string {
  if (minutes % 1440 === 0) return plural(minutes / 1440, "day");
  if (minutes % 60 === 0) return plural(minutes / 60, "hour");
  return plural(minutes, "minute");
}

// An assistant's proposal carries no evidence of the hub's own, so what is
// drawn is what it would change, in the words that would be applied.
function Proposal(props: { view: Suggestion }) {
  const { view } = props;
  const p = view.proposal ?? {};
  if (view.kind === "mcp_ignore_rule") {
    const pattern = text(p.pattern);
    if (pattern !== null) {
      return (
        <>
          <h3>The pattern it would match</h3>
          <p>
            <code class="tu-mono">{pattern}</code>
          </p>
        </>
      );
    }
    return (
      <>
        <h3>What it would ignore</h3>
        <p>{`Every line of ${scope(view) ?? "one stream"}.`}</p>
      </>
    );
  }
  if (view.kind === "mcp_settle" || view.kind === "mcp_snooze") {
    const id = num(p.issue_id);
    const title = text(p.title);
    const minutes = num(p.minutes);
    if (id === null) return null;
    return (
      <>
        <h3>The issue</h3>
        <p>
          <Link class="tu-mono" href={`/issues/${String(id)}`}>
            {title === null ? `Issue ${String(id)}` : <Pattern text={title} />}
          </Link>
        </p>
        {minutes !== null && (
          <p>{`It would be muted for ${duration(minutes)}.`}</p>
        )}
      </>
    );
  }
  if (view.kind === "mcp_fact") {
    return (
      <>
        <h3>What it would be about</h3>
        <p>{scope(view) ?? "The whole hub"}</p>
      </>
    );
  }
  return null;
}

function drawn(view: Suggestion, rules: Rule[] | null) {
  switch (view.kind) {
    case "quiet_hours":
    case "mcp_quiet_hours":
      return <QuietHours view={view} />;
    case "calibration":
      return <Alerts view={view} />;
    case "routine":
      return <Routine view={view} />;
    case "fact":
      return <Reasons view={view} />;
    case "upgrade":
      return <Upgrade view={view} />;
    case "reflection":
      return view.proposal?.action === "pin" ? (
        <Alerts view={view} />
      ) : (
        <Week view={view} />
      );
    case "stale_rule":
      return <StaleRule view={view} rules={rules} />;
    case "stale_fact":
      return <StaleFact view={view} />;
    default:
      return <Proposal view={view} />;
  }
}

// What a suggestion was made from, drawn beside it from what the hub kept
// with it; a kind that kept nothing to draw says what it knows in words.
export function Evidence(props: { view: Suggestion; rules: Rule[] | null }) {
  return (
    <div class="tu-ev">
      {drawn(props.view, props.rules)}
      <p>{`Suggested ${clock(props.view.created_ms)}.`}</p>
    </div>
  );
}
