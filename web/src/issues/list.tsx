import { Fragment } from "preact";
import { useContext, useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { LearnMore } from "../learning-note";
import { type MaintenanceWindow, useMaintenance } from "../maintenance";
import { Link, navigate, useQuery } from "../router";
import { useSources } from "../streams";
import { RunContext } from "../tab";
import { useToast } from "../toast";
import { messageOf, useTitle } from "../ui";
import { axisOf, type ListGroup, TimeList, type Unit } from "./by-time";
import {
  type Act,
  Ask,
  IssuePanel,
  MUTE_DAY,
  RulesWhere,
  WindowPanel,
} from "./detail";
import type { IssueRow } from "./issue";
import { typing, useFinePointer, useKeysSetting } from "./keys";
import { MAX_LIST, MAX_SEARCH, typeOf } from "./kinds";
import {
  fits,
  type ListAction,
  outcomeText,
  rowSuggestion,
  runAction,
} from "./list-actions";
import { issueName, type Range, rangeHours } from "../dashboard/timeline-model";
import { useIssueHours } from "./hours";
import { WhereItHurts } from "./hurts";
import { DRAWER_ID, type Grouping, IssueTable, type TableGroup } from "./table";
import { type Story, shownMembers } from "./stories";
import { StoryPart } from "./story-part";
import { StoryPanel } from "./story-panel";
import { undoOf } from "./undo";
import { type Bucket, SHOWN, type Sort, stateName, TITLES } from "./words";

type Status = "open" | "resolved" | "all";
type View = "list" | "table" | "where";

export type Filters = {
  status: Status;
  source: string;
  stream: string;
  q: string;
  // An observation, or a log pattern by its level; "" for every type.
  type: string;
  severity: string;
  // The issues of one topic on any host, reached from the issue page.
  topic: string;
  // The issues one window of maintenance linked, open and resolved together.
  maintenance: string;
  // How the table groups its rows; the list is always by what to do.
  group: Grouping;
  view: View;
  // The list's period, a day unless the week is asked for.
  range: Range;
  // The row opened in place on the list: an issue's id, a window's as `w`
  // and its id, or a story's as `s` and its id.
  open: string;
  // The issue in the table's panel.
  row: string;
  // The table's page, from 1.
  page: number;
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
  suggestions?: number;
};

type Page = {
  issues: IssueRow[];
  next: number | null;
  cursor?: string | null;
  // Null on a read that went without, which is every read but a page's first.
  totals: Totals | null;
  now_ms?: number;
};

// A page of the table as the hub answers it.
type TableBody = {
  issues: IssueRow[];
  total: number;
  offset: number;
  groups: TableGroup[];
};

type TableRead = TableBody & { key: string };

const TABLE_PAGE = 50;

// The totals are the same for every group, so all but a page's first read
// go without them.
const NO_TOTALS = { totals: "0" };

// A group's rows as read so far, and where its next page starts.
type GroupRead = { rows: IssueRow[]; cursor: string | null };

type Data = {
  totals: Totals;
  // The hub's clock when it answered, and how far it is ahead of this
  // browser's.
  now: number;
  offset: number;
  groups: Partial<Record<Bucket, GroupRead>>;
  // Not grouped by what to do: one list, paged by id.
  flat: GroupRead | null;
  // The stories, each a row of the group of its most urgent member, which
  // its members leave.
  stories: Story[];
  // False when read for where it hurts, which needs only the totals: the
  // groups and stories are read when another view is chosen.
  whole: boolean;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; data: Data };

// The types as the chips name them. Critical shows while the hub counts any;
// Debug and Other, which in practice are set aside, only while chosen.
const TYPES: [string, string][] = [
  ["observation", "Observation"],
  ["critical", "Critical"],
  ["error", "Error"],
  ["warning", "Warning"],
  ["info", "Info"],
  ["debug", "Debug"],
  ["other", "Other"],
];
const ALWAYS = new Set(["observation", "error", "warning", "info"]);
const TYPE_CLASS: Record<string, string> = {
  observation: "t-obs",
  critical: "t-error",
  error: "t-error",
  warning: "t-warning",
  info: "t-info",
  debug: "t-info",
  other: "t-info",
};

const SEVERITIES: Record<string, string> = {
  alert: "alert",
  digest: "digest",
  ignore: "noise",
};

const PAGE = 50;
// What can wait is covered by the digest, so only its latest few are rows
// until the owner asks for the rest.
const WAIT_FIRST = 3;
const MAX_BULK = 1_000;
const TYPING_MS = 300;
// The hub refuses a longer topic.
const MAX_TOPIC = 60;
const ID = /^[1-9]\d{0,15}$/;
const PAGE_NUMBER = /^[1-9]\d{0,5}$/;

function topicOf(value: string | null): string {
  if (value === null) return "";
  // A pair of surrogates is one character to the hub.
  const length = value.replace(/[\uD800-\uDBFF][\uDC00-\uDFFF]/g, "_").length;
  return length <= MAX_TOPIC ? value : "";
}

// Anything in the address the hub would refuse is read as no filter at all.
export function filtersOf(query: URLSearchParams): Filters {
  const status = query.get("status");
  const source = query.get("source") ?? "";
  const stream = query.get("stream") ?? "";
  const q = query.get("q") ?? "";
  const type = query.get("type") ?? "";
  const severity = query.get("severity") ?? "";
  const group = query.get("group");
  const maintenance = query.get("maintenance") ?? "";
  // A story is opened by its own address, from the table and the panels.
  const story = query.get("story") ?? "";
  const open = ID.test(story) ? `s${story}` : (query.get("open") ?? "");
  const row = query.get("row") ?? "";
  const page = query.get("page") ?? "";
  return {
    status: status === "resolved" || status === "all" ? status : "open",
    source: ID.test(source) ? source : "",
    stream: ID.test(stream) ? stream : "",
    q: q.length <= MAX_SEARCH ? q : "",
    // An old address by kind keeps what it showed where it can.
    type: TYPES.some(([t]) => t === type)
      ? type
      : query.get("kind") === "observation"
        ? "observation"
        : "",
    severity: Object.hasOwn(SEVERITIES, severity) ? severity : "",
    topic: topicOf(query.get("topic")),
    maintenance: ID.test(maintenance) ? maintenance : "",
    // An old address grouped by state reads as by what to do, which took
    // its place.
    group:
      group === "host"
        ? "host"
        : group === "todo" || group === "state"
          ? "todo"
          : "none",
    view:
      query.get("view") === "table"
        ? "table"
        : query.get("view") === "where"
          ? "where"
          : "list",
    range: query.get("range") === "168" ? 168 : 24,
    open: /^[ws]?[1-9]\d{0,15}$/.test(open) ? open : "",
    row: ID.test(row) ? row : "",
    page: PAGE_NUMBER.test(page) ? Number(page) : 1,
  };
}

export function address(filters: Filters): string {
  const query = new URLSearchParams();
  if (filters.view !== "list") query.set("view", filters.view);
  if (filters.range === 168) query.set("range", "168");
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
  if (filters.group !== "none") query.set("group", filters.group);
  if (filters.open !== "") query.set("open", filters.open);
  if (filters.row !== "") query.set("row", filters.row);
  if (filters.page > 1) query.set("page", String(filters.page));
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

// The way to the review, only while suggestions wait; the review reads the
// groups, which a window's list does not have.
function Waiting(props: { n: number; href: string }) {
  if (props.n <= 0) return null;
  return (
    <p class="il-review">
      <b>
        {props.n === 1
          ? "1 suggestion is waiting."
          : `${count(props.n)} suggestions are waiting.`}
      </b>{" "}
      <Link href={props.href}>Review them one at a time</Link>
    </p>
  );
}

// What the hub is asked for; the open row, the panel, the view and the
// grouping are the page's own and read nothing again.
function readKey(filters: Filters): string {
  return filterParams(filters).toString();
}

// Open issues are read group by group; resolved or every issue is a list of
// its own, and so is a window's, which the hub gives whole.
function byGroup(filters: Filters): boolean {
  return filters.status === "open" && filters.maintenance === "";
}

// Stories are told over every open issue, so only while narrowed by no more
// than the search and the chips. They are read whatever the view, since a
// change of view reads nothing again.
function storied(filters: Filters): boolean {
  return byGroup(filters) && !narrowed(filters);
}

// A story's members, as the list draws them: open and not set aside.
function membersOf(story: Story): IssueRow[] {
  return shownMembers(story).flatMap((m) =>
    m.issue === null ? [] : [m.issue],
  );
}

// The search finds a story by its title or by any member, as the chips do by
// any member's type.
function storyMatches(story: Story, filters: Filters): boolean {
  const members = membersOf(story);
  const q = filters.q.toLowerCase();
  const words = [
    story.title,
    ...members.map(
      (m) =>
        `${issueName(m)} ${m.title} ${m.source.name} ${m.stream?.name ?? ""}`,
    ),
  ]
    .join(" ")
    .toLowerCase();
  return (
    (q === "" || words.includes(q)) &&
    (filters.type === "" || members.some((m) => typeOf(m) === filters.type))
  );
}

// Whether the hub's filters, as it reads them, find the issue: the search in
// its title or topic, case aside, and the place, type, severity and topic.
function counted(issue: IssueRow, filters: Filters): boolean {
  const q = filters.q.toLowerCase();
  return (
    (q === "" ||
      issue.title.toLowerCase().includes(q) ||
      (issue.topic ?? "").toLowerCase().includes(q)) &&
    (filters.source === "" || String(issue.source.id) === filters.source) &&
    (filters.stream === "" || String(issue.stream?.id) === filters.stream) &&
    (filters.type === "" || typeOf(issue) === filters.type) &&
    (filters.severity === "" || issue.severity === filters.severity) &&
    (filters.topic === "" ||
      (issue.topic ?? "").toLowerCase() === filters.topic.toLowerCase()) &&
    filters.maintenance === ""
  );
}

// Narrowed by more than the search and the chips: said in a line of its own,
// with the way back to every open issue.
function narrowed(filters: Filters): boolean {
  return (
    filters.status !== "open" ||
    filters.source !== "" ||
    filters.stream !== "" ||
    filters.severity !== "" ||
    filters.topic !== "" ||
    filters.maintenance !== ""
  );
}

function request(
  filters: Filters,
  limit: number,
  bucket?: Bucket,
  after?: string | null,
  extra?: Record<string, string>,
): string {
  const query = filterParams(filters);
  query.set("limit", String(Math.min(MAX_LIST, Math.max(1, limit))));
  if (bucket !== undefined) query.set("bucket", bucket);
  if (after !== undefined && after !== null) {
    query.set(bucket === undefined ? "before_id" : "after", after);
  }
  for (const [key, value] of Object.entries(extra ?? {})) {
    query.set(key, value);
  }
  return `/api/issues?${query.toString()}`;
}

function totalsOf(page: Page): Totals {
  if (page.totals === null) throw new Error("The hub sent no totals.");
  return page.totals;
}

function cursorOf(page: Page, bucket?: Bucket): string | null {
  if (bucket !== undefined) return page.cursor ?? null;
  return page.next === null ? null : String(page.next);
}

// Every issue of one read, page after page, up to `cap`.
async function readWhole(
  filters: Filters,
  bucket: Bucket | undefined,
  extra: Record<string, string>,
  cap: number,
): Promise<{ rows: IssueRow[]; capped: boolean }> {
  const rows: IssueRow[] = [];
  let after: string | null = null;
  for (;;) {
    const page: Page = await api<Page>(
      "GET",
      request(filters, Math.min(MAX_LIST, cap - rows.length), bucket, after, {
        ...extra,
        ...NO_TOTALS,
      }),
    );
    rows.push(...page.issues);
    after = cursorOf(page, bucket);
    if (after === null) return { rows, capped: false };
    if (rows.length >= cap) return { rows, capped: true };
  }
}

function verdictOf(needs: number): string {
  if (needs === 0) return "Nothing needs you.";
  return needs === 1
    ? "One thing needs you."
    : `${count(needs)} things need you.`;
}

const COUNT_WORDS: [Bucket, string][] = [
  ["needs", "needs you"],
  ["live", "still happening"],
  ["wait", "can wait"],
  ["stopped", "stopped"],
  ["aside", "set aside"],
];

// The digest is daily, so its time alone says which one, even tomorrow's.
function digestCovers(nextDigestMs: number | null | undefined): string {
  if (nextDigestMs === null || nextDigestMs === undefined) {
    return "The digest covers them.";
  }
  const at = new Date(nextDigestMs);
  const hhmm = `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
  return `The digest at ${hhmm} covers them.`;
}

export function groupNote(
  bucket: Bucket,
  nextDigestMs: number | null | undefined,
): string {
  switch (bucket) {
    case "needs":
      return "You were alerted about these, or they changed since they were assessed.";
    case "live":
      return `Seen in the last hour. ${digestCovers(nextDigestMs)}`;
    case "wait":
      return `Seen today and quiet now. ${digestCovers(nextDigestMs)}`;
    case "stopped":
      return "Not seen for 12 hours or more. Any that come back will say so.";
    case "aside":
      return "Judged harmless, muted, or on a host you turned off. They never alert.";
  }
}

function SearchField(props: {
  value: string;
  onChange: (value: string) => void;
  field: { current: HTMLInputElement | null };
}) {
  const [text, setText] = useState(props.value);
  const onChange = useRef(props.onChange);
  onChange.current = props.onChange;
  // The address changes it too, when the filters are cleared.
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
  return (
    <input
      ref={props.field}
      class="il-search"
      type="search"
      placeholder="Search issues"
      aria-label="Search issues"
      aria-keyshortcuts="/"
      maxLength={MAX_SEARCH}
      spellcheck={false}
      autocapitalize="off"
      value={text}
      onInput={(event) => {
        setText(event.currentTarget.value);
      }}
      onKeyDown={(event) => {
        if (event.key === "Escape") event.currentTarget.blur();
      }}
    />
  );
}

function Chips(props: {
  value: string;
  counts: Record<string, number> | undefined;
  onChange: (type: string) => void;
}) {
  const counts = props.counts ?? {};
  const shown = TYPES.filter(
    ([type]) =>
      ALWAYS.has(type) ||
      (type === "critical" && (counts[type] ?? 0) > 0) ||
      type === props.value,
  );
  return (
    <div class="il-chips" role="group" aria-label="Type">
      <button
        type="button"
        class="il-chip all"
        aria-pressed={props.value === ""}
        onClick={() => {
          props.onChange("");
        }}
      >
        Every type
      </button>
      {shown.map(([type, label]) => (
        <button
          key={type}
          type="button"
          class={`il-chip ${TYPE_CLASS[type] ?? "t-info"}`}
          aria-pressed={props.value === type}
          onClick={() => {
            props.onChange(type);
          }}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

function Kbd(props: { children: string }) {
  return <kbd>{props.children}</kbd>;
}

// The keys the page answers to, and the way to turn them off; off, only the
// way to turn them on again.
function Keys(props: { on: boolean; table: boolean; onToggle: () => void }) {
  const toggle = (
    <button type="button" class="il-keys-toggle" onClick={props.onToggle}>
      {props.on ? "Turn the shortcuts off" : "Turn the shortcuts on"}
    </button>
  );
  return (
    <div class="il-keys">
      {props.on && (
        <>
          <span aria-hidden="true">
            <Kbd>J</Kbd> <Kbd>K</Kbd> move
          </span>
          <span aria-hidden="true">
            <Kbd>Enter</Kbd> open
          </span>
          {props.table && (
            <span aria-hidden="true">
              <Kbd>X</Kbd> select
            </span>
          )}
          <span aria-hidden="true">
            <Kbd>E</Kbd> resolve
          </span>
          <span aria-hidden="true">
            <Kbd>M</Kbd> mute
          </span>
          <span aria-hidden="true">
            <Kbd>Z</Kbd> undo
          </span>
          <span aria-hidden="true">
            <Kbd>/</Kbd> search
          </span>
        </>
      )}
      {toggle}
    </div>
  );
}

type Undo = { run: () => Promise<void> };

type Asking =
  | { what: "clear"; rows: IssueRow[]; capped: boolean }
  | { what: "rules"; rows: IssueRow[]; capped: boolean }
  | { what: "bulk-ignore"; rows?: IssueRow[] }
  | { what: "row-ignore"; id: number };

function rowsOf(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>(".issue-list [data-row]")];
}

function focusedRow(): string | null {
  const active = document.activeElement;
  if (!(active instanceof Element)) return null;
  // A table row is held by the button in its name, which its box sits beside.
  const row =
    active.closest<HTMLElement>("[data-row]") ??
    active.closest("tr")?.querySelector<HTMLElement>("[data-row]");
  return row?.dataset.row ?? null;
}

export function IssueList(props: { onNeeds?: (n: number) => void }) {
  // The heading is a verdict that changes; the tab names the page.
  useTitle("Issues");
  const query = useQuery();
  const filters = filtersOf(query);
  const key = readKey(filters);
  const table = filters.view === "table";
  const where = filters.view === "where";
  const [sourcesRead, setSourcesRead] = useState(0);
  const sources = useSources(sourcesRead);
  const windows = useMaintenance();
  const toast = useToast();
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const shownNow = useRef<Shown>(shown);
  shownNow.current = shown;
  // How many rows of each group the list shows; the table shows all it has.
  const [depths, setDepths] = useState<Record<string, number>>({});
  const [asideOpen, setAsideOpen] = useState(false);
  const [picked, setPicked] = useState<ReadonlySet<number>>(new Set());
  const [sort, setSort] = useState<Sort>({ key: "state", dir: 1 });
  const [tableRead, setTableRead] = useState<TableRead | null>(null);
  const [tableVersion, setTableVersion] = useState(0);
  // Every row that matches is ticked, not only those on the page.
  const [allMatching, setAllMatching] = useState(false);
  const [hurtsOrder, setHurtsOrder] = useState<"most" | "host">("most");
  const [asking, setAsking] = useState<Asking | null>(null);
  const [busy, setBusy] = useState(false);
  const busyNow = useRef(false);
  const [refresh, setRefresh] = useState(0);
  const undos = useRef<Undo[]>([]);
  const reading = useRef<AbortController | null>(null);
  const search = useRef<HTMLInputElement | null>(null);
  const fine = useFinePointer();
  const [keysOn, toggleKeys] = useKeysSetting();
  const keys = fine && keysOn;

  function choose(change: Partial<Filters>) {
    const was = filtersOf(new URLSearchParams(window.location.search));
    const next = { ...was, ...change };
    // Another filter or grouping is another table, read from its first page.
    if (
      change.page === undefined &&
      (readKey(next) !== readKey(was) || next.group !== was.group)
    ) {
      next.page = 1;
    }
    navigate(address(next), { replace: true });
  }

  function depthOf(bucket: Bucket | "flat"): number {
    return depths[bucket] ?? (bucket === "wait" ? WAIT_FIRST : PAGE);
  }

  // As many as each group shows, or the whole of each in the table, which
  // sorts and ticks across them all.
  function limitOf(bucket: Bucket | "flat", had?: GroupRead): number {
    return Math.min(MAX_LIST, Math.max(depthOf(bucket), had?.rows.length ?? 0));
  }

  function tableRequest(asked: Filters, offset: number, limit: number): string {
    const query = filterParams(asked);
    query.set("sort", sort.key);
    query.set("dir", sort.dir === 1 ? "asc" : "desc");
    query.set("group", asked.group);
    query.set("offset", String(offset));
    query.set("limit", String(limit));
    return `/api/issues/table?${query.toString()}`;
  }

  // Every row of the table that matches, the first MAX_BULK at most, for an
  // action over all of them.
  async function everyMatch(): Promise<IssueRow[]> {
    const asked = filtersOf(new URLSearchParams(window.location.search));
    const rows: IssueRow[] = [];
    for (;;) {
      const body = await api<TableBody>(
        "GET",
        tableRequest(
          asked,
          rows.length,
          Math.min(MAX_LIST, MAX_BULK - rows.length),
        ),
      );
      rows.push(...body.issues);
      if (
        body.issues.length === 0 ||
        rows.length >= body.total ||
        rows.length >= MAX_BULK
      ) {
        return rows;
      }
    }
  }

  async function bulk(action: ListAction) {
    try {
      const targets = allMatching ? await everyMatch() : pickedRows;
      await act(targets, action);
    } catch (caught) {
      toast(messageOf(caught));
    }
    setAllMatching(false);
  }

  async function read(signal: AbortSignal, had: Data | null): Promise<Data> {
    const asked = filtersOf(new URLSearchParams(window.location.search));
    // Beside the groups, which hold the members too; the list takes them out.
    // The table and where it hurts read their own rows, and need only the totals.
    if (asked.view !== "list") {
      const page = await api<Page>(
        "GET",
        request(asked, 1, byGroup(asked) ? "needs" : undefined),
        undefined,
        signal,
      );
      const now = page.now_ms ?? Date.now();
      return {
        totals: totalsOf(page),
        now,
        offset: now - Date.now(),
        groups: {},
        flat: null,
        stories: [],
        whole: false,
      };
    }
    const reading = storied(asked) ? readStories(signal) : Promise.resolve([]);
    if (!byGroup(asked)) {
      const page = await api<Page>(
        "GET",
        request(asked, limitOf("flat", had?.flat ?? undefined)),
        undefined,
        signal,
      );
      return {
        totals: totalsOf(page),
        now: page.now_ms ?? Date.now(),
        offset: (page.now_ms ?? Date.now()) - Date.now(),
        groups: {},
        flat: { rows: page.issues, cursor: cursorOf(page) },
        stories: [],
        whole: true,
      };
    }
    const buckets: Bucket[] = asideOpen ? [...SHOWN, "aside"] : [...SHOWN];
    const pages = await Promise.all(
      buckets.map((bucket, i) =>
        api<Page>(
          "GET",
          request(
            asked,
            limitOf(bucket, had?.groups[bucket]),
            bucket,
            undefined,
            i === 0 ? {} : NO_TOTALS,
          ),
          undefined,
          signal,
        ),
      ),
    );
    const first = pages[0] as Page;
    const fresh = await reading;
    const groups: Partial<Record<Bucket, GroupRead>> = {};
    buckets.forEach((bucket, i) => {
      const page = pages[i] as Page;
      groups[bucket] = { rows: page.issues, cursor: cursorOf(page, bucket) };
    });
    const now = first.now_ms ?? Date.now();
    return {
      totals: totalsOf(first),
      now,
      offset: now - Date.now(),
      groups,
      flat: null,
      stories: fresh,
      whole: true,
    };
  }

  async function readStories(signal: AbortSignal): Promise<Story[]> {
    try {
      const found = await api<{ stories: Story[] }>(
        "GET",
        "/api/stories",
        undefined,
        signal,
      );
      return found.stories.filter((story) => story.group !== null);
    } catch (caught) {
      if (signal.aborted) throw caught;
      // Without its stories the list is still whole, one issue to a row.
      return [];
    }
  }

  async function load(fresh: boolean) {
    reading.current?.abort();
    const controller = new AbortController();
    reading.current = controller;
    const had =
      shownNow.current.kind === "shown" ? shownNow.current.data : null;
    if (fresh) setShown({ kind: "loading" });
    else setTableVersion((n) => n + 1);
    try {
      const data = await read(controller.signal, fresh ? null : had);
      if (controller.signal.aborted) return;
      setShown({ kind: "shown", data });
      props.onNeeds?.(data.totals.needs);
    } catch (caught) {
      if (controller.signal.aborted) return;
      if (fresh || had === null) {
        setShown({ kind: "failed", message: messageOf(caught) });
      } else {
        toast(messageOf(caught));
      }
    }
  }

  useEffect(() => {
    setPicked(new Set());
    setAsking(null);
    setDepths({});
    void load(true);
    return () => {
      reading.current?.abort();
    };
  }, [key]);

  // The table's page, sorted and grouped by the hub over every row that
  // matches; read again when the page's other reads are.
  const tableKey = table
    ? tableRequest(filters, (filters.page - 1) * TABLE_PAGE, TABLE_PAGE)
    : "";
  useEffect(() => {
    if (tableKey === "") return;
    const controller = new AbortController();
    api<TableBody>("GET", tableKey, undefined, controller.signal).then(
      (body) => {
        if (body.issues.length === 0 && body.total > 0 && body.offset > 0) {
          choose({ page: Math.ceil(body.total / TABLE_PAGE) });
          return;
        }
        setTableRead({ key: tableKey, ...body });
      },
      (caught: unknown) => {
        if (!controller.signal.aborted) toast(messageOf(caught));
      },
    );
    return () => {
      controller.abort();
    };
  }, [tableKey, tableVersion]);
  // Another page, sort or grouping is other rows, so nothing stays ticked.
  useEffect(() => {
    setPicked(new Set());
    setAllMatching(false);
  }, [tableKey]);

  useEffect(() => {
    if (asideOpen) void load(false);
  }, [asideOpen]);

  useEffect(() => {
    const latest = shownNow.current;
    if (
      latest.kind === "shown" &&
      !latest.data.whole &&
      filters.view === "list"
    ) {
      void load(false);
    }
  }, [filters.view]);

  // A page left open stays true: it reads again after each of the hub's
  // reads and when the tab comes back, but never under the owner's hand.
  const run = useContext(RunContext);
  const lastRun = run?.lastMs ?? null;
  const seenRun = useRef(lastRun);
  const waiting = useRef(false);
  const holding = picked.size > 0 || asking !== null || busy;
  function again() {
    if (shownNow.current.kind !== "shown") return;
    if (holding) waiting.current = true;
    else void load(false);
  }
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
    void load(false);
  }, [holding]);

  const data = shown.kind === "shown" ? shown.data : null;
  const now = data?.now ?? Date.now();

  function loaded(): IssueRow[] {
    if (table) return tableRead?.issues ?? [];
    const current = shownNow.current;
    if (current.kind !== "shown") return [];
    const { groups, flat } = current.data;
    if (flat !== null) return flat.rows;
    return [...SHOWN, "aside" as const].flatMap((b) => groups[b]?.rows ?? []);
  }

  function issueOf(id: number): IssueRow | null {
    return loaded().find((r) => r.id === id) ?? null;
  }

  // The rows the table shows: open issues outside Set aside, which the
  // sentence under it counts apart, or the whole list when not by group.
  function tableRows(): IssueRow[] {
    if (table) return tableRead?.issues ?? [];
    if (data === null) return [];
    if (data.flat !== null) return data.flat.rows;
    return SHOWN.flatMap((b) => data.groups[b]?.rows ?? []);
  }

  async function act(targets: IssueRow[], action: ListAction) {
    const fitting = targets.filter((t) => fits(t, action));
    if (busyNow.current || targets.length === 0) return;
    busyNow.current = true;
    setBusy(true);
    const at = rowsOf().findIndex((el) => el.dataset.row === focusedRow());
    const hubNow = () => Date.now() + (data?.offset ?? 0);
    try {
      const outcome = await runAction(targets, action);
      const text = outcomeText(action, outcome);
      const before = new Map(fitting.map((t) => [t.id, t]));
      const backs = outcome.done
        .map((answer) =>
          undoOf(action, before.get(answer.id) ?? answer, answer, hubNow),
        )
        .filter((u): u is () => Promise<void> => u !== null);
      const undo =
        backs.length > 0
          ? {
              run: async () => {
                for (const back of backs) await back();
              },
            }
          : null;
      if (undo !== null) undos.current.push(undo);
      const resolved = action.kind === "resolve" ? outcome.done : [];
      toast(
        text,
        undo === null
          ? undefined
          : () => {
              void takeBack(undo);
            },
        resolved.length > 0
          ? {
              // A reason given after the resolve, kept with each it resolved.
              reason: async (why: string) => {
                for (const issue of resolved) {
                  await api("POST", `/api/issues/${String(issue.id)}/reason`, {
                    reason: why,
                  });
                }
                return "Reason kept.";
              },
            }
          : {},
      );
      // What failed stays ticked, to be tried again or looked at.
      const failed = new Set(outcome.failed.map((f) => f.issue.id));
      setPicked((was) => new Set([...was].filter((id) => failed.has(id))));
      const gone = new Set(outcome.done.map((d) => String(d.id)));
      const address = filtersOf(new URLSearchParams(window.location.search));
      if (gone.has(address.open) || gone.has(address.row)) {
        choose({
          ...(gone.has(address.open) ? { open: "" } : {}),
          ...(gone.has(address.row) ? { row: "" } : {}),
        });
      }
      setSourcesRead((n) => n + 1);
      setRefresh((n) => n + 1);
      await load(false);
    } finally {
      busyNow.current = false;
      setBusy(false);
    }
    // The focus goes to the row now in the place of the one acted on.
    if (at >= 0) {
      const rows = rowsOf();
      rows[Math.min(at, rows.length - 1)]?.focus();
    }
  }

  async function takeBack(undo: Undo) {
    undos.current = undos.current.filter((u) => u !== undo);
    try {
      await undo.run();
      toast("Undone.");
    } catch (caught) {
      toast(messageOf(caught));
    }
    setSourcesRead((n) => n + 1);
    setRefresh((n) => n + 1);
    await load(false);
  }

  const onAct: Act = (issues, action) => {
    void act(issues, action);
  };

  async function more(bucket: Bucket | "flat") {
    const current = shownNow.current;
    if (current.kind !== "shown") return;
    const had =
      bucket === "flat" ? current.data.flat : current.data.groups[bucket];
    if (had === null || had === undefined) return;
    const shownRows = Math.min(had.rows.length, depthOf(bucket));
    const want =
      (bucket === "wait" && shownRows <= WAIT_FIRST ? 0 : shownRows) + PAGE;
    setDepths((d) => ({ ...d, [bucket]: Math.max(want, shownRows + 1) }));
    if (had.rows.length >= want || had.cursor === null) return;
    const asked = filtersOf(new URLSearchParams(window.location.search));
    try {
      const page = await api<Page>(
        "GET",
        request(
          asked,
          want - had.rows.length,
          bucket === "flat" ? undefined : bucket,
          had.cursor,
          NO_TOTALS,
        ),
      );
      const latest = shownNow.current;
      if (latest.kind !== "shown") return;
      const known = new Set(had.rows.map((r) => r.id));
      const next: GroupRead = {
        rows: [...had.rows, ...page.issues.filter((r) => !known.has(r.id))],
        cursor: cursorOf(page, bucket === "flat" ? undefined : bucket),
      };
      setShown({
        kind: "shown",
        data:
          bucket === "flat"
            ? { ...latest.data, flat: next }
            : {
                ...latest.data,
                groups: { ...latest.data.groups, [bucket]: next },
              },
      });
    } catch (caught) {
      toast(messageOf(caught));
    }
  }

  async function askWhole(what: "clear" | "rules") {
    try {
      const asked = filtersOf(new URLSearchParams(window.location.search));
      const found =
        what === "clear"
          ? await readWhole(asked, "stopped", {}, MAX_BULK)
          : await readWhole(asked, "aside", { suggested: "1" }, MAX_BULK);
      setAsking({ what, ...found });
    } catch (caught) {
      toast(messageOf(caught));
    }
  }

  // What a key or a button acts on: the ticked rows, else the row that holds
  // the focus, since the keys move it, else the panel's issue or the open
  // row's.
  function targets(): IssueRow[] {
    if (table && picked.size > 0) {
      return tableRows().filter((r) => picked.has(r.id));
    }
    const chosen = table ? filters.row : filters.open;
    const key = focusedRow() ?? chosen;
    if (key.startsWith("s") && data !== null) {
      const story = data.stories.find((s) => `s${String(s.id)}` === key);
      return story === undefined ? [] : membersOf(story);
    }
    const id = Number(key);
    const issue = Number.isInteger(id) && id > 0 ? issueOf(id) : null;
    return issue === null ? [] : [issue];
  }

  // The page's keys, on one listener while they are on.
  const handlers = useRef<(event: KeyboardEvent) => void>(() => {});
  handlers.current = (event: KeyboardEvent) => {
    if (event.defaultPrevented || event.repeat) return;
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (typing(event.target)) return;
    if (document.querySelector('[aria-modal="true"]') !== null) return;
    const name = event.key.toLowerCase();
    if (event.key === "Escape") {
      if (asking !== null) setAsking(null);
      else if (table && filters.row !== "") {
        const id = filters.row;
        choose({ row: "" });
        document
          .querySelector<HTMLElement>(`.issue-list [data-row="${id}"]`)
          ?.focus();
      } else if (!table && filters.open !== "") {
        const id = filters.open;
        choose({ open: "" });
        document
          .querySelector<HTMLElement>(`.issue-list [data-row="${id}"]`)
          ?.focus();
      }
      return;
    }
    if (asking !== null) return;
    if (name === "/") {
      event.preventDefault();
      search.current?.focus();
      return;
    }
    if (name === "j" || name === "k") {
      const rows = rowsOf();
      if (rows.length === 0) return;
      event.preventDefault();
      const here = rows.findIndex((el) => el.dataset.row === focusedRow());
      const next =
        here < 0
          ? 0
          : Math.max(
              0,
              Math.min(rows.length - 1, here + (name === "j" ? 1 : -1)),
            );
      rows[next]?.focus();
      return;
    }
    if (name === "z") {
      const last = undos.current.at(-1);
      // An action already done can be taken back while the groups are read
      // again after it.
      if (last !== undefined) {
        event.preventDefault();
        void takeBack(last);
      }
      return;
    }
    if (name === "x" && table) {
      const id = Number(focusedRow());
      if (!Number.isInteger(id) || id <= 0) return;
      event.preventDefault();
      pick([id], !picked.has(id));
      return;
    }
    if (!["e", "m", "a", "i"].includes(name)) return;
    const issues = targets();
    if (issues.length === 0 || busyNow.current) return;
    event.preventDefault();
    if (name === "e") void act(issues, { kind: "resolve" });
    else if (name === "m") void act(issues, MUTE_DAY);
    else if (name === "i") {
      if (issues.length > 1) setAsking({ what: "bulk-ignore" });
      else if (issues[0] !== undefined && fits(issues[0], { kind: "ignore" })) {
        openFor(issues[0]);
        setAsking({ what: "row-ignore", id: issues[0].id });
      }
    } else if (issues.length === 1 && issues[0] !== undefined) {
      const issue = issues[0];
      const suggested = rowSuggestion(issue);
      if (suggested === null || suggested.run === "copy") return;
      if (suggested.run === "ignore") {
        openFor(issue);
        setAsking({ what: "row-ignore", id: issue.id });
      } else void act([issue], suggested.run);
    }
  };
  useEffect(() => {
    if (!keys) return;
    function down(event: KeyboardEvent) {
      handlers.current(event);
    }
    document.addEventListener("keydown", down);
    return () => {
      document.removeEventListener("keydown", down);
    };
  }, [keys]);

  // An ignore is asked in the issue's own panel, so the panel opens for it.
  function openFor(issue: IssueRow) {
    const id = String(issue.id);
    if (table) {
      if (filters.row !== id) choose({ row: id });
    } else if (filters.open !== id) choose({ open: id });
  }

  function pick(ids: number[], on: boolean) {
    if (!on) setAllMatching(false);
    setPicked((was) => {
      const next = new Set(was);
      for (const id of ids) {
        if (on) next.add(id);
        else next.delete(id);
      }
      return next;
    });
  }

  const totals = data?.totals ?? null;
  const buckets = totals?.buckets;
  // The line counts the rows each group shows: a story is one row of its own
  // group, and its members are no longer rows of theirs.
  function rowsIn(bucket: Bucket, issues: number): number {
    const told = data?.stories ?? [];
    const away = told
      .flatMap(membersOf)
      .filter((m) => m.bucket === bucket).length;
    const own = told.filter((story) => story.group === bucket).length;
    return Math.max(0, issues - away + own);
  }
  const needing =
    (buckets?.needs ?? totals?.needs ?? 0) +
    (totals?.unread ?? 0) +
    (totals?.down ?? 0);
  // A verdict only over the open issues by group, which the hub counts; a
  // list of resolved issues or of a window is headed by the page's name.
  const verdict =
    buckets !== undefined && byGroup(filters) ? verdictOf(needing) : null;
  const noun =
    filters.maintenance !== ""
      ? "issues of this maintenance"
      : filters.status === "resolved"
        ? "resolved issues"
        : filters.status === "all"
          ? "issues"
          : "open issues";

  function panelFor(unit: Unit) {
    if (unit.kind === "window")
      return <WindowPanel window={unit.window} now={now} />;
    if (unit.kind === "story") {
      return (
        <StoryPanel
          story={unit.story}
          members={unit.members}
          axis={axisOf(now, filters.range === 168 ? listWeek : null)}
          keys={keys}
          asking={
            asking?.what === "row-ignore" &&
            unit.members.some((m) => m.id === asking.id)
          }
          onAsk={(open) => {
            setAsking(
              open && unit.members[0] !== undefined
                ? { what: "row-ignore", id: unit.members[0].id }
                : null,
            );
          }}
          onAct={onAct}
          refresh={refresh}
        />
      );
    }
    return (
      <IssuePanel
        issue={unit.issue}
        now={now}
        keys={keys}
        asking={asking?.what === "row-ignore" && asking.id === unit.issue.id}
        onAsk={(open) => {
          setAsking(open ? { what: "row-ignore", id: unit.issue.id } : null);
        }}
        onAct={onAct}
        refresh={refresh}
      />
    );
  }

  function listGroups(d: Data): ListGroup[] {
    if (d.flat !== null) {
      return [
        {
          id: "all",
          title: noun.charAt(0).toUpperCase() + noun.slice(1),
          note: "",
          need: false,
          units: d.flat.rows
            .slice(0, depthOf("flat"))
            .map((issue) => ({ key: String(issue.id), kind: "issue", issue })),
          more:
            d.flat.cursor !== null || d.flat.rows.length > depthOf("flat")
              ? {
                  words: "There are more.",
                  button: "Show more",
                  onMore: () => {
                    void more("flat");
                  },
                }
              : null,
        },
      ];
    }
    const found: ListGroup[] = [];
    const visible: Bucket[] = asideOpen ? [...SHOWN, "aside"] : [...SHOWN];
    const told = explained(windows);
    const inStories = new Set(
      d.stories.flatMap((story) => membersOf(story).map((m) => m.id)),
    );
    for (const bucket of visible) {
      if (bucket === "aside" && told.length > 0)
        found.push(explainedGroup(told));
      const read = d.groups[bucket];
      const total = d.totals.buckets?.[bucket] ?? read?.rows.length ?? 0;
      const extraNeeds =
        bucket === "needs" ? (d.totals.unread ?? 0) + (d.totals.down ?? 0) : 0;
      // Set aside is shown once its read has come.
      if (bucket === "aside" && read === undefined) continue;
      const stories = d.stories.filter((story) => story.group === bucket);
      if (
        total === 0 &&
        extraNeeds === 0 &&
        stories.length === 0 &&
        bucket !== "aside"
      )
        continue;
      // A group shows as many of its own rows as ever, less those its
      // members took into a story elsewhere, as the count beside it says.
      const rows = (read?.rows ?? [])
        .slice(0, depthOf(bucket))
        .filter((issue) => !inStories.has(issue.id));
      // The group's total is of what the filters found, so only the members
      // they would have found are taken from it.
      const elsewhere = d.stories
        .flatMap(membersOf)
        .filter((m) => m.bucket === bucket && counted(m, filters)).length;
      const left = Math.max(0, total - elsewhere - rows.length);
      const hasMore =
        left > 0 ||
        ((read?.cursor ?? null) !== null &&
          (read?.rows.length ?? 0) <= rows.length);
      const clearing =
        asking?.what === "clear" && bucket === "stopped" ? asking : null;
      found.push({
        id: bucket,
        title: TITLES[bucket],
        note: groupNote(bucket, d.totals.next_digest_ms),
        need: bucket === "needs",
        units: [
          ...stories
            .filter((story) => storyMatches(story, filters))
            .map((story): Unit => ({
              key: `s${String(story.id)}`,
              kind: "story",
              story,
              members: membersOf(story),
            })),
          ...rows.map((issue): Unit => ({
            key: String(issue.id),
            kind: "issue",
            issue,
          })),
        ],
        more: hasMore
          ? {
              words:
                left === 0
                  ? "There are more."
                  : bucket === "wait" && rows.length <= WAIT_FIRST
                    ? `${count(left)} more can wait, each on its own.`
                    : `${count(left)} more.`,
              button:
                bucket === "wait" && rows.length <= WAIT_FIRST
                  ? "Show them"
                  : "Show more",
              onMore: () => {
                void more(bucket);
              },
            }
          : null,
        action:
          bucket === "stopped" && total > 0 ? (
            clearing ? (
              <Ask
                title={`Resolve all ${count(clearing.rows.length)} stopped issues?`}
                confirm={`Resolve all ${count(clearing.rows.length)}`}
                onConfirm={() => {
                  const rows = clearing.rows;
                  setAsking(null);
                  void act(rows, { kind: "resolve" });
                }}
                onCancel={() => {
                  setAsking(null);
                }}
              >
                {`Each is resolved, and comes back as new if it is seen again.${clearing.capped ? ` Only the first ${count(MAX_BULK)} are taken.` : ""}`}
              </Ask>
            ) : (
              <button
                type="button"
                class="btn"
                onClick={() => {
                  void askWhole("clear");
                }}
              >
                {`Resolve all ${count(total)}`}
              </button>
            )
          ) : undefined,
        under:
          extraNeeds > 0 ? (
            <p class="il-none">
              {(d.totals.down ?? 0) > 0 && (
                <Link href="/hosts">
                  {d.totals.down === 1
                    ? "1 host cannot be reached"
                    : `${count(d.totals.down ?? 0)} hosts cannot be reached`}
                </Link>
              )}
              {(d.totals.down ?? 0) > 0 && (d.totals.unread ?? 0) > 0 && ". "}
              {(d.totals.unread ?? 0) > 0 && (
                <Link href="/hosts">
                  {d.totals.unread === 1
                    ? "1 stream has not been read yet"
                    : `${count(d.totals.unread ?? 0)} streams have not been read yet`}
                </Link>
              )}
              .
            </p>
          ) : undefined,
      });
    }
    if (!visible.includes("aside") && told.length > 0) {
      found.push(explainedGroup(told));
    }
    return found;
  }

  function explainedGroup(told: MaintenanceWindow[]): ListGroup {
    return {
      id: "explained",
      title: "Explained by a change",
      note: "Began and stopped with an update or a restart. No alert was sent.",
      need: false,
      units: told.map((w) => ({
        key: `w${String(w.id)}`,
        kind: "window",
        window: w,
      })),
      more: null,
    };
  }

  // The windows of the last day, as the list's search and type would show
  // them: a window has no type, and is found by its words or its host.
  function explained(all: MaintenanceWindow[]): MaintenanceWindow[] {
    if (filters.type !== "" || filters.source !== "" || filters.stream !== "")
      return [];
    if (filters.severity !== "" || filters.topic !== "") return [];
    const q = filters.q.toLowerCase();
    return all.filter(
      (w) =>
        q === "" ||
        `${w.words} ${w.events.map((e) => e.host).join(" ")}`
          .toLowerCase()
          .includes(q),
    );
  }

  const aside = buckets?.aside ?? 0;
  const suggestedIgnores = totals?.suggested_ignores ?? 0;
  const asideFoot =
    data !== null && data.flat === null && aside > 0 ? (
      <div class="il-group">
        <div class="il-more il-aside">
          <span>
            <b>{`${count(aside)} set aside.`}</b>
            {` Judged harmless, muted, or on a host you turned off.${suggestedIgnores > 0 ? ` Panoptes suggests an ignore rule for ${count(suggestedIgnores)} of them.` : ""} `}
            <button
              type="button"
              class="il-link"
              aria-expanded={asideOpen}
              onClick={() => {
                setAsideOpen(!asideOpen);
              }}
            >
              {asideOpen ? "Hide them" : "Show them"}
            </button>
          </span>
          <span class="il-more-acts">
            {suggestedIgnores > 0 && (
              <button
                type="button"
                class="btn"
                onClick={() => {
                  void askWhole("rules");
                }}
              >
                {`Add ${count(suggestedIgnores)} suggested ignore rules`}
              </button>
            )}
          </span>
        </div>
        {asking?.what === "rules" && (
          <div class="il-more">
            <Ask
              title={`Add ${plural(asking.rows.length, "ignore rule")}?`}
              confirm="Add the rules"
              onConfirm={() => {
                const rows = asking.rows;
                setAsking(null);
                void act(rows, { kind: "ignore" });
              }}
              onCancel={() => {
                setAsking(null);
              }}
            >
              {`Panoptes stops raising each of these patterns on its stream and resolves its issue.${asking.capped ? ` Only the first ${count(MAX_BULK)} are taken.` : ""} `}
              <RulesWhere many />
            </Ask>
          </div>
        )}
      </div>
    ) : null;

  const groups = data === null ? [] : listGroups(data);
  const weekHours = rangeHours(168, now);
  // The hours of the rows shown, over the week the table's column and the
  // list's longer period draw.
  const tableWeek = useIssueHours(
    table ? tableRows().map((r) => r.id) : [],
    table ? weekHours : null,
  );
  const listWeek = useIssueHours(
    groups.flatMap((g) =>
      g.units.flatMap((u) =>
        u.kind === "issue"
          ? [u.issue.id]
          : u.kind === "story"
            ? u.members.map((m) => m.id)
            : [],
      ),
    ),
    !table && !where && filters.range === 168 ? weekHours : null,
  );
  const empty = data !== null && groups.length === 0 && asideFoot === null;
  const pickedRows = tableRows().filter((r) => picked.has(r.id));
  const ignorable = pickedRows.filter((r) => fits(r, { kind: "ignore" }));
  const tableTotal = tableRead?.total ?? 0;
  const pageTicked =
    tableRows().length > 0 && tableRows().every((r) => picked.has(r.id));
  // What an ignore asked over: every match once they were read, else the ticks.
  const bulkRows =
    asking?.what === "bulk-ignore" && asking.rows !== undefined
      ? asking.rows
      : pickedRows;
  const ignoring = bulkRows.filter((r) => fits(r, { kind: "ignore" }));
  const drawer =
    table && filters.row !== "" ? issueOf(Number(filters.row)) : null;
  const learning = (sources ?? []).some(
    (s) => s.learning_until_ms > Date.now(),
  );
  const clear = address({
    ...filters,
    status: "open",
    source: "",
    stream: "",
    severity: "",
    topic: "",
    maintenance: "",
    open: "",
    row: "",
  });

  return (
    <div class="issue-list">
      <header class="il-head">
        <div>
          <h1>
            {verdict !== null && needing > 0 && (
              <span class="il-pulse" aria-hidden="true" />
            )}
            {verdict ?? "Issues"}
          </h1>
          {verdict !== null && buckets !== undefined && (
            <p class="il-counts">
              {COUNT_WORDS.map(([bucket, words], i) => (
                <Fragment key={bucket}>
                  <b>{count(rowsIn(bucket, buckets[bucket]))}</b>
                  {` ${words}${i < COUNT_WORDS.length - 1 ? ", " : "."}`}
                </Fragment>
              ))}
            </p>
          )}
        </div>
        <div class="il-controls">
          <SearchField
            value={filters.q}
            field={search}
            onChange={(q) => {
              choose({ q, open: "", row: "" });
            }}
          />
          <div class="seg" role="group" aria-label="View">
            <button
              type="button"
              aria-pressed={!table && !where}
              onClick={() => {
                choose({ view: "list", row: "" });
              }}
            >
              Stories
            </button>
            <button
              type="button"
              aria-pressed={table}
              onClick={() => {
                choose({ view: "table", open: "" });
              }}
            >
              Table
            </button>
            <button
              type="button"
              aria-pressed={where}
              onClick={() => {
                choose({ view: "where", open: "", row: "" });
              }}
            >
              Where it hurts
            </button>
          </div>
          {where ? (
            <span class="select-box">
              <select
                class="select"
                aria-label="Order the services"
                value={hurtsOrder}
                onChange={(event) => {
                  setHurtsOrder(
                    event.currentTarget.value === "host" ? "host" : "most",
                  );
                }}
              >
                <option value="most">Most trouble first</option>
                <option value="host">Group by host</option>
              </select>
            </span>
          ) : table ? (
            <span class="select-box">
              <select
                class="select"
                aria-label="Group the table"
                value={filters.group}
                onChange={(event) => {
                  choose({ group: event.currentTarget.value as Grouping });
                }}
              >
                <option value="none">No grouping</option>
                <option value="todo">Group by what to do</option>
                <option value="host">Group by host</option>
              </select>
            </span>
          ) : (
            <div class="seg" role="group" aria-label="Period">
              {([24, 168] as const).map((range) => (
                <button
                  key={range}
                  type="button"
                  aria-pressed={filters.range === range}
                  onClick={() => {
                    choose({ range });
                  }}
                >
                  {range === 24 ? "24 hours" : "7 days"}
                </button>
              ))}
            </div>
          )}
        </div>
      </header>
      <Chips
        value={filters.type}
        counts={totals?.types}
        onChange={(type) => {
          choose({ type, open: "", row: "" });
        }}
      />
      {narrowed(filters) && (
        <p class="il-narrow">
          {`Showing ${noun}`}
          {filters.source !== "" &&
            ` on ${sources?.find((s) => String(s.id) === filters.source)?.name ?? "one host"}`}
          {filters.stream !== "" &&
            ` on ${(() => {
              for (const s of sources ?? []) {
                const found = s.streams.find(
                  (t) => String(t.id) === filters.stream,
                );
                if (found !== undefined) return `${s.name}, ${found.name}`;
              }
              return "one service";
            })()}`}
          {filters.severity !== "" &&
            ` with ${SEVERITIES[filters.severity] ?? filters.severity} severity`}
          {filters.topic !== "" && ` about “${filters.topic}”`}
          {filters.maintenance !== "" &&
            ` ${(() => {
              const w = windows.find(
                (x) => String(x.id) === filters.maintenance,
              );
              return w === undefined
                ? "after one window of maintenance"
                : `after ${w.words}`;
            })()}`}
          {". "}
          <Link href={clear}>Show every open issue</Link>
        </p>
      )}
      {learning && (
        <p class="il-narrow">
          {
            "Issues from hosts that are still learning are listed here but not yet assessed or alerted on, so the Overview shows fewer. "
          }
          <LearnMore />
        </p>
      )}
      {shown.kind === "failed" && (
        <div class="il-failed" role="alert">
          <p>{shown.message}</p>
          <button
            type="button"
            class="btn"
            onClick={() => {
              void load(true);
            }}
          >
            Read again
          </button>
        </div>
      )}
      {shown.kind === "loading" && (
        <p class="il-loading">Reading the issues.</p>
      )}
      {where && shown.kind !== "failed" && (
        <WhereItHurts
          q={filters.q}
          type={filters.type}
          order={hurtsOrder}
          now={now}
          refresh={refresh}
          onService={(name) => {
            choose({ view: "table", q: name, row: "" });
          }}
        />
      )}
      {data !== null && !table && !where && (
        <TimeList
          label={noun.charAt(0).toUpperCase() + noun.slice(1)}
          groups={groups}
          now={now}
          week={filters.range === 168 ? listWeek : null}
          open={filters.open === "" ? null : filters.open}
          onToggle={(key) => {
            setAsking(null);
            choose({ open: filters.open === key ? "" : key });
          }}
          panel={panelFor}
          foot={
            <>
              {empty && (
                <p class="il-empty">
                  {narrowed(filters) || filters.q !== "" || filters.type !== ""
                    ? `No ${noun} match. `
                    : `No ${noun}. `}
                  {(narrowed(filters) ||
                    filters.q !== "" ||
                    filters.type !== "") && (
                    <Link
                      href={address({
                        ...filters,
                        q: "",
                        type: "",
                        open: "",
                        row: "",
                        status: "open",
                        source: "",
                        stream: "",
                        severity: "",
                        topic: "",
                        maintenance: "",
                      })}
                    >
                      Clear the filters
                    </Link>
                  )}
                </p>
              )}
              {asideFoot}
            </>
          }
        />
      )}
      {data !== null && table && (
        <section
          class="il-ledger"
          aria-label={noun.charAt(0).toUpperCase() + noun.slice(1)}
        >
          <IssueTable
            rows={tableRows()}
            reading={tableRead === null}
            week={tableWeek}
            now={now}
            sort={sort}
            onSort={(next) => {
              setSort(next);
              choose({ page: 1 });
            }}
            groups={tableRead?.groups ?? []}
            grouping={filters.group}
            picked={picked}
            onPick={pick}
            chosen={drawer?.id ?? null}
            onChoose={(id) => {
              setAsking(null);
              choose({ row: id === null ? "" : String(id) });
            }}
            empty={`No ${noun} match.`}
            bulk={
              (pickedRows.length > 0 || allMatching) && (
                <div class="it-bulk" role="group" aria-label="Selected issues">
                  <b aria-live="polite">
                    {allMatching
                      ? `All ${count(tableTotal)} that match are selected`
                      : `${count(pickedRows.length)} selected`}
                  </b>
                  {!allMatching &&
                    pageTicked &&
                    tableTotal > pickedRows.length && (
                      <button
                        type="button"
                        class="btn"
                        onClick={() => {
                          setAllMatching(true);
                        }}
                      >
                        {`Select all ${count(tableTotal)} that match`}
                      </button>
                    )}
                  {allMatching && tableTotal > MAX_BULK && (
                    <span>{`Only the first ${count(MAX_BULK)} are acted on.`}</span>
                  )}
                  <button
                    type="button"
                    class="btn primary"
                    onClick={() => {
                      void bulk({ kind: "resolve" });
                    }}
                  >
                    Resolve {keys && <Kbd>E</Kbd>}
                  </button>
                  <button
                    type="button"
                    class="btn"
                    onClick={() => {
                      void bulk(MUTE_DAY);
                    }}
                  >
                    Mute {keys && <Kbd>M</Kbd>}
                  </button>
                  <button
                    type="button"
                    class="btn"
                    aria-disabled={
                      !allMatching && ignorable.length === 0
                        ? "true"
                        : undefined
                    }
                    onClick={() => {
                      if (allMatching) {
                        void everyMatch().then(
                          (rows) => {
                            setAsking({ what: "bulk-ignore", rows });
                          },
                          (caught: unknown) => {
                            toast(messageOf(caught));
                          },
                        );
                      } else if (ignorable.length > 0) {
                        setAsking({ what: "bulk-ignore" });
                      }
                    }}
                  >
                    Add an ignore rule
                  </button>
                  <button
                    type="button"
                    class="btn"
                    onClick={() => {
                      setPicked(new Set());
                      setAllMatching(false);
                    }}
                  >
                    Clear
                  </button>
                  {asking?.what === "bulk-ignore" && (
                    <Ask
                      title={`Ignore ${plural(ignoring.length, "pattern")}?`}
                      confirm={
                        ignoring.length === 1
                          ? "Ignore the pattern"
                          : "Ignore the patterns"
                      }
                      onConfirm={() => {
                        const rows = bulkRows;
                        setAsking(null);
                        setAllMatching(false);
                        void act(rows, { kind: "ignore" });
                      }}
                      onCancel={() => {
                        setAsking(null);
                      }}
                    >
                      {`Panoptes stops raising each pattern on its stream and resolves its issue.${
                        bulkRows.length > ignoring.length
                          ? ` ${count(bulkRows.length - ignoring.length)} selected ${bulkRows.length - ignoring.length === 1 ? "is" : "are"} not a log pattern and will be skipped.`
                          : ""
                      } `}
                      <RulesWhere many={ignoring.length !== 1} />
                    </Ask>
                  )}
                </div>
              )
            }
            foot={
              tableRead !== null &&
              tableTotal > 0 && (
                <div class="il-more">
                  <span>
                    {`Rows ${count(tableRead.offset + 1)} to ${count(tableRead.offset + tableRead.issues.length)} of ${count(tableTotal)}.${byGroup(filters) ? ` ${count(aside)} more are set aside.` : ""}`}
                  </span>
                  <span class="il-more-acts">
                    <button
                      type="button"
                      class="btn"
                      disabled={filters.page <= 1}
                      onClick={() => {
                        choose({ page: filters.page - 1, row: "" });
                      }}
                    >
                      Previous
                    </button>
                    <button
                      type="button"
                      class="btn"
                      disabled={
                        tableRead.offset + tableRead.issues.length >= tableTotal
                      }
                      onClick={() => {
                        choose({ page: filters.page + 1, row: "" });
                      }}
                    >
                      Next
                    </button>
                  </span>
                </div>
              )
            }
          />
        </section>
      )}
      <div class="il-foot">
        {fine && !where && (
          <Keys on={keysOn} table={table} onToggle={toggleKeys} />
        )}
        {filters.status === "open" && filters.maintenance === "" && (
          <Waiting n={totals?.suggestions ?? 0} href={reviewHref(filters)} />
        )}
      </div>
      {drawer !== null && (
        <aside id={DRAWER_ID} class="it-drawer" aria-label="The selected issue">
          <button
            type="button"
            class="btn it-close"
            onClick={() => {
              const id = filters.row;
              choose({ row: "" });
              document
                .querySelector<HTMLElement>(`.issue-list [data-row="${id}"]`)
                ?.focus();
            }}
          >
            Close {keys && <Kbd>Esc</Kbd>}
          </button>
          <p class={drawer.bucket === "needs" ? "it-state need" : "it-state"}>
            {stateName(drawer)}
          </p>
          <IssuePanel
            issue={drawer}
            now={now}
            keys={keys}
            asking={asking?.what === "row-ignore" && asking.id === drawer.id}
            onAsk={(open) => {
              setAsking(open ? { what: "row-ignore", id: drawer.id } : null);
            }}
            onAct={onAct}
            refresh={refresh}
            part={<StoryPart story={drawer.story} />}
          />
        </aside>
      )}
    </div>
  );
}
