import type { TabName } from "./address";
import type { IssueRow } from "./issue";
import type { ListAction } from "./list-actions";
import type { Problem, ProblemsBody } from "./problems";
import { tabOf } from "./words";

// What the page draws of an issue it has acted on while the hub has yet to
// say, or has said but the list has not been read again since. It is drawn
// over the rows read and never kept as if the hub had answered it, so that a
// read that lands meanwhile, or a refusal, leaves nothing behind.
export type Change = {
  // The action it belongs to, so that its answer settles only its own.
  act: number;
  // The row as it is drawn: as expected, as the hub answered, or as it was
  // before, for an undo. Null where only the row's place is known, as for a
  // group's issues before they are read.
  row: IssueRow | null;
  // The tab it now belongs in, where that is known.
  to: TabName | null;
  // A tab it no longer belongs in, where only that is known.
  notIn: TabName | null;
  // How many reads of the list had begun when the hub answered: a read begun
  // after that has the answer in it, and ends the change.
  settled: number | null;
  // For an undo, the row of the list as it stood before the action, and where,
  // so that it is drawn there again even after a read that no longer lists it.
  back?: { problem: Problem; at: number; from: TabName | null };
};

export type Changes = ReadonlyMap<number, Change>;

// The fields an action changes, laid over a row read before it.
export function drawnOver<T extends IssueRow>(
  row: T,
  drawn: IssueRow | null | undefined,
): T {
  if (drawn == null || drawn.id !== row.id) return row;
  return {
    ...row,
    status: drawn.status,
    muted: drawn.muted,
    muted_until_ms: drawn.muted_until_ms,
    pin: drawn.pin,
    bucket: drawn.bucket ?? null,
  };
}

// Where an issue goes once the action is done to it, as far as the page can
// tell before the hub says; the hub's answer then tells it exactly.
export function expected(
  row: IssueRow | null,
  action: ListAction,
  now: number,
  act: number,
): Change {
  const change: Change = {
    act,
    row: null,
    to: null,
    notIn: null,
    settled: null,
  };
  switch (action.kind) {
    case "resolve":
    case "ignore":
      change.to = "resolved";
      if (row !== null)
        change.row = { ...row, status: "resolved", bucket: null };
      return change;
    case "reopen":
      change.notIn = "resolved";
      // Where it lands depends on when it was last seen: the hub says.
      if (row !== null) {
        change.row = {
          ...row,
          status: "open",
          bucket: row.bucket ?? "wait",
        };
      }
      return change;
    case "mute":
      change.to = "aside";
      if (row !== null) {
        change.row = {
          ...row,
          muted: true,
          muted_until_ms:
            action.minutes === null ? null : now + action.minutes * 60_000,
          bucket: "aside",
        };
      }
      return change;
    case "unmute": {
      const still =
        row !== null && (row.pin === "ignore" || row.severity === "ignore");
      if (!still) change.notIn = "aside";
      if (row !== null) {
        change.row = {
          ...row,
          muted: false,
          muted_until_ms: null,
          bucket: still || row.bucket !== "aside" ? row.bucket : "wait",
        };
      }
      return change;
    }
    case "pin":
      if (action.pin === "ignore") change.to = "aside";
      if (row !== null) {
        change.row = {
          ...row,
          pin: action.pin,
          bucket: action.pin === "ignore" ? "aside" : row.bucket,
        };
      }
      return change;
  }
}

// The hub's row, which is where the issue is now.
export function answered(row: IssueRow, act: number, settled: number): Change {
  return { act, row, to: tabOf(row), notIn: null, settled };
}

// The row as it was before an action, put back by an undo: its place is
// known, since the list showed it there.
export function restored(
  row: IssueRow,
  act: number,
  back?: Change["back"],
): Change {
  const change: Change = {
    act,
    row,
    to: tabOf(row),
    notIn: null,
    settled: null,
  };
  if (back !== undefined) change.back = back;
  return change;
}

function leaves(change: Change | undefined, tab: TabName): boolean {
  if (change === undefined) return false;
  if (change.to !== null) return change.to !== tab;
  return change.notIn === tab;
}

// The list as the hub read it with the page's changes drawn over it: a row
// all of whose issues have left the tab is taken out, and its count moved
// where it went, and a row whose lead has changed shows how.
export function overlay(body: ProblemsBody, changes: Changes): ProblemsBody {
  if (changes.size === 0) return body;
  let gone = 0;
  const into = new Map<TabName, number>();
  let touched = false;
  const problems = body.problems.flatMap((problem) => {
    const ids = problem.ids.length > 0 ? problem.ids : [problem.lead.id];
    if (ids.every((one) => leaves(changes.get(one), body.tab))) {
      touched = true;
      gone += 1;
      const to = changes.get(problem.lead.id)?.to ?? null;
      if (to !== null) into.set(to, (into.get(to) ?? 0) + 1);
      return [];
    }
    const drawn = changes.get(problem.lead.id)?.row;
    if (drawn == null) return [problem];
    touched = true;
    return [{ ...problem, lead: drawnOver(problem.lead, drawn) }];
  });
  // An undone row the read no longer lists goes back where it stood.
  const listed = new Set(problems.map((problem) => problem.lead.id));
  const backs = [...changes.values()]
    .flatMap((one) => (one.back === undefined ? [] : [one.back]))
    .filter(
      (back) =>
        tabOf(back.problem.lead) === body.tab &&
        !listed.has(back.problem.lead.id),
    )
    .sort((a, b) => a.at - b.at);
  for (const back of backs) {
    touched = true;
    gone -= 1;
    problems.splice(Math.min(back.at, problems.length), 0, back.problem);
    if (back.from !== null && back.from !== body.tab) {
      into.set(back.from, (into.get(back.from) ?? 0) - 1);
    }
  }
  if (!touched) return body;
  const tabs = { ...body.tabs };
  tabs[body.tab] = Math.max(0, tabs[body.tab] - gone);
  for (const [tab, n] of into) tabs[tab] = Math.max(0, tabs[tab] + n);
  return { ...body, problems, tabs, total: Math.max(0, body.total - gone) };
}

// The changes still to draw over a read of the list that began as the
// `began`th: those the hub has answered before it began are in it.
export function outlasting(changes: Changes, began: number): Changes {
  let dropped = false;
  const left = new Map<number, Change>();
  for (const [id, change] of changes) {
    if (change.settled !== null && change.settled < began) dropped = true;
    else left.set(id, change);
  }
  return dropped ? left : changes;
}
