import { type ComponentChildren, createContext } from "preact";
import { useContext, useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView } from "../dashboard/dashboard";
import {
  hostWords,
  type Lane,
  type LaneMark,
  type LanesBody,
  lanesById,
  useLanes,
} from "../dashboard/hosts";
import { shades } from "../dashboard/lanes";
import { hostInitials } from "../dashboard/tiles";
import { count, kindName, plural, sourceLabel } from "../format";
import { byNetwork } from "../networks";
import { LearnMore } from "../learning-note";
import { Link, navigate, useQuery } from "../router";
import { Pattern } from "../pattern";
import { ConfirmBox } from "../settings/channels";
import { RunContext } from "../tab";
import { useToast } from "../toast";
import { issueState } from "../states";
import { StreamOptions, useSources } from "../streams";
import {
  Button,
  ErrorAlert,
  Fact,
  type Mark,
  messageOf,
  PageHead,
  Select as BaseSelect,
  State,
  useAction,
} from "../ui";
import { type IssueRow, LEVELS, relatedHref } from "./issue";
import { Headline, rowState, When } from "./row";
import {
  BUCKETS,
  type Bucket,
  bucketLine,
  type Card,
  type Cards,
  FIRST_ROWS,
  MORE_ROWS,
  Elsewhere,
  NeedsLine,
  titleSentence,
  TITLES,
  TodoCard,
} from "./todo";
import {
  BulkBar,
  type ListAction,
  ListActions,
  type ListActionsValue,
  outcomeText,
  RowActions,
  GroupCheck,
  RowCheck,
  runAction,
} from "./list-actions";

type Status = "open" | "resolved" | "all";

type Group = "todo" | "host" | "none";

type Filters = {
  status: Status;
  source: string;
  stream: string;
  q: string;
  // An observation, or a log pattern by its level; "" for every type.
  type: string;
  severity: string;
  // A host's issues of one topic, reached from a fold or the issue page.
  topic: string;
  group: Group;
};

type Fold = { key: string; label: string; count: number };

type Totals = {
  open: number;
  hosts: number;
  needs: number;
  can_wait: number;
  unread?: number;
  down?: number;
  suggested_ignores?: number;
  buckets?: Record<Bucket, number>;
  next_digest_ms?: number | null;
  types?: Record<string, number>;
};

type Page = {
  issues: IssueRow[];
  next: number | null;
  folds: Fold[];
  totals: Totals;
  // A read of one group: where its next page starts.
  cursor?: string | null;
  // Grouped by what to do: each group's rows, which `issues` joins.
  cards?: Cards;
  // The hub's clock when it answered.
  now_ms?: number;
  // How far the hub's clock is ahead of this browser's, worked out as the
  // answer came.
  offset?: number;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; page: Page };

// A row of the list: an issue, or the members of a fold on the page at the
// place of the first.
type Item =
  | { kind: "issue"; issue: IssueRow }
  | { kind: "fold"; fold: Fold; members: IssueRow[] };

// The choices of the filter sentence read in the middle of it, so they are
// written as its words.
const STATUSES: [Status, string][] = [
  ["open", "open"],
  ["resolved", "resolved"],
  ["all", "all"],
];

// The types in the order the chips show them, each as a chip names it.
const TYPES: [string, string][] = [
  ["observation", "Observations"],
  ["critical", "Critical"],
  ["error", "Errors"],
  ["warning", "Warnings"],
  ["info", "Info"],
  ["debug", "Debug"],
  ["other", "Other"],
];

const SEVERITIES: [string, string][] = [
  ["", "Any severity"],
  ["alert", "Alert"],
  ["digest", "Digest"],
  ["ignore", "Noise"],
];

const GROUPS: [Group, string][] = [
  ["todo", "by what to do"],
  ["host", "by host"],
  ["none", "not at all"],
];

const MARK_ORDER: Mark[] = ["down", "worse", "new", "quiet", "done"];
const TROUBLE: ReadonlySet<Mark> = new Set(["down", "worse", "new"]);

const PAGE_SIZE = 50;
// The most the hub lists at once, which reading the shown rows again keeps to.
const MAX_LIST = 200;
// The hours of a host's mini lane.
const MINI_HOURS = 24;
// How long the search waits for the owner to stop typing before it reads again.
const TYPING_MS = 300;
// The hub refuses a longer search.
const MAX_SEARCH = 100;

const NOUNS: Record<Status, string> = {
  open: "open issues",
  resolved: "resolved issues",
  all: "issues",
};

// The hub refuses a longer topic.
const MAX_TOPIC = 60;

// Counted in characters, as the hub counts them.
function topicOf(value: string | null): string {
  if (value === null) return "";
  // A pair of surrogates is one character to the hub.
  const length = value.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, "_").length;
  return length <= MAX_TOPIC ? value : "";
}

function oneOf(value: string | null, allowed: [string, string][]): string {
  return allowed.some(([v]) => v === value) ? (value ?? "") : "";
}

// Anything in the address the hub would refuse is read as no filter at all.
function filtersOf(query: URLSearchParams): Filters {
  const status = query.get("status");
  const source = query.get("source") ?? "";
  const stream = query.get("stream") ?? "";
  const q = query.get("q") ?? "";
  const group = query.get("group");
  return {
    status: status === "resolved" || status === "all" ? status : "open",
    source: /^[1-9]\d{0,15}$/.test(source) ? source : "",
    stream: /^[1-9]\d{0,15}$/.test(stream) ? stream : "",
    q: q.length <= MAX_SEARCH ? q : "",
    // An old address by kind keeps what it showed where it can.
    type:
      oneOf(query.get("type"), TYPES) ||
      (query.get("kind") === "observation" ? "observation" : ""),
    severity: oneOf(query.get("severity"), SEVERITIES),
    topic: topicOf(query.get("topic")),
    // An old address grouped by state reads as by what to do, which took
    // its place.
    group: group === "host" || group === "none" ? group : "todo",
  };
}

function address(filters: Filters): string {
  const query = new URLSearchParams();
  if (filters.status !== "open") query.set("status", filters.status);
  if (filters.source !== "") query.set("source", filters.source);
  if (filters.stream !== "") query.set("stream", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.type !== "") query.set("type", filters.type);
  if (filters.severity !== "") query.set("severity", filters.severity);
  if (filters.topic !== "") query.set("topic", filters.topic);
  if (filters.group !== "todo") query.set("group", filters.group);
  const search = query.toString();
  return search === "" ? "/issues" : `/issues?${search}`;
}

function request(
  filters: Filters,
  before: number | null,
  limit = PAGE_SIZE,
  bucket?: Bucket,
  after?: string | null,
): string {
  const query = new URLSearchParams({ status: filters.status });
  if (filters.source !== "") query.set("source_id", filters.source);
  if (filters.stream !== "") query.set("stream_id", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.type !== "") query.set("type", filters.type);
  if (filters.severity !== "") query.set("severity", filters.severity);
  if (filters.topic !== "") query.set("topic", filters.topic);
  query.set("limit", String(limit));
  if (before !== null) query.set("before_id", String(before));
  if (bucket !== undefined) query.set("bucket", bucket);
  if (after !== undefined && after !== null) query.set("after", after);
  return `/api/issues?${query.toString()}`;
}

// Grouped by what to do, the open issues are read group by group; resolved
// or every issue is a list of its own.
function todoMode(filters: Filters): boolean {
  return filters.group === "todo" && filters.status === "open";
}

function emptyCards(): Cards {
  const card = (): Card => ({
    rows: [],
    cursor: null,
    read: false,
    folds: [],
  });
  return {
    needs: card(),
    live: card(),
    wait: card(),
    stopped: card(),
    aside: card(),
  };
}

function unionFolds(...lists: Fold[][]): Fold[] {
  const byKey = new Map<string, Fold>();
  for (const fold of lists.flat()) byKey.set(fold.key, fold);
  return [...byKey.values()];
}

// The ticked rows in the order shown, then those read for a whole group.
function tickedRows(
  shown: IssueRow[],
  extra: ReadonlyMap<number, IssueRow>,
  selected: ReadonlySet<number>,
): IssueRow[] {
  const seen = new Set<number>();
  const out: IssueRow[] = [];
  for (const row of [...shown, ...extra.values()]) {
    if (selected.has(row.id) && !seen.has(row.id)) {
      seen.add(row.id);
      out.push(row);
    }
  }
  return out;
}

// Every open issue of a fold, those not on the page included: a topic's by
// its topic, a check's by its host's observations of that kind.
async function readFold(fold: Fold, lead: IssueRow): Promise<IssueRow[]> {
  const topical = fold.key.startsWith("topic:");
  const query = new URLSearchParams({
    status: "open",
    source_id: String(lead.source.id),
    limit: String(MAX_LIST),
  });
  if (topical) query.set("topic", lead.topic ?? "");
  else query.set("kind", "observation");
  const found = await api<Page>("GET", `/api/issues?${query.toString()}`);
  return topical
    ? found.issues
    : found.issues.filter((r) => r.fold === fold.key);
}

function pageOfCards(
  cards: Cards,
  folds: Fold[],
  totals: Totals,
  offset = 0,
): Page {
  return {
    issues: BUCKETS.flatMap((b) => cards[b].rows),
    next: null,
    folds,
    totals,
    cards,
    offset,
  };
}

function offsetOf(page: Page): number {
  return page.now_ms === undefined ? 0 : page.now_ms - Date.now();
}

// One group to a depth, as many pages as the hub's limit on one read needs.
async function readCard(
  filters: Filters,
  bucket: Bucket,
  depth: number,
  signal: AbortSignal,
): Promise<{ card: Card; last: Page }> {
  const rows: IssueRow[] = [];
  let folds: Fold[] = [];
  let cursor: string | null = null;
  let last: Page;
  do {
    last = await api<Page>(
      "GET",
      request(
        filters,
        null,
        Math.min(MAX_LIST, Math.max(1, depth - rows.length)),
        bucket,
        cursor,
      ),
      undefined,
      signal,
    );
    const seen = new Set(rows.map((r) => r.id));
    rows.push(...last.issues.filter((r) => !seen.has(r.id)));
    folds = unionFolds(folds, last.folds);
    cursor = last.cursor ?? null;
  } while (cursor !== null && rows.length < depth);
  return { card: { rows, cursor, read: true, folds }, last };
}

// Each group asked for is read to the depth given, at once; one not asked
// for keeps what it had.
async function readCards(
  filters: Filters,
  depth: Partial<Record<Bucket, number>>,
  signal: AbortSignal,
  had: Cards = emptyCards(),
): Promise<Page> {
  const wanted = BUCKETS.filter((b) => depth[b] !== undefined);
  const read = await Promise.all(
    wanted.map((b) => readCard(filters, b, depth[b] ?? FIRST_ROWS, signal)),
  );
  const cards: Cards = { ...had };
  wanted.forEach((b, i) => {
    const found = read[i];
    if (found !== undefined) cards[b] = found.card;
  });
  const [first] = read;
  if (first === undefined) throw new Error("No group was read.");
  return pageOfCards(
    cards,
    unionFolds(...read.map((r) => r.card.folds)),
    first.last.totals,
    offsetOf(first.last),
  );
}

function narrowed(filters: Filters): boolean {
  return (
    filters.source !== "" ||
    filters.stream !== "" ||
    filters.q !== "" ||
    filters.type !== "" ||
    filters.severity !== "" ||
    filters.topic !== ""
  );
}

function totalsSentence(totals: Totals): string {
  const needs = totals.needs === 1 ? "needs" : "need";
  return (
    `${count(totals.open)} open on ${plural(totals.hosts, "host")}. ` +
    `${count(totals.needs)} ${needs} attention and ` +
    `${count(totals.can_wait)} can wait.`
  );
}

// A fold the hub counted takes the place of its first member on the page; a
// member of a kind too few to fold is an issue like any other.
function itemsOf(issues: IssueRow[], folds: Fold[]): Item[] {
  const known = new Map(folds.map((fold) => [fold.key, fold]));
  const placed = new Map<string, IssueRow[]>();
  const items: Item[] = [];
  for (const issue of issues) {
    const fold = issue.fold === null ? undefined : known.get(issue.fold);
    if (fold === undefined) {
      items.push({ kind: "issue", issue });
      continue;
    }
    const members = placed.get(fold.key);
    if (members !== undefined) {
      members.push(issue);
      continue;
    }
    const first = [issue];
    placed.set(fold.key, first);
    items.push({ kind: "fold", fold, members: first });
  }
  return items;
}

function leadOf(item: Item): IssueRow {
  return item.kind === "issue" ? item.issue : worstOf(item.members);
}

// The member whose state matters most, which a fold is grouped and marked by,
// so that a serious issue is never put away under a quieter heading.
function worstOf(members: IssueRow[]): IssueRow {
  const rank = (issue: IssueRow) => MARK_ORDER.indexOf(issueState(issue)[0]);
  return members.reduce((worst, issue) =>
    rank(issue) < rank(worst) ? issue : worst,
  );
}

function keyOf(item: Item): string {
  return item.kind === "issue" ? String(item.issue.id) : item.fold.key;
}

function Select(props: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
  // Set as text inside the filter sentence rather than as a field.
  inline?: boolean;
}) {
  const id = useId();
  return (
    <>
      <label class="sr" for={id}>
        {props.label}
      </label>
      <BaseSelect
        id={id}
        inline={props.inline === true}
        value={props.value}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        {props.options.map(([value, label]) => (
          <option key={value} value={value}>
            {label}
          </option>
        ))}
      </BaseSelect>
    </>
  );
}

function StreamSelect(props: {
  value: string;
  sources: SourceView[] | null;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const known = (props.sources ?? []).some((source) =>
    source.streams.some((stream) => String(stream.id) === props.value),
  );
  return (
    <>
      <label class="sr" for={id}>
        Stream
      </label>
      <BaseSelect
        id={id}
        value={props.value}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        <option value="">Every stream</option>
        {/* A stream in the address that the list does not have yet is still chosen. */}
        {props.value !== "" && !known && (
          <option value={props.value}>Stream {props.value}</option>
        )}
        {props.sources !== null && <StreamOptions sources={props.sources} />}
      </BaseSelect>
    </>
  );
}

// A slash anywhere on the page, outside a field, goes to the search; a
// key meant for text or for the browser is left alone.
function typing(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return (
    target.closest(
      'input, select, textarea, [contenteditable]:not([contenteditable="false"])',
    ) !== null
  );
}

function SearchField(props: {
  value: string;
  onChange: (value: string) => void;
}) {
  const id = useId();
  const field = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(props.value);
  // The latest handler, so that a filter chosen while the owner types is not undone.
  const onChange = useRef(props.onChange);
  onChange.current = props.onChange;
  // The address changes it too, when the filters are cleared; what was typed since is kept.
  useEffect(() => {
    if (props.value !== text.trim()) setText(props.value);
  }, [props.value]);
  useEffect(() => {
    if (text.trim() === props.value) return;
    const timer = window.setTimeout(() => {
      onChange.current(text.trim());
    }, TYPING_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, [text]);
  useEffect(() => {
    function key(event: KeyboardEvent) {
      if (event.key !== "/" || event.defaultPrevented) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (typing(event.target)) return;
      event.preventDefault();
      field.current?.focus();
    }
    document.addEventListener("keydown", key);
    return () => {
      document.removeEventListener("keydown", key);
    };
  }, []);
  return (
    <div class="searchbox">
      <svg
        class="icon"
        width="16"
        height="16"
        viewBox="0 0 16 16"
        fill="none"
        stroke="currentColor"
        stroke-width="1.6"
        stroke-linecap="round"
        aria-hidden="true"
        focusable="false"
      >
        <circle cx="7" cy="7" r="4.5" />
        <path d="M10.5 10.5L14 14" />
      </svg>
      <label class="sr" for={id}>
        Search
      </label>
      <input
        ref={field}
        id={id}
        type="search"
        placeholder="Search titles"
        aria-keyshortcuts="/"
        maxLength={MAX_SEARCH}
        spellcheck={false}
        autocapitalize="off"
        value={text}
        onInput={(event) => {
          setText(event.currentTarget.value);
        }}
      />
      <kbd aria-hidden="true">/</kbd>
    </div>
  );
}

// Open when the address holds one of its filters, and as the owner leaves it.
function MoreFilters(props: { set: boolean; children: ComponentChildren }) {
  const [open, setOpen] = useState(props.set);
  useEffect(() => {
    if (props.set) setOpen(true);
  }, [props.set]);
  return (
    <details
      class="more-filters"
      open={open}
      onToggle={(event) => {
        setOpen(event.currentTarget.open);
      }}
    >
      <summary>More filters</summary>
      <div class="more">{props.children}</div>
    </details>
  );
}

function Empty(props: { filters: Filters }) {
  const { filters } = props;
  const noun = NOUNS[filters.status];
  if (!narrowed(filters)) {
    return (
      <div class="surface">
        <p class="empty">No {noun}.</p>
      </div>
    );
  }
  return (
    <div class="surface">
      <p class="empty">
        <span>No {noun} match these filters.</span>
        <Link
          href={address({
            ...filters,
            source: "",
            stream: "",
            q: "",
            type: "",
            severity: "",
            topic: "",
          })}
        >
          Clear the filters
        </Link>
      </p>
    </div>
  );
}

function kindText(issue: IssueRow): string {
  if (issue.kind === "observation") {
    return issue.hard_rule ? "Hard rule" : "Observation";
  }
  return (issue.level === null ? undefined : LEVELS[issue.level]) ?? "Log";
}

// The type a row's tag is tinted by, as the hub names types.
const LEVEL_TYPES: Record<number, string> = {
  50: "critical",
  40: "error",
  30: "warning",
  20: "info",
  10: "debug",
};

function typeOf(issue: IssueRow): string {
  if (issue.kind === "observation") return "observation";
  return (
    (issue.level === null ? undefined : LEVEL_TYPES[issue.level]) ?? "other"
  );
}

// The types the hub counted, each a chip; one pressed narrows the list to
// it, and All takes the narrowing off.
function TypeChips(props: {
  value: string;
  counts: Record<string, number> | undefined;
  onChange: (type: string) => void;
}) {
  if (props.counts === undefined) return null;
  const counts = props.counts;
  const all = Object.values(counts).reduce((a, b) => a + b, 0);
  const shown = TYPES.filter(
    ([type]) => (counts[type] ?? 0) > 0 || type === props.value,
  );
  return (
    <div class="type-chips" role="group" aria-label="Type">
      <button
        type="button"
        class="chip"
        aria-pressed={props.value === "" ? "true" : "false"}
        onClick={() => {
          props.onChange("");
        }}
      >
        All <span class="n">{count(all)}</span>
      </button>
      {shown.map(([type, label]) => (
        <button
          key={type}
          type="button"
          class="chip"
          aria-pressed={props.value === type ? "true" : "false"}
          onClick={() => {
            props.onChange(type);
          }}
        >
          <span class={`type-tag type-${type}`}>{label}</span>{" "}
          <span class="n">{count(counts[type] ?? 0)}</span>
        </button>
      ))}
    </div>
  );
}

// Without a stream an issue is about the host, or the Home Assistant
// instance, as a whole.
function streamText(issue: IssueRow, kinds: Map<number, string>): string {
  if (issue.stream !== null) return issue.stream.name;
  return kinds.get(issue.source.id) === "home_assistant"
    ? "the whole instance"
    : "the whole host";
}

type RowContext = {
  kinds: Map<number, string>;
  // Under a host heading the row need not name the host again.
  named: boolean;
  now: number;
};

function Where(props: { issue: IssueRow; context: RowContext }) {
  const { issue, context } = props;
  const host = sourceLabel(
    context.kinds.get(issue.source.id),
    issue.source.name,
  );
  return (
    <span class="where">
      {!context.named && <b title={host}>{host}</b>}
      <span>{streamText(issue, context.kinds)}</span>
    </span>
  );
}

// The second line of a row: how it stands, where it is and what it is.
function Under(props: {
  issue: IssueRow;
  context: RowContext;
  state: [Mark, string];
}) {
  return (
    <span class="m">
      <State mark={props.state[0]}>{props.state[1]}</State>
      <Where issue={props.issue} context={props.context} />
      <span class={`kind type-tag type-${typeOf(props.issue)}`}>
        {kindText(props.issue)}
      </span>
    </span>
  );
}

// How many rows the list shows, which an issue opened from it keeps for the
// way back.
const Shown = createContext(0);

// Grouped by what to do, how many rows each group showed, Set aside only
// once it was opened.
type Depths = Partial<Record<Bucket, number>>;

type Place = { scroll: number; rows: number; cards?: Depths };

function depthsOf(value: unknown): Depths | undefined {
  if (typeof value !== "object" || value === null) return undefined;
  const found: Depths = {};
  for (const bucket of BUCKETS) {
    const n = (value as Record<string, unknown>)[bucket];
    if (typeof n === "number" && Number.isInteger(n) && n >= 0) {
      found[bucket] = Math.min(MAX_BULK, Math.max(FIRST_ROWS, n));
    }
  }
  return found;
}

function placeOf(state: unknown): Place | null {
  if (typeof state !== "object" || state === null) return null;
  const { scroll, rows, cards } = state as Partial<Place>;
  return typeof scroll === "number" && typeof rows === "number"
    ? { scroll, rows, cards: depthsOf(cards) }
    : null;
}

// The depth each group read shows, for the way back.
const ShownCards = createContext<Depths | undefined>(undefined);

function depthsShown(cards: Cards): Depths {
  return Object.fromEntries(
    BUCKETS.filter((b) => cards[b].read).map((b) => [b, cards[b].rows.length]),
  );
}

function stateObject(state: unknown): Record<string, unknown> {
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

// The place is used once: left in the entry it would bring back an old offset
// and row count after a later visit by another way.
function dropPlace() {
  const rest = { ...stateObject(window.history.state) };
  delete rest.scroll;
  delete rest.rows;
  window.history.replaceState(rest, "");
}

// The list's own entry keeps where it was; the issue's entry, where it came
// from.
function keepPlace(rows: number, cards?: Depths) {
  const state: unknown = window.history.state;
  window.history.replaceState(
    {
      ...(typeof state === "object" && state !== null ? state : {}),
      scroll: window.scrollY,
      rows,
      ...(cards === undefined ? {} : { cards }),
    },
    "",
  );
}

function IssueLink(props: {
  issue: IssueRow;
  context: RowContext;
  nested?: boolean;
}) {
  const { issue, context } = props;
  const nested = props.nested === true;
  const [mark, word] = rowState(issue);
  const rows = useContext(Shown);
  const cards = useContext(ShownCards);
  const titleId = useId();
  return (
    <li
      class={nested ? "irow-item nested" : "irow-item"}
      data-issue={String(issue.id)}
    >
      <RowCheck issue={issue} />
      <Link
        class={nested ? "irow nested" : "irow"}
        href={`/issues/${String(issue.id)}`}
        state={{ from: window.location.pathname + window.location.search }}
        onClick={(event) => {
          if (event.button === 0 && !event.metaKey && !event.ctrlKey) {
            keepPlace(rows, cards);
          }
        }}
      >
        <span class="irow-words">
          <span class="t">
            <Headline issue={issue} id={titleId} />
            {issue.muted && <Fact>Muted</Fact>}
          </span>
          {issue.summary !== null && <span class="s">{issue.summary}</span>}
          {!nested && (
            <Under issue={issue} context={context} state={[mark, word]} />
          )}
        </span>
        <span class="c">
          <When rows={[issue]} now={context.now} seen={issue.count} />
        </span>
      </Link>
      <RowActions issue={issue} describedBy={titleId} />
    </li>
  );
}

// One row for the fold, which opens in place to its members on the page and
// says where the rest are.
function FoldRows(props: {
  fold: Fold;
  members: IssueRow[];
  context: RowContext;
}) {
  const { fold, members, context } = props;
  const [open, setOpen] = useState(() =>
    openFolds(window.history.state).includes(fold.key),
  );
  const id = useId();
  const lead = worstOf(members);
  const state = rowState(lead);
  const topical = fold.key.startsWith("topic:");
  const rest = fold.count - members.length;
  const summary = members.find((m) => m.summary !== null)?.summary ?? null;
  return (
    <li class="irow-item fold-item">
      <GroupCheck
        label={`Select all ${count(fold.count)} in ${fold.label}`}
        rows={members}
        total={fold.count}
        more={rest > 0 ? () => readFold(fold, lead) : undefined}
      />
      <button
        type="button"
        class="irow fold-row"
        aria-expanded={open}
        aria-controls={id}
        onClick={() => {
          setOpen(!open);
          keepFold(fold.key, !open);
        }}
      >
        <span class="irow-words">
          <span class="t">
            <span class="tw" aria-hidden="true" />
            <span class="title headline">{fold.label}</span>
            <span class="count">{count(fold.count)}</span>
          </span>
          {topical && (
            <span class="s">
              {`${count(fold.count)} related issues.`}
              {summary !== null && ` ${summary}`}
            </span>
          )}
          <span class="m">
            <State mark={state[0]}>{state[1]}</State>
            <Where issue={lead} context={context} />
            <span class="kind">
              {topical ? "Related issues" : "Observation"}
            </span>
          </span>
        </span>
        <span class="c">
          <When rows={members} now={context.now} />
        </span>
      </button>
      <ul id={id} class="rows" hidden={!open}>
        {members.map((member) => (
          <IssueLink key={member.id} issue={member} context={context} nested />
        ))}
        {rest > 0 && (
          <li>
            <Link
              class="irow nested rest"
              href={
                topical
                  ? relatedHref(lead)
                  : `/issues?source=${String(lead.source.id)}&type=observation&group=none`
              }
            >
              <span class="irow-words">
                <span class="t">
                  {topical
                    ? `and ${count(rest)} more related`
                    : `and ${count(rest)} more of the same kind`}
                </span>
              </span>
            </Link>
          </li>
        )}
      </ul>
    </li>
  );
}

function ItemRows(props: { items: Item[]; context: RowContext }) {
  return (
    <ul class="rows">
      {props.items.map((item) =>
        item.kind === "issue" ? (
          <IssueLink
            key={keyOf(item)}
            issue={item.issue}
            context={props.context}
          />
        ) : (
          <FoldRows
            key={keyOf(item)}
            fold={item.fold}
            members={item.members}
            context={props.context}
          />
        ),
      )}
    </ul>
  );
}

type Host = {
  id: number;
  name: string;
  network: string | null;
  kind: string | null;
  state: [Mark, string] | null;
  open: number;
  lane: Lane | null;
  items: Item[];
};

function hostsOf(
  items: Item[],
  sources: SourceView[] | null,
  lanes: LanesBody | null,
): Host[] {
  const known = new Map((sources ?? []).map((s) => [s.id, s]));
  const byId = lanesById(lanes);
  const hosts = new Map<number, Host>();
  for (const item of items) {
    const { source } = leadOf(item);
    let host = hosts.get(source.id);
    if (host === undefined) {
      const view = known.get(source.id);
      // A host the sources list does not have yet still gets its heading.
      host = {
        id: source.id,
        name: view?.name ?? source.name,
        network: view?.network ?? null,
        kind: view?.kind ?? null,
        state: view === undefined ? null : hostWords(view, byId.get(source.id)),
        open: view?.open_issues ?? 0,
        lane: byId.get(source.id) ?? null,
        items: [],
      };
      hosts.set(source.id, host);
    }
    host.items.push(item);
  }
  return [...hosts.values()];
}

function cellClass(shade: number | null, mark: LaneMark | null): string {
  if (mark !== null) return mark;
  return shade === null ? "none" : `s${String(shade)}`;
}

// The host's last day, drawn as the overview's lanes are and as short.
function MiniLane(props: { lane: Lane }) {
  const events = props.lane.events.slice(-MINI_HOURS);
  const marks = props.lane.marks.slice(-MINI_HOURS);
  const shaded = shades(events);
  return (
    <span class="cells mini" aria-hidden="true">
      {Array.from({ length: MINI_HOURS - events.length }, (_, i) => (
        <i key={`pad-${String(i)}`} class="none" />
      ))}
      {shaded.map((shade, i) => (
        <i key={i} class={cellClass(shade, marks[i] ?? null)} />
      ))}
    </span>
  );
}

// The tile's dot says how the host is held: amber for what needs attention,
// red for a host out of reach or a hard rule, none when it is quiet.
function tone(mark: Mark | undefined): string {
  if (mark === "down") return "down";
  return mark !== undefined && TROUBLE.has(mark) ? "attn" : "off";
}

function HostGroup(props: { host: Host; level: 2 | 3; context: RowContext }) {
  const { host } = props;
  const Heading = props.level === 2 ? "h2" : "h3";
  const id = useId();
  return (
    <section class="surface igroup" aria-labelledby={id}>
      <div class="ig-head">
        <span class={`tile ${tone(host.state?.[0])}`} aria-hidden="true">
          {hostInitials(host.name)}
        </span>
        <div class="ig-name">
          <Heading id={id}>
            <Link href={`/hosts/${String(host.id)}`}>{host.name}</Link>
          </Heading>
          {host.kind !== null && <span class="dim">{kindName(host.kind)}</span>}
        </div>
        {host.lane !== null && <MiniLane lane={host.lane} />}
        {host.state !== null && (
          <span class={`state ${host.state[0]}`}>
            {`${host.state[1]} · ${count(host.open)} open`}
          </span>
        )}
      </div>
      <ItemRows items={host.items} context={props.context} />
    </section>
  );
}

function ByHost(props: {
  items: Item[];
  sources: SourceView[] | null;
  lanes: LanesBody | null;
  context: RowContext;
}) {
  const hosts = hostsOf(props.items, props.sources, props.lanes);
  const groups = byNetwork(hosts, (h) =>
    TROUBLE.has((h.state ?? ["quiet", ""])[0]),
  );
  const named = groups.some((g) => g.network !== null);
  if (!named) {
    return (
      <>
        {(groups[0]?.hosts ?? []).map((host) => (
          <HostGroup
            key={host.id}
            host={host}
            level={2}
            context={props.context}
          />
        ))}
      </>
    );
  }
  return (
    <>
      {groups.map((group) => (
        <section key={group.network ?? ""} class="net-group">
          <div class="net">
            <h2>{group.network ?? "No network"}</h2>
            <span>{plural(group.hosts.length, "host")}</span>
          </div>
          {group.hosts.map((host) => (
            <HostGroup
              key={host.id}
              host={host}
              level={3}
              context={props.context}
            />
          ))}
        </section>
      ))}
    </>
  );
}

// The filters in the address now, which an action that ends after the owner
// changed them must read rather than those it began under.
function currentFilters(): Filters {
  return filtersOf(new URLSearchParams(window.location.search));
}

// What a read depends on: everything but the grouping, which is the page's own.
function readKey(filters: Filters): string {
  return address({ ...filters, group: todoMode(filters) ? "todo" : "none" });
}

function relatedText(n: number): string {
  return n === 1
    ? "1 related issue is still open."
    : `${count(n)} related issues are still open.`;
}

// Where the focus goes once the rows are read again after an action.
type Refocus = {
  scope: "row" | "bulk";
  id: number;
  index: number;
  mute: boolean;
};

function rowItems(): HTMLElement[] {
  return Array.from(document.querySelectorAll<HTMLElement>("li.irow-item"));
}

function applyRefocus(want: Refocus) {
  const items = rowItems();
  const same = items.find((li) => li.dataset.issue === String(want.id));
  if (same !== undefined && want.scope === "row") {
    const target = want.mute
      ? same.querySelector<HTMLElement>('[data-action="mute"]')
      : same.querySelector<HTMLElement>("input[type=checkbox]");
    target?.focus();
    return;
  }
  const active = document.activeElement;
  if (
    want.scope === "bulk" &&
    active !== null &&
    active !== document.body &&
    active.isConnected
  ) {
    return;
  }
  const next = items[Math.min(want.index, items.length - 1)];
  const box = next?.querySelector<HTMLElement>("input[type=checkbox]");
  if (box !== undefined && box !== null) box.focus();
  else document.querySelector<HTMLElement>(".issue-list .result")?.focus();
}

export function IssueList(props: { onNeeds?: (n: number) => void }) {
  const query = useQuery();
  const filters = filtersOf(query);
  // The grouping is the page's own, so a change of it reads nothing again.
  const key = readKey(filters);
  // Read again after an action, so the hosts' words and counts stay true.
  const [sourcesRead, setSourcesRead] = useState(0);
  const sources = useSources(sourcesRead);
  // For each host's words and its mini lane.
  const { lanes } = useLanes(MINI_HOURS);
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [result, setResult] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const [acting, setActing] = useState(false);
  const [failures, setFailures] = useState<ReadonlyMap<number, string>>(
    new Map(),
  );
  const refocus = useRef<Refocus | null>(null);
  // A resolved row's related issues still open, offered for resolving too.
  const [offer, setOffer] = useState<IssueRow | null>(null);
  // A group being cleared at once, read whole and waiting for the owner's
  // word.
  const [clearing, setClearing] = useState<Clearing | null>(null);
  // The rows' menus and confirms open now.
  const [menus, setMenus] = useState<ReadonlySet<string>>(new Set());
  // Rows read only so that a whole group could be ticked.
  const [extra, setExtra] = useState<ReadonlyMap<number, IssueRow>>(new Map());
  // The hub's read each group was last read after.
  const readRuns = useRef<Partial<Record<Bucket, number | null>>>({});
  const runNow = useRef<number | null>(null);
  const actingNow = useRef(false);
  const ticked = useRef(false);
  // The rows shown as they are now, for an action that ends after a render.
  const shownNow = useRef<Shown>({ kind: "loading" });
  const toast = useToast();
  const more = useAction();
  const reading = useRef<AbortController | null>(null);
  const paging = useRef<AbortController | null>(null);
  const first = useRef(true);
  // Coming back from an issue: the rows that were shown and where.
  const back = useRef(placeOf(window.history.state));

  function markRead(page: Page) {
    if (page.cards === undefined) return;
    for (const bucket of BUCKETS) {
      if (page.cards[bucket].read) readRuns.current[bucket] = runNow.current;
    }
  }

  async function load() {
    reading.current?.abort();
    // A next page asked for under other filters must not land under these.
    paging.current?.abort();
    const controller = new AbortController();
    reading.current = controller;
    const quiet = actingNow.current;
    setShown({ kind: "loading" });
    try {
      const place = first.current ? back.current : null;
      const limit =
        place === null
          ? PAGE_SIZE
          : Math.min(MAX_LIST, Math.max(PAGE_SIZE, place.rows));
      const page = todoMode(filters)
        ? await readCards(
            filters,
            place?.cards ?? {
              needs: FIRST_ROWS,
              live: FIRST_ROWS,
              wait: FIRST_ROWS,
              stopped: FIRST_ROWS,
            },
            controller.signal,
          )
        : await api<Page>(
            "GET",
            request(filters, null, limit),
            undefined,
            controller.signal,
          ).then((p) => ({ ...p, offset: offsetOf(p) }));
      if (controller.signal.aborted) return;
      markRead(page);
      setShown({ kind: "shown", page });
      // An action's outcome is what the owner is waiting to hear: a read that
      // began while one ran does not talk over it.
      if (!first.current && !quiet) {
        setResult(`${plural(page.issues.length, "issue")} shown.`);
      }
      first.current = false;
    } catch (caught) {
      if (!controller.signal.aborted) {
        setShown({ kind: "failed", message: messageOf(caught) });
      }
    }
  }

  useEffect(() => {
    setResult(null);
    // Ticked rows belong to the filters they were ticked under.
    setSelected(new Set());
    setFailures(new Map());
    setOffer(null);
    void load();
  }, [key]);

  // Kept in step as it is drawn, since a click can come before the effects
  // of the render that drew it.
  shownNow.current = shown;

  useEffect(() => {
    if (shown.kind === "shown") props.onNeeds?.(shown.page.totals.needs);
    const want = refocus.current;
    if (shown.kind !== "shown" || want === null) return;
    refocus.current = null;
    applyRefocus(want);
  }, [shown]);

  // After an action, the rows shown are read again in place, as many as were
  // shown, so that groups, counts and states are the hub's and the place in
  // the list is kept.
  async function refresh() {
    const now = shownNow.current;
    const rows = now.kind === "shown" ? now.page.issues.length : 0;
    paging.current?.abort();
    const controller = new AbortController();
    reading.current?.abort();
    reading.current = controller;
    const limit = Math.min(MAX_LIST, Math.max(PAGE_SIZE, rows));
    const filtersNow = currentFilters();
    try {
      const cards = now.kind === "shown" ? now.page.cards : undefined;
      const page =
        todoMode(filtersNow) && cards !== undefined
          ? await readCards(
              filtersNow,
              Object.fromEntries(
                BUCKETS.filter((b) => cards[b].read).map((b) => [
                  b,
                  Math.max(FIRST_ROWS, cards[b].rows.length),
                ]),
              ),
              controller.signal,
              cards,
            )
          : await api<Page>(
              "GET",
              request(filtersNow, null, limit),
              undefined,
              controller.signal,
            ).then((p) => ({ ...p, offset: offsetOf(p) }));
      if (!controller.signal.aborted) {
        markRead(page);
        setShown({ kind: "shown", page });
      }
    } catch (caught) {
      if (!controller.signal.aborted) toast(messageOf(caught));
    }
  }

  async function act(
    targets: IssueRow[],
    action: ListAction,
    scope: "row" | "bulk",
    // Left out before the action began, said with its outcome.
    skipped = 0,
  ) {
    if (acting) return;
    const lead = targets[0];
    if (lead === undefined) {
      if (skipped > 0) setResult(`${count(skipped)} skipped.`);
      return;
    }
    // The filters the owner sees when the action ends are the ones read; one
    // changed meanwhile has started its own read.
    const startedUnder = readKey(currentFilters());
    setActing(true);
    actingNow.current = true;
    setResult(null);
    setFailures(new Map());
    setOffer(null);
    try {
      const outcome = await runAction(targets, action);
      outcome.skipped += skipped;
      const text = outcomeText(action, outcome);
      setResult(text);
      // What a resolve closed can be opened again from the toast.
      const undone = outcome.done;
      const resolvedSome = action.kind === "resolve" && undone.length > 0;
      toast(
        text,
        resolvedSome
          ? () => {
              void act(undone, { kind: "reopen" }, "bulk");
            }
          : undefined,
        {
          announce: false,
          // A reason given after the resolve, kept with each it resolved.
          ...(resolvedSome
            ? {
                reason: async (why: string) => {
                  for (const issue of undone) {
                    await api(
                      "POST",
                      `/api/issues/${String(issue.id)}/reason`,
                      {
                        reason: why,
                      },
                    );
                  }
                  return "Reason kept.";
                },
              }
            : {}),
        },
      );
      setFailures(new Map(outcome.failed.map((f) => [f.issue.id, f.message])));
      // What failed stays ticked, to be tried again or looked at.
      const failed = new Set(outcome.failed.map((f) => f.issue.id));
      const acted = new Set(
        targets.map((t) => t.id).filter((id) => !failed.has(id)),
      );
      setSelected((now) => new Set([...now].filter((id) => !acted.has(id))));
      setSourcesRead((n) => n + 1);
      // Offered once the list is read again, so that it can be pressed at once.
      const offered =
        scope === "row" &&
        action.kind === "resolve" &&
        outcome.done.length > 0 &&
        lead.related > 0 &&
        lead.topic !== null &&
        lead.topic !== "";
      if (readKey(currentFilters()) !== startedUnder) return;
      refocus.current = {
        scope,
        id: lead.id,
        index: Math.max(
          0,
          rowItems().findIndex((li) => li.dataset.issue === String(lead.id)),
        ),
        mute: action.kind === "mute",
      };
      await refresh();
      if (offered) {
        setOffer(lead);
        // Said with the outcome, since a bar appearing is not heard.
        setResult(`${text} ${relatedText(lead.related)}`);
      }
    } finally {
      setActing(false);
      actingNow.current = false;
    }
  }

  // Every related issue still open, whatever page it is on, resolved as one
  // action of the list.
  async function resolveRelated(issue: IssueRow) {
    const query = new URLSearchParams({
      status: "open",
      source_id: String(issue.source.id),
      topic: issue.topic ?? "",
      limit: String(MAX_LIST),
    });
    try {
      const found = await api<Page>("GET", `/api/issues?${query.toString()}`);
      await act(found.issues, { kind: "resolve" }, "bulk");
    } catch (caught) {
      setResult(messageOf(caught));
    }
  }

  const actions: ListActionsValue = {
    selected,
    busy: acting,
    failures,
    act,
    selectAll: (rows, loadMore) => {
      ticked.current = true;
      const ids = rows.map((r) => r.id);
      const every = ids.length > 0 && ids.every((id) => selected.has(id));
      setSelected((now) => {
        const next = new Set(now);
        for (const id of ids) {
          if (every && loadMore === undefined) next.delete(id);
          else next.add(id);
        }
        return next;
      });
      if (loadMore === undefined) return;
      void loadMore().then(
        (found) => {
          setExtra(
            (now) => new Map([...now, ...found.map((r) => [r.id, r] as const)]),
          );
          ticked.current = true;
          setSelected((now) => new Set([...now, ...found.map((r) => r.id)]));
        },
        (caught: unknown) => {
          setResult(messageOf(caught));
        },
      );
    },
    opened: (menu, isOpen) => {
      setMenus((now) => {
        if (now.has(menu) === isOpen) return now;
        const next = new Set(now);
        if (isOpen) next.add(menu);
        else next.delete(menu);
        return next;
      });
    },
    // From the selection as it is, not as it was drawn, so that ticks given
    // before the next render all count.
    toggle: (id) => {
      ticked.current = true;
      setSelected((now) => {
        const next = new Set(now);
        if (!next.delete(id)) next.add(id);
        return next;
      });
    },
  };

  // A tick is announced with the count it leaves; an action's own sentence
  // is not overwritten by the unticking it does.
  useEffect(() => {
    if (!ticked.current) return;
    ticked.current = false;
    setResult(selected.size === 0 ? null : `${count(selected.size)} selected.`);
  }, [selected]);

  useEffect(() => {
    const place = back.current;
    if (shown.kind !== "shown" || place === null) return;
    back.current = null;
    dropPlace();
    window.scrollTo(0, place.scroll);
  }, [shown]);

  useEffect(
    () => () => {
      reading.current?.abort();
      paging.current?.abort();
    },
    [],
  );

  // A page left open stays true: it reads again after each of the hub's
  // reads and when the tab comes back, but never under the owner's hand.
  const run = useContext(RunContext);
  const waiting = useRef(false);
  const holding =
    selected.size > 0 || acting || clearing !== null || menus.size > 0;
  function again() {
    if (shownNow.current.kind !== "shown") return;
    if (holding) waiting.current = true;
    else void refresh();
  }
  const lastRun = run?.lastMs ?? null;
  runNow.current = lastRun;
  const seenRun = useRef(lastRun);
  useEffect(() => {
    if (lastRun === seenRun.current) return;
    seenRun.current = lastRun;
    again();
  }, [lastRun]);
  useEffect(() => {
    function back() {
      if (document.visibilityState !== "hidden") again();
    }
    window.addEventListener("focus", back);
    return () => {
      window.removeEventListener("focus", back);
    };
  });
  useEffect(() => {
    if (holding || !waiting.current) return;
    waiting.current = false;
    void refresh();
  }, [holding]);

  function choose(change: Partial<Filters>) {
    navigate(address({ ...filters, ...change }), { replace: true });
  }

  function loadMore(page: Page) {
    if (page.next === null) return;
    const before = page.next;
    setResult(null);
    const controller = new AbortController();
    paging.current = controller;
    void more.run(async () => {
      let next: Page;
      try {
        next = await api<Page>(
          "GET",
          request(filters, before),
          undefined,
          controller.signal,
        );
      } catch (caught) {
        if (controller.signal.aborted) return;
        throw caught;
      }
      if (controller.signal.aborted) return;
      setShown({
        kind: "shown",
        page: {
          ...next,
          issues: [...page.issues, ...next.issues],
        },
      });
      setResult(
        `${plural(next.issues.length, "more issue", "more issues")} shown.`,
      );
    });
  }

  // One group's next rows, after the last it showed. Once the hub has read
  // again since the group was read, the group is read afresh to its new depth
  // instead, so that a row a pass moved is neither missed nor shown twice; a
  // row shown here leaves any other group it was still shown in.
  function moreOf(bucket: Bucket, opening = false) {
    const now = shownNow.current;
    if (now.kind !== "shown" || now.page.cards === undefined) return;
    const had = now.page.cards[bucket];
    if (!opening && had.cursor === null) return;
    const afresh = !opening && readRuns.current[bucket] !== lastRun;
    setResult(null);
    const controller = new AbortController();
    paging.current = controller;
    void more.run(async () => {
      let card: Card;
      let last: Page;
      try {
        if (afresh || opening) {
          ({ card, last } = await readCard(
            filters,
            bucket,
            opening ? FIRST_ROWS : had.rows.length + MORE_ROWS,
            controller.signal,
          ));
        } else {
          last = await api<Page>(
            "GET",
            request(filters, null, MORE_ROWS, bucket, had.cursor),
            undefined,
            controller.signal,
          );
          const seen = new Set(had.rows.map((r) => r.id));
          card = {
            rows: [...had.rows, ...last.issues.filter((r) => !seen.has(r.id))],
            cursor: last.cursor ?? null,
            read: true,
            folds: unionFolds(had.folds, last.folds),
          };
        }
      } catch (caught) {
        if (controller.signal.aborted) return;
        throw caught;
      }
      const latest = shownNow.current;
      if (
        controller.signal.aborted ||
        latest.kind !== "shown" ||
        latest.page.cards === undefined
      ) {
        return;
      }
      readRuns.current[bucket] = lastRun;
      const here = new Set(card.rows.map((r) => r.id));
      const cards = { ...latest.page.cards, [bucket]: card };
      for (const other of BUCKETS) {
        if (other === bucket) continue;
        const rows = cards[other].rows.filter((r) => !here.has(r.id));
        if (rows.length !== cards[other].rows.length) {
          cards[other] = { ...cards[other], rows };
        }
      }
      const added = card.rows.length - latest.page.cards[bucket].rows.length;
      setShown({
        kind: "shown",
        page: pageOfCards(
          cards,
          unionFolds(...BUCKETS.map((b) => cards[b].folds)),
          last.totals,
          offsetOf(last),
        ),
      });
      setResult(
        opening
          ? `${plural(card.rows.length, "issue")} shown.`
          : `${plural(Math.max(0, added), "more issue", "more issues")} shown.`,
      );
    });
  }

  // Every row of a group, a page at a time, up to the most one action takes.
  async function readAll(
    bucket: Bucket,
  ): Promise<{ rows: IssueRow[]; more: boolean }> {
    const rows: IssueRow[] = [];
    const seen = new Set<number>();
    let cursor: string | null = null;
    do {
      const next: Page = await api<Page>(
        "GET",
        request(currentFilters(), null, MORE_ROWS, bucket, cursor),
      );
      for (const issue of next.issues) {
        if (!seen.has(issue.id)) {
          seen.add(issue.id);
          rows.push(issue);
        }
      }
      cursor = next.cursor ?? null;
    } while (cursor !== null && rows.length < MAX_BULK);
    return {
      rows: rows.slice(0, MAX_BULK),
      more: rows.length > MAX_BULK || cursor !== null,
    };
  }

  function startClear(bucket: "stopped" | "aside") {
    setResult(null);
    void more.run(async () => {
      const found = await readAll(bucket);
      const rows =
        bucket === "aside"
          ? found.rows.filter((r) => r.action === "ignore_pattern")
          : found.rows;
      setClearing({ bucket, rows, more: found.more });
    });
  }

  // The group is read again as the owner confirms, and only what is still in
  // it is acted on: an issue a pass saw again meanwhile is left as it is and
  // counted as skipped.
  async function confirmClear() {
    const now = clearing;
    if (now === null) return;
    setClearing(null);
    let still: Map<number, IssueRow>;
    try {
      still = new Map((await readAll(now.bucket)).rows.map((r) => [r.id, r]));
    } catch (caught) {
      setResult(messageOf(caught));
      return;
    }
    const kept = now.rows
      .map((r) => still.get(r.id))
      .filter((r): r is IssueRow => r !== undefined);
    await act(
      kept,
      now.bucket === "stopped" ? { kind: "resolve" } : { kind: "ignore" },
      "bulk",
      now.rows.length - kept.length,
    );
  }

  const kinds = new Map((sources ?? []).map((s) => [s.id, s.kind]));
  const sourceOptions: [string, string][] = [
    ["", "every host"],
    ...(sources ?? []).map((s): [string, string] => [
      String(s.id),
      sourceLabel(s.kind, s.name),
    ]),
  ];
  // A source in the address that the list does not have yet is still chosen.
  if (
    filters.source !== "" &&
    !sourceOptions.some(([v]) => v === filters.source)
  ) {
    sourceOptions.push([filters.source, `Host ${filters.source}`]);
  }
  // By the hub's clock, which chose each row's group.
  const now =
    Date.now() + (shown.kind === "shown" ? (shown.page.offset ?? 0) : 0);
  const totals = shown.kind === "shown" ? shown.page.totals : null;
  // Kept through a read, so that the chips do not blink while one is made.
  const lastTypes = useRef<Record<string, number> | undefined>(undefined);
  if (totals?.types !== undefined) lastTypes.current = totals.types;
  const typeCounts = totals?.types ?? lastTypes.current;

  return (
    <>
      <PageHead
        title="Issues"
        meta={
          totals === null
            ? undefined
            : todoMode(filters) && totals.buckets !== undefined
              ? titleSentence(
                  totals.buckets,
                  totals.unread ?? 0,
                  totals.down ?? 0,
                )
              : totalsSentence(totals)
        }
      />
      {(sources ?? []).some((s) => s.learning_until_ms > Date.now()) && (
        <p class="muted learning-note">
          {
            "Issues from sources that are still learning are listed here but not yet assessed or alerted on, so the Overview shows fewer. "
          }
          <LearnMore />
        </p>
      )}
      <form
        class="issue-tools"
        role="search"
        aria-label="Filter the issues"
        onSubmit={(event) => {
          event.preventDefault();
        }}
      >
        <p class="sentence">
          Showing{" "}
          <Select
            inline
            label="Status"
            value={filters.status}
            options={STATUSES}
            onChange={(status) => {
              choose({ status: status as Status });
            }}
          />{" "}
          issues on{" "}
          <Select
            inline
            label="Host"
            value={filters.source}
            options={sourceOptions}
            onChange={(source) => {
              choose({ source });
            }}
          />
          , grouped{" "}
          <Select
            inline
            label="Group by"
            value={filters.group}
            options={GROUPS}
            onChange={(group) => {
              choose({ group: group as Group });
            }}
          />
          .
        </p>
        <TypeChips
          value={filters.type}
          counts={typeCounts}
          onChange={(type) => {
            choose({ type });
          }}
        />
        {filters.topic !== "" && (
          <p class="topic-filter muted">
            Only issues about <b>{filters.topic}</b>.{" "}
            <Link href={address({ ...filters, topic: "" })}>
              Show every topic
            </Link>
          </p>
        )}
        <SearchField
          value={filters.q}
          onChange={(q) => {
            choose({ q });
          }}
        />
        <MoreFilters set={filters.stream !== "" || filters.severity !== ""}>
          <StreamSelect
            value={filters.stream}
            sources={sources}
            onChange={(stream) => {
              choose({ stream });
            }}
          />
          <Select
            label="Severity"
            value={filters.severity}
            options={SEVERITIES}
            onChange={(severity) => {
              choose({ severity });
            }}
          />
        </MoreFilters>
      </form>
      {/* One region, always present, so that each result is announced. */}
      <p role="status" aria-live="polite" class="result" tabIndex={-1}>
        {result}
      </p>
      {shown.kind === "loading" && <p class="muted">Reading the issues</p>}
      {shown.kind === "failed" && (
        <>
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
      )}
      {shown.kind === "shown" && (
        <ListActions.Provider value={actions}>
          <Shown.Provider value={shown.page.issues.length}>
            <ShownCards.Provider
              value={
                shown.page.cards === undefined
                  ? undefined
                  : depthsShown(shown.page.cards)
              }
            >
              <section class="issue-list" aria-label={NOUNS[filters.status]}>
                <div class="list-bars">
                  {offer !== null && (
                    <div
                      class="bulk-bar surface"
                      role="group"
                      aria-label="Related issues still open"
                    >
                      <span class="bulk-count">
                        {relatedText(offer.related)}
                      </span>
                      <Button
                        disabled={acting}
                        onClick={() => {
                          void resolveRelated(offer);
                        }}
                      >
                        Resolve them too
                      </Button>
                      <Link href={relatedHref(offer)}>Show them</Link>
                      <Button
                        quiet
                        onClick={() => {
                          setOffer(null);
                        }}
                      >
                        Dismiss
                      </Button>
                    </div>
                  )}
                  {selected.size > 0 && (
                    <div class="bulk-dock">
                      <BulkBar
                        issues={tickedRows(shown.page.issues, extra, selected)}
                        onClear={() => {
                          setSelected(new Set());
                          setResult(null);
                        }}
                      />
                    </div>
                  )}
                </div>
                {shown.page.cards !== undefined ? (
                  <ByTodo
                    page={shown.page}
                    cards={shown.page.cards}
                    filters={filters}
                    context={{ kinds, now, named: false }}
                    busy={more.busy || acting}
                    error={more.error}
                    onMore={(bucket) => {
                      moreOf(bucket);
                    }}
                    onOpen={() => {
                      moreOf("aside", true);
                    }}
                    clearing={clearing}
                    onClear={startClear}
                    onConfirm={() => {
                      void confirmClear();
                    }}
                    onCancel={() => {
                      setClearing(null);
                    }}
                    readGroup={async (bucket) => (await readAll(bucket)).rows}
                  />
                ) : shown.page.issues.length === 0 ? (
                  <Empty filters={filters} />
                ) : (
                  <Listed
                    page={shown.page}
                    group={filters.group}
                    sources={sources}
                    lanes={lanes}
                    kinds={kinds}
                    now={now}
                  />
                )}
                {shown.page.cards === undefined &&
                  shown.page.issues.length > 0 && (
                    <div class="list-foot">
                      <span>
                        {plural(shown.page.issues.length, "issue")} shown.
                      </span>
                      {shown.page.next !== null && (
                        <>
                          <ErrorAlert message={more.error} />
                          <Button
                            disabled={more.busy || acting}
                            onClick={() => {
                              loadMore(shown.page);
                            }}
                          >
                            Load more
                          </Button>
                        </>
                      )}
                    </div>
                  )}
              </section>
            </ShownCards.Provider>
          </Shown.Provider>
        </ListActions.Provider>
      )}
    </>
  );
}

// The most rows one clearing of a group acts on.
const MAX_BULK = 1_000;

type Clearing = {
  bucket: "stopped" | "aside";
  rows: IssueRow[];
  // Whether the group held more than were taken.
  more: boolean;
};

function ClearBox(props: {
  clearing: Clearing;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const { bucket, rows, more } = props.clearing;
  const n = rows.length;
  if (bucket === "stopped") {
    return (
      <ConfirmBox
        title={`Resolve ${plural(n, "stopped issue")}?`}
        onCancel={props.onCancel}
      >
        <p>
          Any that come back will open again and say so.
          {more && ` Only the first ${count(MAX_BULK)} are resolved.`}
        </p>
        <div class="actions">
          <Button primary onClick={props.onConfirm}>
            {n === 1 ? "Resolve it" : "Resolve them"}
          </Button>
          <Button quiet onClick={props.onCancel}>
            Cancel
          </Button>
        </div>
      </ConfirmBox>
    );
  }
  return (
    <ConfirmBox
      title={`Add ${plural(n, "ignore rule")}?`}
      onCancel={props.onCancel}
    >
      <p>
        Panoptes stops raising each of these patterns on its stream and resolves
        its issue. Rules can be removed in{" "}
        <Link href="/ignore-rules">Ignore rules</Link>.
      </p>
      <ul class="clear-list">
        {rows.map((r) => (
          <li key={r.id}>
            <Pattern text={r.title} />
            {r.stream !== null && (
              <span class="muted">{` on ${r.stream.name}`}</span>
            )}
          </li>
        ))}
      </ul>
      <div class="actions">
        <Button primary onClick={props.onConfirm}>
          {n === 1 ? "Add the rule" : "Add the rules"}
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </ConfirmBox>
  );
}

const NO_BUCKETS: Record<Bucket, number> = {
  needs: 0,
  live: 0,
  wait: 0,
  stopped: 0,
  aside: 0,
};

function ByTodo(props: {
  page: Page;
  cards: Cards;
  filters: Filters;
  context: RowContext;
  busy: boolean;
  error: string | null;
  onMore: (bucket: Bucket) => void;
  onOpen: () => void;
  clearing: Clearing | null;
  onClear: (bucket: "stopped" | "aside") => void;
  onConfirm: () => void;
  onCancel: () => void;
  readGroup: (bucket: Bucket) => Promise<IssueRow[]>;
}) {
  const { page, cards, context } = props;
  const buckets = page.totals.buckets ?? NO_BUCKETS;
  const unread = page.totals.unread ?? 0;
  const down = page.totals.down ?? 0;
  const digest = page.totals.next_digest_ms ?? null;
  const suggested =
    page.totals.suggested_ignores ??
    cards.aside.rows.filter((r) => r.action === "ignore_pattern").length;
  const head = (bucket: Bucket) => {
    if (bucket === "stopped" && buckets.stopped > 0) {
      return (
        <Button
          disabled={props.busy}
          onClick={() => {
            props.onClear("stopped");
          }}
        >
          {`Resolve all ${count(buckets.stopped)}`}
        </Button>
      );
    }
    if (bucket === "aside" && suggested > 0) {
      return (
        <Button
          disabled={props.busy}
          onClick={() => {
            props.onClear("aside");
          }}
        >
          {`Add ${plural(suggested, "suggested ignore rule")}`}
        </Button>
      );
    }
    return undefined;
  };
  const card = (bucket: Bucket) => (
    <TodoCard
      key={bucket}
      bucket={bucket}
      total={buckets[bucket]}
      line={bucketLine(bucket, digest)}
      card={cards[bucket]}
      busy={props.busy}
      onMore={() => {
        props.onMore(bucket);
      }}
      onOpen={bucket === "aside" ? props.onOpen : undefined}
      select={
        <GroupCheck
          label={`Select every issue in ${TITLES[bucket]}`}
          rows={cards[bucket].rows}
          total={buckets[bucket]}
          more={
            buckets[bucket] > cards[bucket].rows.length || !cards[bucket].read
              ? () => props.readGroup(bucket)
              : undefined
          }
        />
      }
      head={head(bucket)}
      confirm={
        props.clearing?.bucket === bucket ? (
          <ClearBox
            clearing={props.clearing}
            onConfirm={props.onConfirm}
            onCancel={props.onCancel}
          />
        ) : undefined
      }
    >
      <ItemRows
        items={itemsOf(cards[bucket].rows, cards[bucket].folds)}
        context={context}
      />
      {bucket === "needs" && unread + down > 0 && (
        <p class="ig-unread">
          <Elsewhere unread={unread} down={down} />
        </p>
      )}
    </TodoCard>
  );
  const anything = BUCKETS.some((b) => buckets[b] > 0);
  return (
    <div class="igroups">
      {buckets.needs === 0 ? (
        <NeedsLine unread={unread} down={down} />
      ) : (
        card("needs")
      )}
      {(["live", "wait", "stopped", "aside"] as const)
        .filter((b) => buckets[b] > 0)
        .map(card)}
      {!anything && <Empty filters={props.filters} />}
      <ErrorAlert message={props.error} />
    </div>
  );
}

function Listed(props: {
  page: Page;
  group: Group;
  sources: SourceView[] | null;
  lanes: LanesBody | null;
  kinds: Map<number, string>;
  now: number;
}) {
  // Ungrouped, every member is its own row: that is where a fold's link to
  // the rest of its kind leads.
  const items = itemsOf(
    props.page.issues,
    props.group === "none" ? [] : props.page.folds,
  );
  const base = { kinds: props.kinds, now: props.now };
  return (
    <div class="igroups">
      {props.group === "host" && (
        <ByHost
          items={items}
          sources={props.sources}
          lanes={props.lanes}
          context={{ ...base, named: true }}
        />
      )}
      {props.group !== "host" && (
        <div class="surface igroup">
          <ItemRows items={items} context={{ ...base, named: false }} />
        </div>
      )}
    </div>
  );
}
