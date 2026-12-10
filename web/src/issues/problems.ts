import { api } from "../api";
import { type Filters, filterParams, type TabName } from "./address";
import type { IssueRow } from "./issue";
import { MAX_LIST } from "./kinds";
import type { Bucket, Day } from "./words";

// One row of the table: the issues of one host that share a topic under one
// tab, or an issue with no topic on its own.
export type Problem = {
  // The most urgent of its issues, by which the row is named and opened.
  lead: IssueRow;
  // Its issues, the lead first; the hub lists a thousand at most.
  ids: number[];
  members: number;
  // The most seen first, twenty at most.
  patterns: {
    id: number;
    title: string;
    count: number;
    level: number | null;
  }[];
  // Summed over its issues.
  count: number;
  last_day: number[];
  baseline_per_hour: number | null;
  first_seen_ms: number;
  last_seen_ms: number;
  // How many of its host's issues of its topic, under any tab, were resolved
  // since the earliest open one began.
  resolved?: number;
};

export type ProblemsBody = {
  problems: Problem[];
  // How many problems the tab holds under the filters, over every page.
  total: number;
  offset: number;
  tab: TabName;
  tabs: Record<TabName, number>;
  now_ms: number;
};

// The hub's totals, read beside the problems for what the tabs do not count.
export type Totals = {
  needs: number;
  // Streams not read and hosts out of reach, which need the owner and have no
  // issue of their own.
  unread?: number;
  down?: number;
  suggested_ignores?: number;
  // Open issues outside Set aside whose assessment suggests something.
  suggestions?: number;
  next_digest_ms?: number | null;
  types?: Record<string, number>;
};

type IssuesPage = {
  issues: IssueRow[];
  next: number | null;
  cursor?: string | null;
  totals: Totals | null;
  now_ms?: number;
};

export const PAGE = 50;
// The most issues one action is taken on.
export const MAX_BULK = 1_000;

export function problemsRequest(
  filters: Filters,
  tab: TabName,
  offset: number,
  limit: number,
): string {
  const query = filterParams(filters);
  query.set("tab", tab);
  query.set("sort", filters.sort.key);
  query.set("dir", filters.sort.dir);
  query.set("offset", String(offset));
  query.set("limit", String(limit));
  return `/api/issues/problems?${query.toString()}`;
}

export function readProblems(
  filters: Filters,
  tab: TabName,
  signal?: AbortSignal,
  offset: number = (filters.page - 1) * PAGE,
  limit: number = PAGE,
): Promise<ProblemsBody> {
  return api<ProblemsBody>(
    "GET",
    problemsRequest(filters, tab, offset, limit),
    undefined,
    signal,
  );
}

// The hub's totals under the filters, with one row that is not used: the
// issues' own read is the only one that gives them.
export async function readTotals(
  filters: Filters,
  signal: AbortSignal,
): Promise<{ totals: Totals | null; now: number | null }> {
  const query = filterParams(filters);
  query.set("status", "open");
  query.set("bucket", "needs");
  query.set("limit", "1");
  const page = await api<IssuesPage>(
    "GET",
    `/api/issues?${query.toString()}`,
    undefined,
    signal,
  );
  return { totals: page.totals, now: page.now_ms ?? null };
}

// Every open issue of one of the hub's groups under the filters, page after
// page, up to `cap`. A window of maintenance is given whole by the hub
// whatever group is asked for, so each row is held to the group here.
export async function readGroup(
  filters: Filters,
  bucket: Bucket,
  cap: number = MAX_BULK,
): Promise<{ rows: IssueRow[]; capped: boolean }> {
  const rows: IssueRow[] = [];
  let after: string | null = null;
  for (;;) {
    const query = filterParams(filters);
    query.set("status", "open");
    query.set("bucket", bucket);
    query.set("totals", "0");
    query.set(
      "limit",
      String(Math.min(MAX_LIST, Math.max(1, cap - rows.length))),
    );
    if (after !== null) query.set("after", after);
    const page: IssuesPage = await api<IssuesPage>(
      "GET",
      `/api/issues?${query.toString()}`,
    );
    rows.push(
      ...page.issues.filter(
        (issue) => issue.status !== "resolved" && issue.bucket === bucket,
      ),
    );
    after = page.cursor ?? null;
    if (after === null) return { rows, capped: false };
    if (rows.length >= cap) return { rows, capped: true };
  }
}

// The set aside log patterns whose assessment suggests an ignore rule, as
// the hub counts them: of a stream, and never one a hard rule raised.
export function suggestsIgnore(issue: IssueRow): boolean {
  return (
    issue.kind === "log" &&
    issue.stream !== null &&
    !issue.hard_rule &&
    issue.action === "ignore_pattern"
  );
}

// Each issue of the problems given, as a row an action can be taken on. A
// problem of one issue is its lead; one of several is read from the hub by
// its host and topic, and held to the ids the problem lists.
export async function issuesOf(problems: Problem[]): Promise<IssueRow[]> {
  const found: IssueRow[] = [];
  for (const problem of problems) {
    const { lead } = problem;
    if (problem.members <= 1 || !lead.topic) {
      found.push(lead);
      continue;
    }
    const wanted = new Set(problem.ids);
    const rows = new Map<number, IssueRow>([[lead.id, lead]]);
    let before: number | null = null;
    while (rows.size < wanted.size) {
      const query = new URLSearchParams({
        status: "all",
        source_id: String(lead.source.id),
        topic: lead.topic,
        totals: "0",
        limit: String(MAX_LIST),
      });
      if (before !== null) query.set("before_id", String(before));
      const page: IssuesPage = await api<IssuesPage>(
        "GET",
        `/api/issues?${query.toString()}`,
      );
      for (const issue of page.issues) {
        if (wanted.has(issue.id)) rows.set(issue.id, issue);
      }
      before = page.next;
      if (before === null) break;
    }
    // In the problem's own order, the lead first.
    found.push(
      ...problem.ids.flatMap((id) => {
        const row = rows.get(id);
        return row === undefined ? [] : [row];
      }),
    );
  }
  return found;
}

// Every problem of a tab under the filters, page after page, until the issues
// they hold reach `cap`.
export async function everyProblem(
  filters: Filters,
  tab: TabName,
  cap: number = MAX_BULK,
): Promise<Problem[]> {
  const found: Problem[] = [];
  let issues = 0;
  for (;;) {
    const body = await readProblems(
      filters,
      tab,
      undefined,
      found.length,
      MAX_LIST,
    );
    for (const problem of body.problems) {
      found.push(problem);
      issues += problem.ids.length;
    }
    if (
      body.problems.length === 0 ||
      found.length >= body.total ||
      issues >= cap
    ) {
      return found;
    }
  }
}

// What a problem's hours hold, for its rate and its strip.
export function dayOf(problem: Problem): Day {
  return {
    last_day: problem.last_day,
    // Hours of presence are one issue's own; several patterns are counted.
    present: problem.members > 1 ? null : (problem.lead.present ?? null),
    baseline_per_hour: problem.baseline_per_hour,
  };
}
