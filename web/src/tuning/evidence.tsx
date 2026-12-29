import type { ComponentChildren, VNode } from "preact";

import { clock, count, dateOf, plural } from "../format";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { Chip } from "../ui";
import { days, type Span, times, weekCells } from "./hours";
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
  // Who accepted it, the owner or Panoptes by itself, and for a change it
  // made on trial until when and, once ended, when and how.
  decided_by?: string | null;
  trial_until_ms?: number | null;
  trial_ended_ms?: number | null;
  trial_end?: string | null;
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

// When the bursts came is the hub's own sentence on the card; the share
// outside the hours is the figure it gives only in words.
function QuietHours(props: { view: Suggestion }) {
  const span = spanOf(props.view);
  if (span === null) return null;
  const outside = num(props.view.evidence?.outside_share);
  return (
    <>
      <h3>The hours it would hold</h3>
      <WeekGrid span={span} />
      <p>Each row a day, each cell an hour from 00:00.</p>
      {outside !== null && (
        <p>{`${String(Math.round(outside * 100))} % of its problems came at other times.`}</p>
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
  if (judged === null || hits === null || judged <= 0) return null;
  return (
    <>
      <h3>Runs it could be judged on</h3>
      <Dots total={judged} marked={judged - hits} mark="miss" one="runs">
        {`${count(hits)} of ${count(judged)} came on time.`}
      </Dots>
    </>
  );
}

// The patterns that came and went are counted in the hub's sentence; when
// the upgrade was is said nowhere else.
function Upgrade(props: { view: Suggestion }) {
  const at = num(props.view.evidence?.last_ms);
  if (at === null) return null;
  return (
    <>
      <h3>After the upgrade</h3>
      <div class="tu-chips">
        <Chip>
          Upgraded <b>{clock(at)}</b>
        </Chip>
      </div>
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
  // How long it has been quiet, or its stream gone, is the hub's sentence.
  const matches = num(e.matches);
  const gone = num(e.last_listed_ms) !== null;
  return (
    <>
      <h3>{wanted.length === 1 ? "The rule" : "The rules"}</h3>
      {found.map((rule) => (
        <div key={rule.id} class="tu-ruled">
          <Matches rule={rule} />
          <div class="tu-chips">
            <Chip>{kindWords(rule)}</Chip>
            <Chip>{ruleWhere(rule)}</Chip>
          </div>
        </div>
      ))}
      {!gone && matches !== null && (
        <p>{`It has ignored ${plural(matches, "line")}.`}</p>
      )}
    </>
  );
}

// How long a fact has gone unused is the hub's sentence, and a fact the
// title quotes whole is not drawn again.
function StaleFact(props: { view: Suggestion }) {
  const held = props.view.proposal?.texts;
  const texts =
    typeof held === "object" && held !== null
      ? Object.values(held).filter((t): t is string => typeof t === "string")
      : [];
  if (texts.length === 0) return null;
  if (texts.length === 1 && inTitle(props.view, texts[0] ?? "")) return null;
  return (
    <>
      <h3>{texts.length === 1 ? "The fact" : "The facts"}</h3>
      {texts.map((said, at) => (
        // The same words may be kept twice, so the place tells them apart.
        <p key={at} class="tu-said">
          {said}
        </p>
      ))}
    </>
  );
}

// An assistant's proposal carries no evidence of the hub's own, so what is
// drawn is what it would change that the card does not already say.
function Proposal(props: { view: Suggestion }) {
  const { view } = props;
  const p = view.proposal ?? {};
  if (view.kind === "mcp_ignore_rule") {
    // A pattern is quoted on the card itself.
    if (text(p.pattern) !== null) return null;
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
    if (id === null) return null;
    return (
      <>
        <h3>The issue</h3>
        <p>
          <Link class="tu-mono" href={`/issues/${String(id)}`}>
            {title === null ? `Issue ${String(id)}` : <Pattern text={title} />}
          </Link>
        </p>
      </>
    );
  }
  if (view.kind === "mcp_watch") return Watched({ view });
  return null;
}

const WATCHED: Record<string, string> = {
  issue: "This issue, every time it appears",
  topic_host: "Any issue under this topic, on this issue’s host",
  topic: "Any issue under this topic, on any host",
  stream: "Every issue from this service",
};

// What an assistant's watch would take, named by the model's topic or the
// issue's own title, and what one as wide took of late.
function Watched(props: { view: Suggestion }) {
  const p = props.view.proposal ?? {};
  const e = props.view.evidence ?? {};
  const id = num(p.issue_id);
  const title = text(p.title);
  const wide = text(p.scope);
  const matched = num(e.matched);
  const anyway = num(e.alerted_anyway) ?? 0;
  if (title === null || wide === null) return null;
  return (
    <>
      <h3>What it would watch</h3>
      <p class="tu-said">{title}</p>
      <p>{`${WATCHED[wide] ?? ""}.`}</p>
      {matched !== null && (
        <p>
          {matched === 0
            ? "It would have matched nothing in the last 30 days."
            : `It would have matched ${plural(matched, "issue")} in the last 30 days, ${anyway === 0 ? "none" : String(anyway)} of which alerted anyway.`}
        </p>
      )}
      {id !== null && (
        <p>
          <Link href={`/issues/${String(id)}`}>The issue it came from</Link>
        </p>
      )}
    </>
  );
}

// Called rather than rendered, so that a kind with nothing to add is known
// before the card is laid out: none of these keeps state.
function drawn(view: Suggestion, rules: Rule[] | null): VNode | null {
  switch (view.kind) {
    case "quiet_hours":
    case "mcp_quiet_hours":
      return QuietHours({ view });
    case "calibration":
      return Alerts({ view });
    case "routine":
      return Routine({ view });
    case "upgrade":
      return Upgrade({ view });
    case "reflection":
      return view.proposal?.action === "pin" ? Alerts({ view }) : null;
    case "stale_rule":
      return StaleRule({ view, rules });
    case "stale_fact":
      return StaleFact({ view });
    default:
      return Proposal({ view });
  }
}

// Whether the title already quotes a text whole, as the hub's "Forget “…”"
// does, so that it is said once. Words that merely occur in a title are not
// said by it, and what an assistant would apply is always shown: the owner
// accepts nothing unread.
export function inTitle(view: Suggestion, said: string): boolean {
  return (
    said !== "" &&
    !view.kind.startsWith("mcp_") &&
    view.title.includes(`“${said}”`)
  );
}

// What a suggestion was made from that its card does not already say, to
// stand beside it; null when there is nothing, and the card takes the width.
export function evidenceOf(
  view: Suggestion,
  rules: Rule[] | null,
): VNode | null {
  const found = drawn(view, rules);
  return found === null ? null : <div class="well tu-ev">{found}</div>;
}

export function Evidence(props: { view: Suggestion; rules: Rule[] | null }) {
  return evidenceOf(props.view, props.rules);
}
