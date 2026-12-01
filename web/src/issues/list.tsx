import { createContext, Fragment } from "preact";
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
import { MaintenanceLines, useMaintenance } from "../maintenance";
import { Link, navigate, useQuery } from "../router";
import { Pattern } from "../pattern";
import { ConfirmBox } from "../settings/channels";
import { RunContext } from "../tab";
import { useToast } from "../toast";
import { StreamOptions, useSources } from "../streams";
import {
  Button,
  ErrorAlert,
  type Mark,
  messageOf,
  Select as BaseSelect,
  useAction,
  useTitle,
} from "../ui";
import { type IssueRow, relatedHref } from "./issue";
import {
  type Fold,
  foldKind,
  foldLead,
  FoldRow,
  LedgerRow,
  MAX_LIST,
  MAX_SEARCH,
  type RowContext,
  stateObject,
  TypeGlyph,
} from "./ledger";
import { type Depths, OpenedRow, ShownCards, ShownRows } from "./opened";
import {
  BUCKETS,
  type Bucket,
  bucketLine,
  type Card,
  type Cards,
  depthOf,
  FIRST_ROWS,
  jumpsOf,
  MORE_ROWS,
  Elsewhere,
  NeedsLine,
  TITLES,
  TodoCard,
  verdictOf,
} from "./todo";
import {
  FilterAdder,
  FiltersToggle,
  IssuesHead,
  type SinceCounts,
  sinceSentence,
  SuggestBand,
  useLook,
} from "./head";
import {
  type Ask,
  KeyAsk,
  KeysHint,
  menuOpen,
  typing,
  useFinePointer,
  useKeysSetting,
  useListKeys,
} from "./keys";
import { OnPhone, usePhone } from "./phone";
import {
  BulkBar,
  COPIED_DETAILS,
  copyDetails,
  fits,
  type ListAction,
  ListActions,
  type ListActionsValue,
  outcomeText,
  GroupCheck,
  rowSuggestion,
  runAction,
} from "./list-actions";
import { type Done, doneWords, undoOf } from "./undo";

type Status = "open" | "resolved" | "all";

type Group = "todo" | "host" | "none";

export type Filters = {
  status: Status;
  source: string;
  stream: string;
  q: string;
  // An observation, or a log pattern by its level; "" for every type.
  type: string;
  severity: string;
  // The issues of one topic on any host, reached from a fold or the issue page.
  topic: string;
  // The issues one window of maintenance linked, open and resolved together.
  maintenance: string;
  group: Group;
};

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
  // Open issues outside Set aside whose suggestion a row shows.
  suggestions?: number;
  // What changed since the time the read gave as `since`.
  since?: SinceCounts;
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
  // The look `totals.since` counts from, when the read asked for it.
  sinceFor?: number | null;
  // Not grouped by what to do: the rows held that the hub did not return.
  extra?: number[];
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
  ["", "any severity"],
  ["alert", "alert severity"],
  ["digest", "digest severity"],
  ["ignore", "noise severity"],
];

const GROUPS: [Group, string][] = [
  ["todo", "by what to do"],
  ["host", "by host"],
  ["none", "not at all"],
];

const TROUBLE: ReadonlySet<Mark> = new Set(["down", "worse", "new"]);

const PAGE_SIZE = 50;
// The hours of a host's mini lane.
const MINI_HOURS = 24;
// How long the search waits for the owner to stop typing before it reads again.
const TYPING_MS = 300;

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
export function filtersOf(query: URLSearchParams): Filters {
  const status = query.get("status");
  const source = query.get("source") ?? "";
  const stream = query.get("stream") ?? "";
  const q = query.get("q") ?? "";
  const group = query.get("group");
  const maintenance = query.get("maintenance") ?? "";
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
    maintenance: /^[1-9]\d{0,15}$/.test(maintenance) ? maintenance : "",
    // An old address grouped by state reads as by what to do, which took
    // its place.
    group: group === "host" || group === "none" ? group : "todo",
  };
}

export function address(filters: Filters): string {
  const query = new URLSearchParams();
  if (filters.status !== "open") query.set("status", filters.status);
  if (filters.source !== "") query.set("source", filters.source);
  if (filters.stream !== "") query.set("stream", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.type !== "") query.set("type", filters.type);
  if (filters.severity !== "") query.set("severity", filters.severity);
  if (filters.topic !== "") query.set("topic", filters.topic);
  if (filters.maintenance !== "") {
    query.set("maintenance", filters.maintenance);
  }
  if (filters.group !== "todo") query.set("group", filters.group);
  const search = query.toString();
  return search === "" ? "/issues" : `/issues?${search}`;
}

// The list's filters as the hub reads them.
export function filterParams(filters: Filters): URLSearchParams {
  const query = new URLSearchParams({ status: filters.status });
  if (filters.source !== "") query.set("source_id", filters.source);
  if (filters.stream !== "") query.set("stream_id", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.type !== "") query.set("type", filters.type);
  if (filters.severity !== "") query.set("severity", filters.severity);
  if (filters.topic !== "") query.set("topic", filters.topic);
  if (filters.maintenance !== "") {
    query.set("maintenance", filters.maintenance);
  }
  return query;
}

function request(
  filters: Filters,
  before: number | null,
  limit = PAGE_SIZE,
  bucket?: Bucket,
  after?: string | null,
  // The owner's last look, for what changed since; each count costs the
  // hub a little, so only one read of a page asks.
  since?: number | null,
): string {
  const query = filterParams(filters);
  query.set("limit", String(limit));
  if (before !== null) query.set("before_id", String(before));
  if (bucket !== undefined) query.set("bucket", bucket);
  if (after !== undefined && after !== null) query.set("after", after);
  if (since !== undefined && since !== null) {
    query.set("since", String(since));
  }
  return `/api/issues?${query.toString()}`;
}

// The review of the suggestions, under the list's own filters.
function reviewHref(filters: Filters): string {
  const query = new URLSearchParams();
  if (filters.source !== "") query.set("source", filters.source);
  if (filters.stream !== "") query.set("stream", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.type !== "") query.set("type", filters.type);
  if (filters.severity !== "") query.set("severity", filters.severity);
  if (filters.topic !== "") query.set("topic", filters.topic);
  const search = query.toString();
  return search === "" ? "/issues/review" : `/issues/review?${search}`;
}

// Grouped by what to do, the open issues are read group by group; resolved
// or every issue is a list of its own, and so is a window's, which the hub
// gives whole whatever the group asked.
function todoMode(filters: Filters): boolean {
  return (
    filters.group === "todo" &&
    filters.status === "open" &&
    filters.maintenance === ""
  );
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

// A further page is read without the counts since the last look, so it
// keeps those the page had.
function keepSince(next: Page, had: Page): Page {
  if (had.totals.since === undefined) return next;
  return {
    ...next,
    totals: { ...next.totals, since: had.totals.since },
    sinceFor: had.sinceFor ?? null,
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
  since: number | null = null,
): Promise<{ card: Card; last: Page }> {
  const rows: IssueRow[] = [];
  let folds: Fold[] = [];
  let cursor: string | null = null;
  let last: Page | null = null;
  do {
    const next: Page = await api<Page>(
      "GET",
      request(
        filters,
        null,
        Math.min(MAX_LIST, Math.max(1, depth - rows.length)),
        bucket,
        cursor,
        // The counts are the same on every page, so only the first asks.
        last === null ? since : null,
      ),
      undefined,
      signal,
    );
    last = last === null ? next : keepSince(next, last);
    const seen = new Set(rows.map((r) => r.id));
    rows.push(...next.issues.filter((r) => !seen.has(r.id)));
    folds = unionFolds(folds, next.folds);
    cursor = next.cursor ?? null;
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
  since: number | null = null,
): Promise<Page> {
  const wanted = BUCKETS.filter((b) => depth[b] !== undefined);
  // Only the first group's read asks for what changed since the last look;
  // the answer is the same on all of them. Its totals are the page's.
  const read = await Promise.all(
    wanted.map((b, i) =>
      readCard(
        filters,
        b,
        depth[b] ?? FIRST_ROWS,
        signal,
        i === 0 ? since : null,
      ),
    ),
  );
  const cards: Cards = { ...had };
  wanted.forEach((b, i) => {
    const found = read[i];
    if (found !== undefined) cards[b] = found.card;
  });
  const [first] = read;
  if (first === undefined) throw new Error("No group was read.");
  return {
    ...pageOfCards(
      cards,
      unionFolds(...read.map((r) => r.card.folds)),
      first.last.totals,
      offsetOf(first.last),
    ),
    sinceFor: since,
  };
}

// A list not grouped by what to do, in one read.
async function readList(
  filters: Filters,
  limit: number,
  signal: AbortSignal,
  since: number | null,
): Promise<Page> {
  const page = await api<Page>(
    "GET",
    request(filters, null, limit, undefined, undefined, since),
    undefined,
    signal,
  );
  return { ...page, offset: offsetOf(page), sinceFor: since };
}

function narrowed(filters: Filters): boolean {
  return (
    filters.source !== "" ||
    filters.stream !== "" ||
    filters.q !== "" ||
    filters.type !== "" ||
    filters.severity !== "" ||
    filters.topic !== "" ||
    filters.maintenance !== ""
  );
}

// A choice in the sentence or the chips away from its default; the search
// is in sight beside Filters, so it is not one.
function filtersSet(filters: Filters): boolean {
  return (
    filters.status !== "open" ||
    filters.source !== "" ||
    filters.stream !== "" ||
    filters.type !== "" ||
    filters.severity !== "" ||
    filters.topic !== "" ||
    filters.maintenance !== "" ||
    filters.group !== "todo"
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

// A fold that reaches more than one host: a pattern on several hosts always,
// a topic when the hub found it on more than one.
function holdsAcrossHosts(fold: Fold): boolean {
  const kind = foldKind(fold.key);
  return kind === "hosts" || (kind === "topic" && fold.hosts > 1);
}

function leadOf(item: Item): IssueRow {
  return item.kind === "issue" ? item.issue : foldLead(item.members);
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
        inline
        value={props.value}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        <option value="">every stream</option>
        {/* A stream in the address that the list does not have yet is still chosen. */}
        {props.value !== "" && !known && (
          <option value={props.value}>stream {props.value}</option>
        )}
        {props.sources !== null && <StreamOptions sources={props.sources} />}
      </BaseSelect>
    </>
  );
}

function SearchField(props: {
  value: string;
  onChange: (value: string) => void;
}) {
  const nameId = useId();
  const field = useRef<HTMLInputElement>(null);
  const [text, setText] = useState(props.value);
  const phone = usePhone();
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
    // A phone has no keys to listen for. A slash anywhere on the page,
    // outside a field, goes to the search.
    if (phone) return;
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
  }, [phone]);
  return (
    <label class="searchbox">
      <svg
        class="icon"
        width="16"
        height="16"
        viewBox="0 0 16 16"
        aria-hidden="true"
        focusable="false"
      >
        <circle
          cx="7"
          cy="7"
          r="4.5"
          fill="none"
          stroke="currentColor"
          stroke-width="1.6"
        />
        <path
          d="M10.5 10.5 14 14"
          fill="none"
          stroke="currentColor"
          stroke-width="1.6"
          stroke-linecap="round"
        />
      </svg>
      <span id={nameId} class="searchbox-name">
        Search issues
      </span>
      <input
        ref={field}
        // Named by the words alone, not the shortcut's key in the label.
        aria-labelledby={nameId}
        type="search"
        placeholder="Search issues"
        aria-keyshortcuts={phone ? undefined : "/"}
        maxLength={MAX_SEARCH}
        spellcheck={false}
        autocapitalize="off"
        value={text}
        onInput={(event) => {
          setText(event.currentTarget.value);
        }}
      />
      {/* A space, as between any words, which the flex gap does not show.
          A phone has no keys to offer. */}
      {!phone && (
        <>
          {" "}
          <kbd aria-hidden="true">/</kbd>
        </>
      )}
    </label>
  );
}

// A window's issues are open and resolved whatever the status says.
function nounOf(filters: Filters): string {
  return NOUNS[filters.maintenance === "" ? filters.status : "all"];
}

function Empty(props: { filters: Filters }) {
  const { filters } = props;
  const noun = nounOf(filters);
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
            maintenance: "",
          })}
        >
          Clear the filters
        </Link>
      </p>
    </div>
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
  // Spaces between the chips, as the board sets them; the chips' gap lays
  // them out. Inside a chip the gap sets the count apart, and a space out of
  // sight keeps the name and count apart for a screen reader.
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
        All
        <span class="sr"> </span>
        <span class="n">{count(all)}</span>
      </button>
      {shown.map(([type, label]) => (
        <Fragment key={type}>
          {" "}
          <button
            type="button"
            class={`chip type-${type}`}
            aria-pressed={props.value === type ? "true" : "false"}
            onClick={() => {
              props.onChange(type);
            }}
          >
            <TypeGlyph type={type} />
            {label}
            <span class="sr"> </span>
            <span class="n">{count(counts[type] ?? 0)}</span>
          </button>
        </Fragment>
      ))}
    </div>
  );
}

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

function depthsShown(cards: Cards): Depths {
  return Object.fromEntries(
    BUCKETS.filter((b) => cards[b].read).map((b) => [b, depthOf(cards[b])]),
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

// The one row open in place, kept in the list's entry for the way back.
function openRowOf(state: unknown): number | null {
  const { open } = stateObject(state);
  return typeof open === "number" && Number.isInteger(open) ? open : null;
}

function keepOpenRow(id: number | null) {
  const rest = { ...stateObject(window.history.state) };
  if (id === null) delete rest.open;
  else rest.open = id;
  window.history.replaceState(rest, "");
}

const OpenRow = createContext<{
  open: number | null;
  toggle: (id: number) => void;
}>({ open: null, toggle: () => {} });

function ListRow(props: {
  issue: IssueRow;
  context: RowContext;
  grouped: boolean;
}) {
  const { open, toggle } = useContext(OpenRow);
  const opened = open === props.issue.id;
  return (
    <LedgerRow
      issue={props.issue}
      context={props.context}
      grouped={props.grouped}
      open={opened}
      onToggle={() => {
        toggle(props.issue.id);
      }}
    >
      {opened && <OpenedRow issue={props.issue} now={props.context.now} />}
    </LedgerRow>
  );
}

function ItemRows(props: {
  items: Item[];
  context: RowContext;
  // Inside a group by what to do, which says a quiet Digest for its rows.
  grouped: boolean;
}) {
  return (
    <ul class="rows">
      {props.items.map((item) =>
        item.kind === "issue" ? (
          <ListRow
            key={keyOf(item)}
            issue={item.issue}
            context={props.context}
            grouped={props.grouped}
          />
        ) : (
          <FoldRow
            key={keyOf(item)}
            fold={item.fold}
            members={item.members}
            context={props.context}
            grouped={props.grouped}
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
      <ItemRows items={host.items} context={props.context} grouped={false} />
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
};

function rowItems(): HTMLElement[] {
  return Array.from(document.querySelectorAll<HTMLElement>("li.lrow"));
}

function applyRefocus(want: Refocus) {
  const items = rowItems();
  const same = items.find((li) => li.dataset.issue === String(want.id));
  if (same !== undefined && want.scope === "row") {
    // A row kept in place keeps the focus it has; one whose pressed button
    // has gone gives it to what took the button's place.
    const active = document.activeElement;
    if (active !== null && active.isConnected && same.contains(active)) return;
    (
      same.querySelector<HTMLElement>(".lrow-undo") ??
      same.querySelector<HTMLElement>(".lrow-suggest") ??
      same.querySelector<HTMLElement>(".lrow-words")
    )?.focus();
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
  // The row's words, from which the keys move on as from any row.
  const target = next?.querySelector<HTMLElement>(".lrow-words");
  if (target !== undefined && target !== null) target.focus();
  else document.querySelector<HTMLElement>(".issue-list .result")?.focus();
}

// How long a row says what its own action did before it leaves for wherever
// the hub now puts it; the toast keeps its Undo a while longer.
export const DONE_SHOWN_MS = 5000;
// A row the owner is busy with is let go once they are done with it.
const LEAVE_RETRY_MS = 1000;

// A row that says what its own action did, held where it was shown: its
// group (null in a list not grouped by what to do), its place there, the row
// as it was drawn, the hub's answer, and the hub's read it was done after.
// `through` is the first later read of the hub's its group was read after.
type Kept = Done & {
  // Which press it says, so that a timer set for an earlier one lets it be.
  serial: number;
  row: IssueRow;
  answer: IssueRow;
  bucket: Bucket | null;
  index: number;
  run: number | null;
  through?: { run: number | null };
};

function whereShown(
  shown: Shown,
  id: number,
): { bucket: Bucket | null; index: number } | null {
  if (shown.kind !== "shown") return null;
  const { cards, issues } = shown.page;
  if (cards === undefined) {
    const index = issues.findIndex((r) => r.id === id);
    return index < 0 ? null : { bucket: null, index };
  }
  for (const bucket of BUCKETS) {
    const index = cards[bucket].rows.findIndex((r) => r.id === id);
    if (index >= 0) return { bucket, index };
  }
  return null;
}

// What a read of the groups given leaves of the rows held: kept through the
// first later read of the hub's, so that the owner has a whole read to take
// it back, and let go at the one after.
function settleKept(
  kept: ReadonlyMap<number, Kept>,
  read: (bucket: Bucket | null) => boolean,
  run: number | null,
): ReadonlyMap<number, Kept> {
  const next = new Map<number, Kept>();
  for (const [id, k] of kept) {
    if (!read(k.bucket) || run === k.run) next.set(id, k);
    else if (k.through === undefined) next.set(id, { ...k, through: { run } });
    else if (k.through.run === run) next.set(id, k);
  }
  return next;
}

// The rows held, each at its place in its group as drawn, and nowhere else
// a read put it, with those the hub's read did not return counted apart.
function placeKept(page: Page, kept: ReadonlyMap<number, Kept>): Page {
  if (kept.size === 0) return page;
  const order = [...kept.values()].sort((a, b) => a.index - b.index);
  const put = (
    rows: IssueRow[],
    bucket: Bucket | null,
    had: number[] = [],
  ): { rows: IssueRow[]; extra: number[] } => {
    // A row placed before is the hub's only when it was not held then.
    const returned = new Set(
      rows.filter((r) => !had.includes(r.id)).map((r) => r.id),
    );
    const out = rows.filter((r) => !kept.has(r.id));
    const extra: number[] = [];
    for (const k of order) {
      if (k.bucket === bucket) {
        // Drawn as a row of its own, it is not taken into a fold a later
        // read makes of its relatives.
        out.splice(Math.min(k.index, out.length), 0, { ...k.row, fold: null });
        if (!returned.has(k.row.id)) extra.push(k.row.id);
      }
    }
    return { rows: out, extra };
  };
  if (page.cards === undefined) {
    const { rows, extra } = put(page.issues, null, page.extra);
    return { ...page, issues: rows, extra };
  }
  const cards = { ...page.cards };
  for (const bucket of BUCKETS) {
    const { rows, extra } = put(
      cards[bucket].rows,
      bucket,
      cards[bucket].extra,
    );
    cards[bucket] = { ...cards[bucket], rows, extra };
  }
  return { ...page, cards, issues: BUCKETS.flatMap((b) => cards[b].rows) };
}

export function IssueList(props: { onNeeds?: (n: number) => void }) {
  // The heading is a verdict that changes; the tab names the page.
  useTitle("Issues");
  const toolsName = useId();
  const toolsId = useId();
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
  // A row's own action is said on the row itself, so its result is only
  // heard.
  const [heardOnly, setHeardOnly] = useState<string | null>(null);
  const [selected, setSelected] = useState<ReadonlySet<number>>(new Set());
  const [acting, setActing] = useState(false);
  const [failures, setFailures] = useState<ReadonlyMap<number, string>>(
    new Map(),
  );
  const refocus = useRef<Refocus | null>(null);
  // The rows that say what their own action did, latest last; kept in a ref
  // too for the reads that end after a render.
  const [done, setDoneState] = useState<ReadonlyMap<number, Kept>>(new Map());
  const doneNow = useRef<ReadonlyMap<number, Kept>>(new Map());
  function setDone(next: ReadonlyMap<number, Kept>) {
    doneNow.current = next;
    setDoneState(next);
  }
  function dropDone(ids: number[]) {
    if (!ids.some((id) => doneNow.current.has(id))) return;
    const next = new Map(doneNow.current);
    for (const id of ids) next.delete(id);
    setDone(next);
  }
  // Said on the row where it is drawn now, as the latest change, for
  // `DONE_SHOWN_MS`.
  function putDone(issue: IssueRow, answer: IssueRow, what: Done): Kept | null {
    const place = whereShown(shownNow.current, issue.id);
    if (place === null) return null;
    serials.current += 1;
    const kept: Kept = {
      ...what,
      serial: serials.current,
      row: issue,
      answer,
      ...place,
      run: runNow.current,
    };
    const next = new Map(doneNow.current);
    next.delete(issue.id);
    next.set(issue.id, kept);
    setDone(next);
    leaveLater(issue.id, kept.serial, DONE_SHOWN_MS);
    return kept;
  }
  const serials = useRef(0);
  const leaving = useRef(new Map<number, number>());
  useEffect(
    () => () => {
      for (const timer of leaving.current.values()) window.clearTimeout(timer);
    },
    [],
  );
  function leaveLater(id: number, serial: number, ms: number) {
    window.clearTimeout(leaving.current.get(id));
    leaving.current.set(
      id,
      window.setTimeout(() => {
        leave(id, serial);
      }, ms),
    );
  }
  // The row goes where the hub puts it now, which for a resolve or a mute is
  // out of the group it was in, and a focus inside it goes to the row taking
  // its place.
  function leave(id: number, serial: number) {
    leaving.current.delete(id);
    if (doneNow.current.get(id)?.serial !== serial) return;
    if (actingNow.current || openRowNow.current === id || busyNow.current) {
      leaveLater(id, serial, LEAVE_RETRY_MS);
      return;
    }
    const items = rowItems();
    const index = items.findIndex((li) => li.dataset.issue === String(id));
    const active = document.activeElement;
    if (index >= 0 && active !== null && items[index]?.contains(active)) {
      refocus.current = { scope: "row", id, index };
    }
    dropDone([id]);
    void refresh();
  }
  // A resolved row's related issues still open, offered for resolving too.
  const [offer, setOffer] = useState<IssueRow | null>(null);
  // A group being cleared at once, read whole and waiting for the owner's
  // word.
  const [clearing, setClearing] = useState<Clearing | null>(null);
  // The rows' menus and confirms open now.
  const [menus, setMenus] = useState<ReadonlySet<string>>(new Set());
  // The one row opened in place; opening another closes it.
  const [openRow, setOpenRow] = useState(() => openRowOf(window.history.state));
  const openRowNow = useRef(openRow);
  openRowNow.current = openRow;
  // Ticks, a menu or a confirm the owner has open hold a row that says what
  // was done where it is.
  const busyNow = useRef(false);
  busyNow.current = selected.size > 0 || menus.size > 0 || clearing !== null;
  // A row a read takes out of the list is no longer the one open.
  useEffect(() => {
    if (shown.kind !== "shown" || openRow === null) return;
    if (shown.page.issues.some((r) => r.id === openRow)) return;
    setOpenRow(null);
    keepOpenRow(null);
  }, [shown]);
  function toggleRow(id: number) {
    const next = openRow === id ? null : id;
    setOpenRow(next);
    keepOpenRow(next);
    // A key's ask for a row's menu is for the row as it was opened then.
    setAsk(null);
  }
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
  // The owner's look, told to the hub on arrival and on coming back; the
  // first read waits for its answer so that it can ask what changed since.
  const look = useLook();
  const sinceNow = useRef(look.since);
  sinceNow.current = look.since;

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
    const since = sinceNow.current;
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
            undefined,
            since,
          )
        : await readList(filters, limit, controller.signal, since);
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
    if (!look.answered) return;
    setResult(null);
    // Ticked rows belong to the filters they were ticked under.
    setSelected(new Set());
    setFailures(new Map());
    setDone(new Map());
    setOffer(null);
    void load();
  }, [key, look.answered]);

  // A look that starts a new visit moves "since", and a read can land that
  // began under the look before: the rows shown are read again for what
  // changed since then, held as every automatic read is.
  useEffect(() => {
    if (look.since === null || shown.kind !== "shown") return;
    if (shown.page.sinceFor === look.since) return;
    again();
  }, [look.since, shown]);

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
    const rows =
      now.kind === "shown"
        ? now.page.issues.length - (now.page.extra?.length ?? 0)
        : 0;
    paging.current?.abort();
    const controller = new AbortController();
    reading.current?.abort();
    reading.current = controller;
    const limit = Math.min(MAX_LIST, Math.max(PAGE_SIZE, rows));
    const filtersNow = currentFilters();
    const since = sinceNow.current;
    const run = runNow.current;
    try {
      const cards = now.kind === "shown" ? now.page.cards : undefined;
      const grouped = todoMode(filtersNow) && cards !== undefined;
      const read = new Set(
        cards === undefined ? [] : BUCKETS.filter((b) => cards[b].read),
      );
      const page = grouped
        ? await readCards(
            filtersNow,
            Object.fromEntries(
              [...read].map((b) => [
                b,
                Math.max(FIRST_ROWS, depthOf(cards[b])),
              ]),
            ),
            controller.signal,
            cards,
            since,
          )
        : await readList(filtersNow, limit, controller.signal, since);
      if (!controller.signal.aborted) {
        markRead(page);
        const kept = settleKept(
          doneNow.current,
          (b) => (b === null ? !grouped : read.has(b)),
          run,
        );
        setDone(kept);
        setShown({ kind: "shown", page: placeKept(page, kept) });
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
    // The latest the hub said of a row acted on again, to take back to.
    const before = doneNow.current.get(lead.id)?.answer ?? lead;
    // The row as its closed line is drawn, which an action from its opened
    // well, made on the hub's answer, leaves as it is.
    const drawn = doneNow.current.get(lead.id)?.row ?? lead;
    try {
      const outcome = await runAction(targets, action);
      outcome.skipped += skipped;
      const text = outcomeText(action, outcome);
      setResult(text);
      setHeardOnly(scope === "row" && outcome.done.length > 0 ? text : null);
      // Changed again, a row no longer says what was done before; one the
      // action failed on or skipped keeps its slot and its Undo.
      dropDone(outcome.done.map((d) => d.id));
      // A row's own action is said on the row, which stays where it is.
      const [answer] = outcome.done;
      let kept: Kept | null = null;
      if (scope === "row" && answer !== undefined) {
        kept = putDone(drawn, answer, {
          words: doneWords(action),
          undo: undoOf(action, before, answer, () => {
            const page = shownNow.current;
            return (
              Date.now() + (page.kind === "shown" ? (page.page.offset ?? 0) : 0)
            );
          }),
        });
      }
      // What a resolve closed can be opened again from the toast.
      const undone = outcome.done;
      const resolvedSome = action.kind === "resolve" && undone.length > 0;
      // Any other row's own action from the toast too, once its row has left.
      const heldUndo = kept;
      toast(
        text,
        resolvedSome
          ? () => {
              void act(undone, { kind: "reopen" }, "bulk");
            }
          : heldUndo?.undo != null
            ? () => {
                void undo(lead.id, heldUndo);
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

  // Every related issue still open, on any host and whatever page it is on,
  // resolved as one action of the list. The topic filter also finds a host's
  // observations of itself as a whole, which share no topic's relation, so
  // they are left out as the hub's count leaves them out.
  async function resolveRelated(issue: IssueRow) {
    const query = new URLSearchParams({
      status: "open",
      topic: issue.topic ?? "",
      limit: String(MAX_LIST),
    });
    try {
      const found = await api<Page>("GET", `/api/issues?${query.toString()}`);
      const related = found.issues.filter(
        (other) =>
          other.id !== issue.id &&
          !(other.kind === "observation" && other.stream === null),
      );
      await act(related, { kind: "resolve" }, "bulk");
    } catch (caught) {
      setResult(messageOf(caught));
    }
  }

  // Takes back what a row says was done, then reads the list again with the
  // row back as the hub has it.
  async function undo(id: number, entry = doneNow.current.get(id)) {
    if (entry?.undo == null || actingNow.current) return;
    setActing(true);
    actingNow.current = true;
    setResult(null);
    setFailures(new Map());
    setOffer(null);
    try {
      await entry.undo();
      dropDone([id]);
      setResult("Undone.");
      setSourcesRead((n) => n + 1);
      refocus.current = { scope: "row", id, index: entry.index };
      await refresh();
    } catch (caught) {
      setFailures(new Map([[id, messageOf(caught)]]));
    } finally {
      setActing(false);
      actingNow.current = false;
    }
  }

  const actions: ListActionsValue = {
    selected,
    busy: acting,
    failures,
    done,
    undo: (id) => {
      void undo(id);
    },
    undoLast: () => {
      const latest = [...doneNow.current.entries()]
        .reverse()
        .find(([, k]) => k.undo !== null);
      if (latest !== undefined) void undo(latest[0]);
    },
    assessed: () => {
      if (!actingNow.current) void refresh();
    },
    // The write is asked for within the press, as Safari needs.
    copy: (issue) => {
      void copyDetails(issue).then((message) => {
        toast(message);
        if (message !== COPIED_DETAILS) return;
        const held = doneNow.current.get(issue.id);
        putDone(held?.row ?? issue, held?.answer ?? issue, {
          words: doneWords("copy"),
          undo: null,
        });
      });
    },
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
  // Nothing is ticked on a phone: ticks given on a wider window would be
  // out of sight and hold every read, so they go, with the bar's menus.
  const phone = usePhone();
  useEffect(() => {
    if (!phone || selected.size === 0) return;
    setSelected(new Set());
    // "N selected." would speak of ticks that are gone.
    setResult(null);
  }, [phone]);

  // The row a key acts on as the hub last answered for it, as its controls do.
  function keyed(id: number): IssueRow | null {
    const answer = doneNow.current.get(id)?.answer;
    if (answer !== undefined) return answer;
    const page = shownNow.current;
    if (page.kind !== "shown") return null;
    return page.page.issues.find((r) => r.id === id) ?? null;
  }

  // What a key asks of a row's own menus, until the row settles it.
  const [ask, setAsk] = useState<Ask | null>(null);
  // A close is for the menus open as it is asked; the rows' effects have run
  // by the list's, so one left over would close a confirm opened later.
  useEffect(() => {
    if (ask?.what === "close") setAsk(null);
  }, [ask]);
  // A menu a key asked for waits through a read for its row to settle it,
  // and goes only when the read takes the row away.
  useEffect(() => {
    if (ask === null || ask.what === "close" || shown.kind !== "shown") return;
    if (!shown.page.issues.some((r) => r.id === ask.id)) setAsk(null);
  }, [shown]);
  const fine = useFinePointer();
  const [keysOn, toggleKeys] = useKeysSetting();
  const keysOffered = fine && !phone;
  useListKeys(
    {
      accept: (id) => {
        const issue = keyed(id);
        // A row that says what was done has had its suggestion taken.
        if (issue === null || acting || doneNow.current.has(id)) return;
        const suggested = rowSuggestion(issue);
        if (suggested === null) return;
        const { run } = suggested;
        if (run === "ignore") setAsk({ id, what: "ignore" });
        else if (run === "copy") actions.copy(issue);
        else void act([issue], run, "row");
      },
      resolve: (id) => {
        const issue = keyed(id);
        if (issue !== null && !acting && fits(issue, { kind: "resolve" })) {
          void act([issue], { kind: "resolve" }, "row");
        }
      },
      mute: (id) => {
        const issue = keyed(id);
        if (issue === null || acting || !fits(issue, { kind: "resolve" })) {
          return;
        }
        // The Mute menu is in the opened row, which reads its detail first.
        if (openRow !== id) toggleRow(id);
        setAsk({ id, what: "mute" });
      },
      ignore: (id) => {
        const issue = keyed(id);
        if (issue !== null && !acting && fits(issue, { kind: "ignore" })) {
          setAsk({ id, what: "ignore" });
        }
      },
      tick: (id) => {
        if (!acting) actions.toggle(id);
      },
      undo: () => {
        if (acting) return false;
        const any = [...doneNow.current.values()].some((k) => k.undo !== null);
        if (any) actions.undoLast();
        return any;
      },
      drop: () => {
        setAsk(null);
      },
      close: () => {
        if (clearing !== null) {
          setClearing(null);
        } else if (menus.size > 0 || menuOpen()) {
          setAsk({ what: "close" });
        } else if (openRow !== null) {
          document
            .querySelector<HTMLElement>(
              `li.lrow[data-issue="${String(openRow)}"] .lrow-words`,
            )
            ?.focus();
          toggleRow(openRow);
        }
      },
    },
    keysOffered && keysOn,
  );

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
    // The open row and folds go on with the entry, so that the way back to
    // it from an issue finds them; its place is the old filters' and does not.
    const { open, folds } = stateObject(window.history.state);
    navigate(address({ ...filters, ...change }), {
      replace: true,
      state: {
        ...(open === undefined ? {} : { open }),
        ...(folds === undefined ? {} : { folds }),
      },
    });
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
        page: placeKept(
          keepSince(
            {
              ...next,
              issues: [...page.issues, ...next.issues],
            },
            page,
          ),
          doneNow.current,
        ),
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
            opening ? FIRST_ROWS : depthOf(had) + MORE_ROWS,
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
          const returned = new Set(last.issues.map((r) => r.id));
          card = {
            rows: [...had.rows, ...last.issues.filter((r) => !seen.has(r.id))],
            cursor: last.cursor ?? null,
            read: true,
            folds: unionFolds(had.folds, last.folds),
            // A held row this page returns is one of the hub's rows again.
            extra: had.extra?.filter((id) => !returned.has(id)),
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
        page: placeKept(
          keepSince(
            pageOfCards(
              cards,
              unionFolds(...BUCKETS.map((b) => cards[b].folds)),
              last.totals,
              offsetOf(last),
            ),
            latest.page,
          ),
          doneNow.current,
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

  const page = shown.kind === "shown" ? shown.page : null;
  // The head says what the last read said until the next one lands, so that
  // the verdict, the groups, the since line and the band do not jump.
  const lastPage = useRef<Page | null>(null);
  if (page !== null) lastPage.current = page;
  // A failed read says nothing, so the read after it starts from nothing too.
  if (shown.kind === "failed") lastPage.current = null;
  const headPage = shown.kind === "loading" ? lastPage.current : page;
  const head = headPage?.totals ?? null;
  const buckets =
    todoMode(filters) && head?.buckets !== undefined ? head.buckets : null;
  const needing =
    buckets === null
      ? 0
      : buckets.needs + (head?.unread ?? 0) + (head?.down ?? 0);
  const sinceFor = page?.sinceFor ?? null;
  const headSince = headPage?.sinceFor ?? null;
  // What changed is counted among open issues, so a list of resolved ones
  // has nothing to say of it.
  const sinceLine =
    headSince !== null &&
    head?.since !== undefined &&
    filters.status !== "resolved"
      ? sinceSentence(head.since, headSince, now)
      : null;
  // The stream and severity picks show while either is set, or once asked
  // for; asked for, they stay until the owner hides them again.
  const extraSet = filters.stream !== "" || filters.severity !== "";
  const [adding, setAdding] = useState(extraSet);
  useEffect(() => {
    if (extraSet) setAdding(true);
  }, [extraSet]);
  const extras = extraSet || adding;
  const windows = useMaintenance();
  // A row of the window carries its phrase; without one on the page, the
  // window of the last day says what happened.
  const rowPhrase = headPage?.issues.find(
    (r) => String(r.maintenance?.id) === filters.maintenance,
  )?.maintenance?.words;
  const lastDay = windows.find((w) => String(w.id) === filters.maintenance);
  const maintenanceWords =
    rowPhrase !== undefined
      ? `after ${rowPhrase}`
      : lastDay !== undefined
        ? `of the window when ${lastDay.words}`
        : "after one window of maintenance";
  // On a phone the sentence and the chips sit behind Filters, open from the
  // start when a filter is set so that the list never hides why it is short.
  const [filtersOpen, setFiltersOpen] = useState(() => filtersSet(filters));
  const anySet = filtersSet(filters);
  useEffect(() => {
    if (anySet) setFiltersOpen(true);
  }, [anySet]);

  return (
    <OnPhone.Provider value={phone}>
      <IssuesHead
        verdict={
          buckets === null
            ? "Issues"
            : verdictOf(buckets, head?.unread ?? 0, head?.down ?? 0)
        }
        needs={needing > 0}
        jumps={buckets === null ? [] : jumpsOf(buckets)}
        meta={
          buckets === null && head !== null ? totalsSentence(head) : undefined
        }
        since={sinceLine}
        notes={<MaintenanceLines windows={windows} now={now} />}
      >
        <SearchField
          value={filters.q}
          onChange={(q) => {
            choose({ q });
          }}
        />
        <FiltersToggle
          open={filtersOpen}
          controls={toolsId}
          onToggle={() => {
            setFiltersOpen(!filtersOpen);
          }}
        />
      </IssuesHead>
      {(sources ?? []).some((s) => s.learning_until_ms > Date.now()) && (
        <p class="muted learning-note">
          {
            "Issues from sources that are still learning are listed here but not yet assessed or alerted on, so the Overview shows fewer. "
          }
          <LearnMore />
        </p>
      )}
      {/* The filters, one sentence of picks set as words, as the board sets
          them, and the type chips at the right. */}
      {(!phone || filtersOpen) && (
        <div
          id={toolsId}
          class="itools"
          role="search"
          aria-labelledby={toolsName}
        >
          <span id={toolsName} class="sr">
            Filter the issues
          </span>
          <p class="sentence">
            {/* Spaces keep the words apart when read as text; the gap lays them out. */}
            <span>Showing</span>{" "}
            <Select
              inline
              label="Status"
              value={filters.status}
              options={STATUSES}
              onChange={(status) => {
                choose({ status: status as Status });
              }}
            />{" "}
            <span>issues on</span>{" "}
            <Select
              inline
              label="Host"
              value={filters.source}
              options={sourceOptions}
              onChange={(source) => {
                choose({ source });
              }}
            />{" "}
            {extras && (
              <>
                <span>in</span>{" "}
                <StreamSelect
                  value={filters.stream}
                  sources={sources}
                  onChange={(stream) => {
                    choose({ stream });
                  }}
                />{" "}
                <span>of</span>{" "}
                <Select
                  inline
                  label="Severity"
                  value={filters.severity}
                  options={SEVERITIES}
                  onChange={(severity) => {
                    choose({ severity });
                  }}
                />{" "}
              </>
            )}
            <span>grouped</span>{" "}
            <Select
              inline
              label="Group by"
              value={filters.group}
              options={GROUPS}
              onChange={(group) => {
                choose({ group: group as Group });
              }}
            />{" "}
            <FilterAdder
              shown={extras}
              set={extraSet}
              onToggle={() => {
                setAdding(!extras);
              }}
            />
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
          {filters.maintenance !== "" && (
            <p class="topic-filter muted">
              {`Only issues ${maintenanceWords}, open and resolved.`}{" "}
              <Link href={address({ ...filters, maintenance: "" })}>
                Show every issue
              </Link>
            </p>
          )}
        </div>
      )}
      {/* The review reads groups, which a window's list does not have. */}
      {head !== null && filters.maintenance === "" && (
        <SuggestBand n={head.suggestions ?? 0} href={reviewHref(filters)} />
      )}
      {/* One region, always present, so that each result is announced. */}
      <p
        role="status"
        aria-live="polite"
        class={result !== null && result === heardOnly ? "result sr" : "result"}
        tabIndex={-1}
      >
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
          <KeyAsk.Provider
            value={{
              ask,
              settle: () => {
                setAsk(null);
              },
            }}
          >
            <OpenRow.Provider value={{ open: openRow, toggle: toggleRow }}>
              <ShownRows.Provider value={shown.page.issues.length}>
                <ShownCards.Provider
                  value={
                    shown.page.cards === undefined
                      ? undefined
                      : depthsShown(shown.page.cards)
                  }
                >
                  <section class="issue-list" aria-label={nounOf(filters)}>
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
                            issues={tickedRows(
                              shown.page.issues,
                              extra,
                              selected,
                            )}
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
                        context={{
                          kinds,
                          now,
                          named: false,
                          since: sinceFor,
                          scope: {
                            filters: filterParams(filters).toString(),
                            group: null,
                          },
                        }}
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
                        readGroup={async (bucket) =>
                          (await readAll(bucket)).rows
                        }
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
                        since={sinceFor}
                        now={now}
                        filters={filterParams(filters).toString()}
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
              </ShownRows.Provider>
            </OpenRow.Provider>
          </KeyAsk.Provider>
        </ListActions.Provider>
      )}
      {shown.kind === "shown" && keysOffered && (
        <KeysHint on={keysOn} onToggle={toggleKeys} />
      )}
    </OnPhone.Provider>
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
  // A row held with what its own action did stays in its group, and the group
  // with it, though the hub already counts it elsewhere. The count is the
  // hub's, unless the held rows are all the group has left.
  const held = (bucket: Bucket) => cards[bucket].rows.length;
  const shows = (bucket: Bucket) => buckets[bucket] > 0 || held(bucket) > 0;
  // The count the group's head shows, which its tick box keeps to.
  const totalOf = (bucket: Bucket) =>
    buckets[bucket] > 0 ? buckets[bucket] : held(bucket);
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
      total={totalOf(bucket)}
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
          total={totalOf(bucket)}
          more={
            buckets[bucket] > depthOf(cards[bucket]) || !cards[bucket].read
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
        context={
          context.scope === undefined
            ? context
            : { ...context, scope: { ...context.scope, group: bucket } }
        }
        grouped
      />
      {bucket === "needs" && unread + down > 0 && (
        <p class="lfoot">
          <Elsewhere unread={unread} down={down} />
        </p>
      )}
    </TodoCard>
  );
  const anything = BUCKETS.some(shows);
  return (
    <div class="igroups">
      {shows("needs")
        ? card("needs")
        : unread + down > 0 && <NeedsLine unread={unread} down={down} />}
      {(["live", "wait", "stopped", "aside"] as const).filter(shows).map(card)}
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
  since: number | null;
  now: number;
  filters: string;
}) {
  // Ungrouped, every member is its own row: that is where a fold's link to
  // the rest of its kind leads. By host, each host's heading already names
  // where a pattern is seen, so a pattern on several hosts is a row under
  // each; so is a topic that more than one host has.
  const items = itemsOf(
    props.page.issues,
    props.group === "none"
      ? []
      : props.page.folds.filter((f) => !holdsAcrossHosts(f)),
  );
  const base = {
    kinds: props.kinds,
    now: props.now,
    since: props.since,
    scope: { filters: props.filters, group: null },
  };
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
        <section class="surface igroup">
          <ItemRows
            items={items}
            context={{ ...base, named: false }}
            grouped={false}
          />
        </section>
      )}
    </div>
  );
}
