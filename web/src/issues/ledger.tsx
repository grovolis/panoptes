import type { ComponentChildren } from "preact";
import { useContext, useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, dateOf, plural } from "../format";
import { afterWords } from "../maintenance";
import { Link } from "../router";
import { issueState } from "../states";
import type { Mark } from "../ui";
import { type IssueRow, LEVELS, relatedHref } from "./issue";
import {
  GroupCheck,
  RowCheck,
  RowControls,
  rowSuggestion,
  useListActions,
} from "./list-actions";
import { KeyAsk } from "./keys";
import { IssuePageLink, RowHeadline } from "./opened";
import { usePhone } from "./phone";
import { rateWords } from "./rate";
import { Headline, headlineText, isLive, rowState } from "./row";
import { Strip, sumHours } from "./strip";
import type { Done } from "./undo";

// The groups a topic or a pattern folds in, and whose new rows are told.
export const ACTIVITY: ReadonlySet<string> = new Set([
  "live",
  "wait",
  "stopped",
]);

// One row for several issues, as the hub counts them on the page's query.
// `hosts` is how many sources the hub found its members on.
export type Fold = {
  key: string;
  label: string;
  count: number;
  hosts: number;
};

const MARK_ORDER: Mark[] = ["down", "worse", "new", "quiet", "done"];
// The most the hub lists at once.
export const MAX_LIST = 200;
// The hub refuses a longer search.
export const MAX_SEARCH = 100;

export type RowContext = {
  kinds: Map<number, string>;
  // Under a host heading the row need not name the host again.
  named: boolean;
  now: number;
  // When the owner last looked at the list, for what is new since then.
  since: number | null;
  // The list's filters as the hub reads them, and the group the row is
  // shown in, so that a fold ticks only what the list holds of it.
  scope?: { filters: string; group: string | null };
};

const QUIET_DAY = Array<number>(24).fill(0);
// The hours a phone's row has room for.
const PHONE_HOURS = 12;

// The state's mark, drawn in a 10 px box at 9 px.
const STATE_PATHS: Record<Mark, string> = {
  down: "M1.5 1.5h7v7h-7Z",
  worse: "M5 1 9.5 9 0.5 9Z",
  new: "M5 0.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9Z",
  quiet:
    "M5 0.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9ZM5 2a3 3 0 1 0 0 6a3 3 0 1 0 0-6Z",
  done: "M5 0.5a4.5 4.5 0 1 1 0 9a4.5 4.5 0 1 1 0-9Z",
};

// Each type's glyph: a ring, a diamond, a triangle, or a small dot for the
// rest.
const TYPE_PATHS: Record<string, string> = {
  observation:
    "M5 1a4 4 0 1 1 0 8a4 4 0 1 1 0-8ZM5 2.7a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 1 0 0-4.6Z",
  critical: "M5 0.6 9.4 5 5 9.4 0.6 5Z",
  error: "M5 0.6 9.4 5 5 9.4 0.6 5Z",
  warning: "M5 1.2 9.4 8.8 0.6 8.8Z",
};

const DOT = "M5 2a3 3 0 1 1 0 6a3 3 0 1 1 0-6Z";

// The type a row is tinted by, as the hub names types.
const LEVEL_TYPES: Record<number, string> = {
  50: "critical",
  40: "error",
  30: "warning",
  20: "info",
  10: "debug",
};

export function typeOf(issue: IssueRow): string {
  if (issue.kind === "observation") return "observation";
  return (
    (issue.level === null ? undefined : LEVEL_TYPES[issue.level]) ?? "other"
  );
}

export function kindText(issue: IssueRow): string {
  if (issue.kind === "observation") return "Observation";
  return (issue.level === null ? undefined : LEVELS[issue.level]) ?? "Log";
}

// Without a stream an issue is about the host, or the Home Assistant
// instance, as a whole.
function streamText(issue: IssueRow, kinds: Map<number, string>): string {
  if (issue.stream !== null) return issue.stream.name;
  return kinds.get(issue.source.id) === "home_assistant"
    ? "The whole instance"
    : "The whole host";
}

// Where a row is: its host, unless a heading over it names the host, and
// its stream.
type Place = { host: string | null; stream: string };

function placeOf(issue: IssueRow, context: RowContext): Place {
  return {
    host: context.named ? null : issue.source.name,
    stream: streamText(issue, context.kinds),
  };
}

function PlaceColumn(props: { place: Place }) {
  const { host, stream } = props.place;
  return (
    <div class="lrow-where">
      {host !== null && <b class="lrow-host">{host}</b>}
      <span class="lrow-stream">{stream}</span>
    </div>
  );
}

export function Where(props: { issue: IssueRow; context: RowContext }) {
  return <PlaceColumn place={placeOf(props.issue, props.context)} />;
}

// A phone's line under the words: the type, host and stream at the left, the
// latest hours and the rate at the right.
function PhoneMeta(props: {
  issue: IssueRow;
  place: Place;
  hours: number[];
  present: boolean[] | null;
  live: boolean;
  rate: string;
}) {
  const { host, stream } = props.place;
  return (
    <div class="lrow-meta">
      <span class="lrow-what">
        <TypeWord issue={props.issue} />
        {host !== null && <b class="lrow-host">{host}</b>}
        <span class="lrow-stream">{stream}</span>
      </span>
      <span class="lrow-activity">
        <Strip
          hours={props.hours}
          present={props.present}
          live={props.live}
          last={PHONE_HOURS}
          inline
        />
        <span class="lrow-rate">{props.rate}</span>
      </span>
    </div>
  );
}

// Opens the row in place, as a press on its words does, beside a phone's
// suggestion.
function MoreActions(props: {
  open: boolean;
  controls?: string;
  describedBy: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      class="lrow-more"
      aria-label="More actions"
      aria-describedby={props.describedBy}
      aria-expanded={props.open ? "true" : "false"}
      aria-controls={props.controls}
      onClick={props.onToggle}
    >
      <svg width="16" height="16" viewBox="0 0 16 16" aria-hidden="true">
        <path d="M3 6.6a1.4 1.4 0 1 1 0 2.8a1.4 1.4 0 1 1 0-2.8ZM8 6.6a1.4 1.4 0 1 1 0 2.8a1.4 1.4 0 1 1 0-2.8ZM13 6.6a1.4 1.4 0 1 1 0 2.8a1.4 1.4 0 1 1 0-2.8Z" />
      </svg>
    </button>
  );
}

export function StateWord(props: { state: [Mark, string] }) {
  const [mark, word] = props.state;
  return (
    <span class={`lrow-state ${mark}`}>
      <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true">
        <path d={STATE_PATHS[mark]} />
      </svg>
      {word}
    </span>
  );
}

// A type's glyph in its colour, as a row and a type chip draw it.
export function TypeGlyph(props: { type: string }) {
  return (
    <svg
      class={`type-glyph type-${props.type}`}
      width="10"
      height="10"
      viewBox="0 0 10 10"
      aria-hidden="true"
    >
      <path d={TYPE_PATHS[props.type] ?? DOT} />
    </svg>
  );
}

export function TypeWord(props: { issue: IssueRow }) {
  const type = typeOf(props.issue);
  return (
    <>
      <TypeGlyph type={type} />
      <span class={`lrow-type type-tag type-${type}`}>
        {kindText(props.issue)}
      </span>
    </>
  );
}

export function Chevron(props: {
  open: boolean;
  label: string;
  controls?: string;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      class="lrow-chev"
      aria-label={`${props.open ? "Close" : "Open"} ${props.label}`}
      aria-expanded={props.open ? "true" : "false"}
      aria-controls={props.controls}
      onClick={props.onToggle}
    >
      <svg
        width="14"
        height="14"
        viewBox="0 0 14 14"
        aria-hidden="true"
        class={props.open ? "open" : undefined}
      >
        <path d="M3 5.5l4 4 4-4" />
      </svg>
    </button>
  );
}

// A quiet Digest inside a what-to-do group is said by the group itself.
function stateShown(state: [Mark, string], grouped: boolean): boolean {
  return !(grouped && state[1] === "Digest");
}

function mutedFact(issue: IssueRow, now: number): string | null {
  if (!issue.muted) return null;
  return issue.muted_until_ms === null
    ? "Muted"
    : `Muted until ${dateOf(issue.muted_until_ms, now)}`;
}

// The model's suggestion, or Reopen for a resolved row, as one small button;
// an ignore asks first under the row.
function Suggestion(props: {
  issue: IssueRow;
  describedBy: string;
  ignoring: boolean;
  onIgnore: (open: boolean) => void;
  button: { current: HTMLButtonElement | null };
  // A title shows under a resting pointer, which a phone has not.
  titled: boolean;
}) {
  const { issue } = props;
  const value = useListActions();
  if (value === null) return null;
  const busy = value.busy;
  if (issue.status === "resolved") {
    return (
      <button
        ref={props.button}
        type="button"
        class="lrow-suggest"
        data-action="reopen"
        aria-describedby={props.describedBy}
        aria-disabled={busy ? "true" : undefined}
        onClick={() => {
          if (!busy) void value.act([issue], { kind: "reopen" }, "row");
        }}
      >
        Reopen
      </button>
    );
  }
  const suggested = rowSuggestion(issue);
  if (suggested === null) return null;
  const { run } = suggested;
  const reason = issue.action_reason ?? null;
  return (
    <button
      ref={props.button}
      type="button"
      class="lrow-suggest"
      title={
        props.titled && reason !== null && reason !== "" ? reason : undefined
      }
      aria-describedby={props.describedBy}
      aria-expanded={
        run === "ignore" ? (props.ignoring ? "true" : "false") : undefined
      }
      aria-disabled={busy ? "true" : undefined}
      onClick={() => {
        if (busy) return;
        if (run === "ignore") props.onIgnore(!props.ignoring);
        else if (run === "copy") value.copy(issue);
        else void value.act([issue], run, "row");
      }}
    >
      {suggested.label}
    </button>
  );
}

// What the row's own action did, where its suggestion was, with Undo when
// it can be taken back.
function DoneSlot(props: {
  issue: IssueRow;
  done: Done;
  describedBy: string;
  undo: (id: number) => void;
  busy: boolean;
}) {
  const { issue, done } = props;
  return (
    <>
      <span class="lrow-done">
        <span class="lrow-done-mark" aria-hidden="true" />
        {done.words}
      </span>
      {done.undo !== null && (
        <button
          type="button"
          class="lrow-undo"
          aria-describedby={props.describedBy}
          aria-disabled={props.busy ? "true" : undefined}
          onClick={() => {
            if (!props.busy) props.undo(issue.id);
          }}
        >
          Undo
        </button>
      )}
    </>
  );
}

// One issue in two lines: how it stands and what it is called, then its type
// and summary; where it is, how often it is seen, and what to do about it.
export function LedgerRow(props: {
  issue: IssueRow;
  context: RowContext;
  grouped: boolean;
  open: boolean;
  onToggle: () => void;
  children?: ComponentChildren;
}) {
  const { issue, context } = props;
  const value = useListActions();
  const headlineId = useId();
  const openedId = useId();
  // Only what is drawn under an open row can be named as what it opens.
  const opened =
    props.open && props.children != null && props.children !== false;
  const [ignoring, setIgnoring] = useState(false);
  // The Ignore confirm a key asks for is the one the suggestion asks.
  const keyAsk = useContext(KeyAsk);
  useEffect(() => {
    const { ask } = keyAsk;
    if (ask?.what !== "ignore" || ask.id !== issue.id) return;
    keyAsk.settle();
    setIgnoring(true);
  }, [keyAsk.ask]);
  const suggest = useRef<HTMLButtonElement>(null);
  const state = rowState(issue);
  const label = headlineText(issue);
  const muted = mutedFact(issue, context.now);
  // The since line counts a need, an issue set aside or a resolved one in
  // none of its new, so only a row of an activity group says it is new.
  const fresh =
    context.since !== null &&
    ACTIVITY.has(issue.bucket ?? "") &&
    issue.first_seen_ms > context.since;
  const { rate, aside } = rateWords(issue, context.now);
  const failure = value?.failures.get(issue.id);
  const done = value?.done.get(issue.id);
  const phone = usePhone();
  const item = useRef<HTMLLIElement>(null);
  // The suggestion pressed is gone once the row says what was done, so the
  // focus it had goes on to Undo, or the chevron beside it, or on a phone,
  // which has no chevron, the row's words.
  const shown = done !== undefined;
  useEffect(() => {
    const active = document.activeElement;
    if (!shown || (active !== null && active !== document.body)) return;
    const row = item.current;
    const next =
      row?.querySelector<HTMLElement>(".lrow-undo") ??
      row?.querySelector<HTMLElement>(".lrow-chev") ??
      row?.querySelector<HTMLElement>(".lrow-words");
    next?.focus();
  }, [shown]);
  const hours = issue.last_day ?? QUIET_DAY;
  const live = isLive(issue.last_seen_ms, context.now);
  const question = ignoring && (
    <RowControls
      issue={issue}
      question={{
        onClose: () => {
          setIgnoring(false);
          // Back to the suggestion that asked, or, where a key asked, the
          // row's words.
          (
            suggest.current ??
            item.current?.querySelector<HTMLElement>(".lrow-words")
          )?.focus();
        },
      }}
    />
  );
  const failed = failure !== undefined && <p class="row-failure">{failure}</p>;
  const well = opened && (
    <div id={openedId} class="lrow-opened">
      <RowHeadline.Provider value={headlineId}>
        {props.children}
      </RowHeadline.Provider>
    </div>
  );
  if (phone) {
    const offered =
      value !== null &&
      (issue.status === "resolved" || rowSuggestion(issue) !== null);
    return (
      <li class="lrow" data-issue={String(issue.id)} ref={item}>
        <div class="lrow-main">
          <button
            type="button"
            class="lrow-words"
            aria-expanded={props.open ? "true" : "false"}
            aria-controls={opened ? openedId : undefined}
            onClick={props.onToggle}
          >
            <span class="lrow-l1">
              {stateShown(state, props.grouped) && <StateWord state={state} />}
              <Headline issue={issue} id={headlineId} bare />
            </span>
            {issue.summary !== null && issue.summary !== "" && (
              <span class="lrow-summary">{issue.summary}</span>
            )}
          </button>
          <PhoneMeta
            issue={issue}
            place={placeOf(issue, context)}
            hours={hours}
            present={issue.present ?? null}
            live={live}
            rate={rate}
          />
          {done !== undefined && value !== null ? (
            <div class="lrow-do">
              <DoneSlot
                issue={issue}
                done={done}
                describedBy={headlineId}
                undo={value.undo}
                busy={value.busy}
              />
            </div>
          ) : (
            offered && (
              <div class="lrow-do">
                <Suggestion
                  issue={issue}
                  describedBy={headlineId}
                  ignoring={ignoring}
                  onIgnore={setIgnoring}
                  button={suggest}
                  titled={false}
                />
                <MoreActions
                  open={props.open}
                  controls={opened ? openedId : undefined}
                  describedBy={headlineId}
                  onToggle={props.onToggle}
                />
              </div>
            )
          )}
          {question}
          {failed}
          {well}
        </div>
      </li>
    );
  }
  return (
    <li class="lrow" data-issue={String(issue.id)} ref={item}>
      <div class="lrow-main">
        <RowCheck issue={issue} label={label} />
        <button
          type="button"
          class="lrow-words"
          aria-expanded={props.open ? "true" : "false"}
          aria-controls={opened ? openedId : undefined}
          onClick={props.onToggle}
        >
          <span class="lrow-l1">
            {stateShown(state, props.grouped) && <StateWord state={state} />}
            <Headline issue={issue} id={headlineId} />
            {muted !== null && <span class="fact">{muted}</span>}
            {fresh && <span class="fact">New since you looked</span>}
            {issue.maintenance != null && (
              <span class="fact">{afterWords(issue.maintenance)}</span>
            )}
          </span>
          <span class="lrow-l2">
            <TypeWord issue={issue} />
            {issue.summary !== null && issue.summary !== "" && (
              <span class="lrow-summary">{issue.summary}</span>
            )}
          </span>
        </button>
        <Where issue={issue} context={context} />
        <div class="lrow-activity">
          <Strip hours={hours} present={issue.present ?? null} live={live} />
          <div class="lrow-counts">
            <span class="lrow-rate">{rate}</span>
            <span class="lrow-aside">{aside}</span>
          </div>
        </div>
        <div class="lrow-do">
          {done !== undefined && value !== null ? (
            <DoneSlot
              issue={issue}
              done={done}
              describedBy={headlineId}
              undo={value.undo}
              busy={value.busy}
            />
          ) : (
            <Suggestion
              issue={issue}
              describedBy={headlineId}
              ignoring={ignoring}
              onIgnore={setIgnoring}
              button={suggest}
              titled
            />
          )}
          <Chevron
            open={props.open}
            label={label}
            controls={opened ? openedId : undefined}
            onToggle={props.onToggle}
          />
        </div>
      </div>
      {question}
      {failed}
      {well}
    </li>
  );
}

export function stateObject(state: unknown): Record<string, unknown> {
  return typeof state === "object" && state !== null
    ? (state as Record<string, unknown>)
    : {};
}

// The folds open in the list, kept in its entry for the way back.
function openFolds(state: unknown): string[] {
  const { folds } = stateObject(state);
  return Array.isArray(folds)
    ? folds.filter((f): f is string => typeof f === "string")
    : [];
}

function keepFold(key: string, open: boolean) {
  const state = stateObject(window.history.state);
  const rest = openFolds(state).filter((f) => f !== key);
  window.history.replaceState(
    { ...state, folds: open ? [...rest, key] : rest },
    "",
  );
}

// The page tells its folds apart by how the hub's key starts.
export function foldKind(key: string): "hosts" | "topic" | "check" {
  if (key.startsWith("hosts:")) return "hosts";
  if (key.startsWith("topic:")) return "topic";
  return "check";
}

// A fold's members busiest first, as its lines and the hosts it names go.
function busiestFirst(members: IssueRow[]): IssueRow[] {
  return [...members].sort((a, b) => b.count - a.count);
}

// The member a fold is grouped, marked and named by: the one whose state
// matters most, so that a serious issue is never put away under a quieter
// heading, and the busiest of those.
export function foldLead(members: IssueRow[]): IssueRow {
  const rank = (issue: IssueRow) => MARK_ORDER.indexOf(issueState(issue)[0]);
  return busiestFirst(members).reduce((lead, issue) =>
    rank(issue) < rank(lead) ? issue : lead,
  );
}

// Every open issue of a fold under the list's filters and in the fold's own
// group, those not on the page included: one pattern's on several hosts by
// its exact title, a topic's on any host by its topic, a check's by its
// host's observations of that kind.
export async function readFold(
  fold: Fold,
  lead: IssueRow,
  scope?: RowContext["scope"],
): Promise<IssueRow[]> {
  const kind = foldKind(fold.key);
  const query = new URLSearchParams(scope?.filters ?? "");
  query.delete("limit");
  query.set("status", "open");
  if (kind === "hosts") {
    query.set("kind", "log");
    query.set("title", lead.title);
  } else if (kind === "topic") {
    query.set("topic", lead.topic ?? "");
  } else {
    query.set("source_id", String(lead.source.id));
    query.set("kind", "observation");
  }
  if (scope?.group != null) query.set("bucket", scope.group);
  query.set("limit", String(MAX_LIST));
  const found = await api<{ issues: IssueRow[] }>(
    "GET",
    `/api/issues?${query.toString()}`,
  );
  // An issue of the same topic or title can be in another fold, or none.
  return found.issues.filter((r) => r.fold === fold.key);
}

// The pattern with each placeholder by its name, without the topic, which
// the members of a topic's fold share.
function patternText(issue: IssueRow): string {
  return headlineText({ ...issue, topic: null });
}

function restOf(kind: "hosts" | "topic" | "check", lead: IssueRow, n: number) {
  if (kind === "topic") {
    return { href: relatedHref(lead), text: `and ${count(n)} more related` };
  }
  if (kind === "hosts") {
    // The search takes no more; a part of the title still finds it.
    const query = new URLSearchParams({
      q: lead.title.slice(0, MAX_SEARCH),
      group: "none",
    });
    return {
      href: `/issues?${query.toString()}`,
      text: `and ${count(n)} more of the same pattern`,
    };
  }
  return {
    href: `/issues?source=${String(lead.source.id)}&type=observation&group=none`,
    text: `and ${count(n)} more of the same kind`,
  };
}

// What a fold spans: the hosts of one pattern or one topic, a host's issues
// of one topic when no other host has it, or a host's check, which is about
// the host as a whole.
function foldPlace(
  kind: "hosts" | "topic" | "check",
  fold: Fold,
  members: IssueRow[],
  lead: IssueRow,
  context: RowContext,
): Place {
  if (kind === "check") return placeOf(lead, context);
  const hosts = [...new Set(members.map((m) => m.source.name))];
  if (kind === "topic" && fold.hosts < 2) {
    return {
      host: context.named ? null : lead.source.name,
      stream: plural(fold.count, "issue"),
    };
  }
  // The page may hold only some of the hosts, which the hub counted.
  return {
    host: plural(Math.max(fold.hosts, hosts.length), "host"),
    stream: hosts.join(", "),
  };
}

// One line for each member: its name, which leads to its page, its summary,
// its hours and its count. Acting on one member alone is done on its page.
function FoldMember(props: {
  issue: IssueRow;
  kind: "hosts" | "topic" | "check";
  // A topic that is on more than one host says which each member is on.
  named: boolean;
  now: number;
  phone: boolean;
}) {
  const { issue, kind, now } = props;
  const name =
    kind === "hosts" ? (
      issue.source.name
    ) : kind === "topic" ? (
      props.named ? (
        <>
          <b class="lfold-host">{issue.source.name}</b> {patternText(issue)}
        </>
      ) : (
        patternText(issue)
      )
    ) : (
      headlineText(issue)
    );
  // On a phone the name, strip and count share a line over the summary.
  if (props.phone) {
    return (
      <div class="lfold-member" role="listitem">
        <div class="lfold-top">
          <IssuePageLink issue={issue} class="lfold-name">
            {name}
          </IssuePageLink>
          <span class="lfold-count">
            <Strip
              hours={issue.last_day ?? QUIET_DAY}
              present={issue.present ?? null}
              live={isLive(issue.last_seen_ms, now)}
              last={PHONE_HOURS}
              inline
            />
            {rateWords(issue, now).aside}
          </span>
        </div>
        <span class="lfold-summary">{issue.summary ?? ""}</span>
      </div>
    );
  }
  return (
    <div class="lfold-member" role="listitem">
      <IssuePageLink issue={issue} class="lfold-name">
        {name}
      </IssuePageLink>
      <span class="lfold-summary">{issue.summary ?? ""}</span>
      <Strip
        hours={issue.last_day ?? QUIET_DAY}
        present={issue.present ?? null}
        live={isLive(issue.last_seen_ms, now)}
      />
      <span class="lfold-count">{rateWords(issue, now).aside}</span>
    </div>
  );
}

// Several issues about one thing as one row: the lead's headline and type,
// what the fold spans, its members' hours added up, and no suggestion. Its
// tick box ticks every member, reading those not on the page.
export function FoldRow(props: {
  fold: Fold;
  members: IssueRow[];
  context: RowContext;
  // Inside a group by what to do, which says a quiet Digest for its rows.
  grouped?: boolean;
}) {
  const { fold, context } = props;
  const phone = usePhone();
  const value = useListActions();
  const members = busiestFirst(props.members);
  const [open, setOpen] = useState(() =>
    openFolds(window.history.state).includes(fold.key),
  );
  const id = useId();
  const kind = foldKind(fold.key);
  const lead = foldLead(members);
  const state = rowState(lead);
  const rest = fold.count - members.length;
  const summary =
    lead.summary ?? members.find((m) => m.summary !== null)?.summary ?? null;
  const activity = sumHours(
    members.map((m) => ({
      hours: m.last_day ?? QUIET_DAY,
      present: m.present ?? null,
    })),
  );
  const last = Math.max(...members.map((m) => m.last_seen_ms));
  const alerts = members
    .map((m) => m.alert_sent_ms)
    .filter((ms): ms is number => ms != null);
  const { rate, aside } = rateWords(
    {
      ...lead,
      // How much worse one member got says nothing of the others.
      status: "open",
      last_seen_ms: last,
      last_day: activity.hours,
      present: activity.present,
      count: members.reduce((sum, m) => sum + m.count, 0),
      alert_sent_ms: alerts.length > 0 ? Math.max(...alerts) : null,
    },
    context.now,
    kind === "check" ? { members: fold.count } : undefined,
  );
  const more = rest > 0 ? restOf(kind, lead, rest) : null;
  // What the row is called in its controls' names, as its headline reads.
  const label = kind === "check" ? fold.label : headlineText(lead);
  function toggle() {
    setOpen(!open);
    keepFold(fold.key, !open);
  }
  const place = foldPlace(kind, fold, members, lead, context);
  const live = isLive(last, context.now);
  const lines = open && (
    <div
      id={id}
      class={kind === "hosts" ? "lfold-members hosts" : "lfold-members"}
      role="list"
    >
      {members.map((member) => (
        <FoldMember
          key={member.id}
          issue={member}
          kind={kind}
          named={kind === "topic" && fold.hosts > 1}
          now={context.now}
          phone={phone}
        />
      ))}
    </div>
  );
  const under = open && more !== null && (
    <p class="lrow-under">
      <Link href={more.href}>{more.text}</Link>
    </p>
  );
  const words = (
    <button
      type="button"
      class="lrow-words"
      aria-expanded={open ? "true" : "false"}
      aria-controls={open ? id : undefined}
      onClick={toggle}
    >
      <span class="lrow-l1">
        {stateShown(state, props.grouped === true) && (
          <StateWord state={state} />
        )}
        {kind === "check" ? (
          <span class="lrow-headline">
            {phone ? fold.label : <span>{fold.label}</span>}
          </span>
        ) : (
          <Headline issue={lead} bare={phone} />
        )}
        {kind === "topic" && (
          <span class="lrow-count">{count(fold.count)}</span>
        )}
      </span>
      {phone ? (
        summary !== null &&
        summary !== "" && <span class="lrow-summary">{summary}</span>
      ) : (
        <span class="lrow-l2">
          <TypeWord issue={lead} />
          {summary !== null && summary !== "" && (
            <span class="lrow-summary">{summary}</span>
          )}
        </span>
      )}
    </button>
  );
  if (phone) {
    return (
      <li class="lrow" data-fold={fold.key}>
        <div class="lrow-main">
          {words}
          <PhoneMeta
            issue={lead}
            place={place}
            hours={activity.hours}
            present={activity.present}
            live={live}
            rate={rate}
          />
          {lines}
          {under}
        </div>
      </li>
    );
  }
  return (
    <li class="lrow" data-fold={fold.key}>
      <div class="lrow-main">
        <GroupCheck
          label={`Select ${label}`}
          rows={members}
          total={fold.count}
          more={
            rest > 0
              ? async () =>
                  // A row that says what was done is not ticked with the rest.
                  (await readFold(fold, lead, props.context.scope)).filter(
                    (r) => value?.done.has(r.id) !== true,
                  )
              : undefined
          }
        />
        {words}
        <PlaceColumn place={place} />
        <div class="lrow-activity">
          <Strip
            hours={activity.hours}
            present={activity.present}
            live={live}
          />
          <div class="lrow-counts">
            <span class="lrow-rate">{rate}</span>
            <span class="lrow-aside">{aside}</span>
          </div>
        </div>
        <div class="lrow-do">
          <Chevron
            open={open}
            label={label}
            controls={open ? id : undefined}
            onToggle={toggle}
          />
        </div>
      </div>
      {lines}
      {under}
    </li>
  );
}

// A group's head on one line: its tick box in the rows' tick column, then
// its name, count, what it means and its own action.
export function GroupHead(props: {
  id: string;
  name: string;
  count: number;
  line: string;
  select: ComponentChildren;
  action?: ComponentChildren;
  needs?: boolean;
}) {
  const phone = usePhone();
  const name = (
    <>
      {/* Focusable by script, for the head's jump links. */}
      <h2 id={props.id} tabIndex={-1}>
        {props.name}
      </h2>
      <span class="lhead-count">{plural(props.count, "issue")}</span>
    </>
  );
  // On a phone the head stacks, with no tick box, since nothing is ticked
  // there.
  if (phone) {
    return (
      <div class={props.needs === true ? "lhead needs" : "lhead"}>
        <div class="lhead-name">{name}</div>
        <span class="lhead-line">{props.line}</span>
        {props.action}
      </div>
    );
  }
  return (
    <div class={props.needs === true ? "lhead needs" : "lhead"}>
      {props.select}
      {name}
      <span class="lhead-line">{props.line}</span>
      {props.action}
    </div>
  );
}
