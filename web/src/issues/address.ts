import { MAX_SEARCH } from "./kinds";

// The tabs of the page, by what there is to do, as the hub names them.
export const TABS = ["needs", "ongoing", "quiet", "aside", "resolved"] as const;
export type TabName = (typeof TABS)[number];

export type SortKey =
  "state" | "issue" | "host" | "svc" | "began" | "last" | "seen";
export type Sort = { key: SortKey; dir: "asc" | "desc" };

const SORT_KEYS: readonly SortKey[] = [
  "state",
  "issue",
  "host",
  "svc",
  "began",
  "last",
  "seen",
];

export const TYPES = [
  "observation",
  "critical",
  "error",
  "warning",
  "info",
  "debug",
  "other",
] as const;

export const SEVERITIES = ["alert", "digest", "ignore"] as const;

export type Filters = {
  // Null where the address names none, and the page chooses the first tab
  // that holds anything.
  tab: TabName | null;
  source: string;
  stream: string;
  q: string;
  // An observation, or a log pattern by its level; "" for every type.
  type: string;
  severity: string;
  // The issues of one topic on any host, reached from an issue's pane.
  topic: string;
  // The issues one window of maintenance linked.
  maintenance: string;
  sort: Sort;
  // The table's page, from 1.
  page: number;
};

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

function within<T extends string>(all: readonly T[], value: string | null) {
  return all.find((one) => one === value) ?? null;
}

// The figures and times sort largest first, words and what to do from the top.
export function firstDir(key: SortKey): "asc" | "desc" {
  return key === "seen" || key === "began" || key === "last" ? "desc" : "asc";
}

// A column asked for again turns round; another starts as it reads best.
export function nextSort(sort: Sort, key: SortKey): Sort {
  if (sort.key !== key) return { key, dir: firstDir(key) };
  return { key, dir: sort.dir === "asc" ? "desc" : "asc" };
}

// Anything in the address the hub would refuse is read as no filter at all.
// The parts of an address of the page before it (`view`, `group`, `range`)
// say nothing here and are passed over, and so does `as`, which says which
// pane is open (`groupPane`).
export function filtersOf(query: URLSearchParams): Filters {
  const source = query.get("source") ?? "";
  const stream = query.get("stream") ?? "";
  const q = query.get("q") ?? "";
  const severity = query.get("severity") ?? "";
  const maintenance = query.get("maintenance") ?? "";
  const page = query.get("page") ?? "";
  const key = within(SORT_KEYS, query.get("sort")) ?? "state";
  const dir = within(["asc", "desc"] as const, query.get("dir"));
  return {
    // An old address of the resolved issues is their tab.
    tab:
      within(TABS, query.get("tab")) ??
      (query.get("status") === "resolved" ? "resolved" : null),
    source: ID.test(source) ? source : "",
    stream: ID.test(stream) ? stream : "",
    q: q.length <= MAX_SEARCH ? q : "",
    // An old address by kind keeps what it showed where it can.
    type:
      within(TYPES, query.get("type")) ??
      (query.get("kind") === "observation" ? "observation" : ""),
    severity: within(SEVERITIES, severity) ?? "",
    topic: topicOf(query.get("topic")),
    maintenance: ID.test(maintenance) ? maintenance : "",
    sort: { key, dir: dir ?? firstDir(key) },
    page: PAGE_NUMBER.test(page) ? Number(page) : 1,
  };
}

// Whether the address opens the pane of an issue's topic group.
export function groupPane(query: URLSearchParams): boolean {
  return query.get("as") === "group";
}

// What an address of the page before this one opened in place: a row of its
// list or its table, which was an issue, or a story.
export function openedBefore(
  query: URLSearchParams,
): { issue: string } | { story: string } | null {
  const story = query.get("story") ?? "";
  if (ID.test(story)) return { story };
  for (const name of ["row", "open"]) {
    const value = query.get(name) ?? "";
    if (ID.test(value)) return { issue: value };
    if (value.startsWith("s") && ID.test(value.slice(1))) {
      return { story: value.slice(1) };
    }
  }
  return null;
}

// The list's address, or with `issue` the address of that issue's pane over
// the same list, or with `group` too of the pane of its topic group.
export function address(
  filters: Filters,
  issue?: number | string,
  group = false,
): string {
  const query = new URLSearchParams();
  if (filters.tab !== null) query.set("tab", filters.tab);
  if (filters.source !== "") query.set("source", filters.source);
  if (filters.stream !== "") query.set("stream", filters.stream);
  if (filters.q !== "") query.set("q", filters.q);
  if (filters.type !== "") query.set("type", filters.type);
  if (filters.severity !== "") query.set("severity", filters.severity);
  if (filters.topic !== "") query.set("topic", filters.topic);
  if (filters.maintenance !== "") {
    query.set("maintenance", filters.maintenance);
  }
  if (filters.sort.key !== "state") query.set("sort", filters.sort.key);
  if (filters.sort.dir !== firstDir(filters.sort.key)) {
    query.set("dir", filters.sort.dir);
  }
  if (filters.page > 1) query.set("page", String(filters.page));
  if (issue !== undefined && group) query.set("as", "group");
  const search = query.toString();
  const path = issue === undefined ? "/issues" : `/issues/${String(issue)}`;
  return search === "" ? path : `${path}?${search}`;
}

// The filters as the hub reads them, for the problems and for the issues.
export function filterParams(filters: Filters): URLSearchParams {
  const query = new URLSearchParams();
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

// Narrowed by more than the search and the type: said in a line of its own,
// with the way back to every open issue.
export function narrowed(filters: Filters): boolean {
  return (
    filters.source !== "" ||
    filters.stream !== "" ||
    filters.severity !== "" ||
    filters.topic !== "" ||
    filters.maintenance !== ""
  );
}

// The review of the suggestions, under the list's own filters.
export function reviewHref(filters: Filters): string {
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
