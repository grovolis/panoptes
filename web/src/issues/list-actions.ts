import { api } from "../api";
import { count, plural } from "../format";
import { messageOf } from "../ui";
import type { IssueRow, Pin } from "./issue";
import type { Problem } from "./problems";

export type ListAction =
  | { kind: "resolve" }
  | {
      kind: "mute";
      minutes: number | null;
      label: string;
      reason?: string;
      // Why, at one tap; see `WHYS`.
      why?: string;
    }
  | { kind: "ignore"; reason?: string; why?: string }
  | { kind: "pin"; pin: Pin; label: string }
  | { kind: "unmute" }
  | { kind: "reopen" };

// The hub's answer to one action on one issue: the row as it is now, with
// the rule an ignore added, null when the rule was already there.
export type Answer = IssueRow & {
  changed?: boolean;
  rule_id?: number | null;
  // What the hub asks in return, when this action made it worth asking.
  offer?: Offer | null;
};

// The hub's offer to send a service's log issues to the digest from now on,
// made the moment the owner's own actions say its alerts are noise. It is a
// suggestion, accepted or dismissed as one.
export type Offer = {
  id: number;
  revision: number;
  // The hub's sentences, which name the service: shown as text.
  title: string;
  why: string;
  stream: { id: number; name: string };
};

export type Outcome = {
  done: Answer[];
  skipped: number;
  failed: { issue: IssueRow; message: string }[];
};

// The mute of the page's own buttons and key: a day at once. The pane's menu
// offers the other lengths.
export const MUTE_DAY: ListAction = {
  kind: "mute",
  minutes: 1440,
  label: "a day",
};

// An ignore needs a log pattern of a stream, and nothing is done to an issue
// already resolved but to reopen it.
export function fits(issue: IssueRow, action: ListAction): boolean {
  if (action.kind === "reopen") return issue.status === "resolved";
  if (issue.status === "resolved") return false;
  if (action.kind === "unmute") return issue.muted;
  if (action.kind === "ignore") {
    return issue.kind === "log" && issue.stream !== null;
  }
  return true;
}

// The hub's answer for each issue of a request on many, in the order sent.
type Result =
  | { id: number; outcome: "done" | "skipped"; issue: Answer }
  | { id: number; outcome: "failed"; detail: string };

// What an action sends besides the issues it is for.
function optionsOf(action: ListAction): Record<string, unknown> {
  const body: Record<string, unknown> = {};
  if (action.kind === "mute") body.for_minutes = action.minutes;
  if (action.kind === "pin") body.pin = action.pin;
  if (action.kind === "mute" || action.kind === "ignore") {
    if (action.reason !== undefined) body.reason = action.reason;
    if (action.why !== undefined) body.why = action.why;
  }
  return body;
}

// The issue's own route, for one alone: its answer is the row itself, with
// the offer the hub may ask in return.
async function actOnOne(
  issue: IssueRow,
  action: ListAction,
  outcome: Outcome,
): Promise<void> {
  const body = optionsOf(action);
  try {
    const after = await api<Answer>(
      "POST",
      `/api/issues/${String(issue.id)}/${action.kind}`,
      Object.keys(body).length > 0 ? body : undefined,
    );
    if (after.changed === false) outcome.skipped += 1;
    else outcome.done.push(after);
  } catch (caught) {
    outcome.failed.push({ issue, message: messageOf(caught) });
  }
}

// One request for every issue that fits, however many are chosen, so that a
// selection costs one round trip; the hub acts on each as its own action
// would, and a failure of one stops nothing after it.
export async function runAction(
  issues: IssueRow[],
  action: ListAction,
): Promise<Outcome> {
  const outcome: Outcome = { done: [], skipped: 0, failed: [] };
  const fitting = issues.filter((issue) => fits(issue, action));
  outcome.skipped = issues.length - fitting.length;
  if (fitting.length === 0) return outcome;
  const [only] = fitting;
  if (fitting.length === 1 && only !== undefined) {
    await actOnOne(only, action, outcome);
    return outcome;
  }
  const byId = new Map(fitting.map((issue) => [issue.id, issue]));
  let results: Result[];
  try {
    ({ results } = await api<{ results: Result[] }>(
      "POST",
      "/api/issues/actions",
      {
        action: action.kind,
        ids: fitting.map((issue) => issue.id),
        ...optionsOf(action),
      },
    ));
  } catch (caught) {
    const message = messageOf(caught);
    for (const issue of fitting) outcome.failed.push({ issue, message });
    return outcome;
  }
  for (const result of results) {
    const issue = byId.get(result.id);
    if (issue === undefined) continue;
    if (result.outcome === "failed") {
      outcome.failed.push({ issue, message: result.detail });
    } else if (result.outcome === "skipped") {
      // Resolved by a pass or another tab before this request came.
      outcome.skipped += 1;
    } else {
      outcome.done.push(result.issue);
    }
  }
  return outcome;
}

// One issue on its own is told without a count, as a pane's own action
// reads.
function doneText(action: ListAction, n: number, alone: boolean): string {
  if (alone) {
    switch (action.kind) {
      case "resolve":
        return "Resolved.";
      case "mute":
        return action.minutes === null
          ? "Muted until you unmute."
          : `Muted for ${action.label}.`;
      case "ignore":
        return "The pattern is ignored from now on, and its issue is resolved.";
      case "pin":
        return `Set to ${action.label}.`;
      case "unmute":
        return "Unmuted.";
      case "reopen":
        return "Reopened.";
    }
  }
  switch (action.kind) {
    case "resolve":
      return `Resolved ${count(n)}.`;
    case "mute":
      return action.minutes === null
        ? `Muted ${count(n)} until you unmute.`
        : `Muted ${count(n)} for ${action.label}.`;
    case "ignore":
      return `Ignored ${plural(n, "pattern")}.`;
    case "pin":
      return `Set ${count(n)} to ${action.label}.`;
    case "unmute":
      return `Unmuted ${count(n)}.`;
    case "reopen":
      return `Reopened ${count(n)}.`;
  }
}

// The model's suggestion in the page's own words: what it runs, or the
// ignore that asks first, or the details to copy.
export type Suggested = {
  label: string;
  run: ListAction | "ignore" | "copy";
};

const SUGGESTED: Record<string, Suggested> = {
  fix: { label: "Copy details for your agent", run: "copy" },
  ignore_pattern: { label: "Ignore this pattern…", run: "ignore" },
  mute_hour: {
    label: "Mute for an hour",
    run: { kind: "mute", minutes: 60, label: "an hour" },
  },
  mute_day: {
    label: "Mute for a day",
    run: { kind: "mute", minutes: 1440, label: "a day" },
  },
  mute_week: {
    label: "Mute for a week",
    run: { kind: "mute", minutes: 10080, label: "a week" },
  },
  pin_ignore: {
    label: "Set to Noise",
    run: { kind: "pin", pin: "ignore", label: "Noise" },
  },
  pin_digest: {
    label: "Set to Digest only",
    run: { kind: "pin", pin: "digest", label: "Digest only" },
  },
  pin_alert: {
    label: "Set to Always alert",
    run: { kind: "pin", pin: "alert", label: "Always alert" },
  },
  resolve: { label: "Resolve", run: { kind: "resolve" } },
};

// What a suggestion is called, whether or not the issue can still take it.
export function suggestionOf(action: string | null): Suggested | null {
  return action !== null && Object.hasOwn(SUGGESTED, action)
    ? (SUGGESTED[action] as Suggested)
    : null;
}

export function rowSuggestion(issue: IssueRow): Suggested | null {
  if (issue.status === "resolved") return null;
  return suggestionOf(issue.action ?? null);
}

const CANNOT_COPY_DETAILS =
  "The details could not be copied here. Open the issue to copy them.";

export const COPIED_DETAILS = "Copied the details for your agent.";

function detailsOf(issue: IssueRow): Promise<string> {
  return api<{ agent_details?: string | null }>(
    "GET",
    `/api/issues/${String(issue.id)}`,
  ).then((detail) => {
    const text = detail.agent_details ?? null;
    if (text === null) throw new Error("No details to copy.");
    return text;
  });
}

// Safari lets a page write to the clipboard only within the click itself, so
// the write is asked for at once with the text still on its way; a browser
// without ClipboardItem writes it once it has come.
function writeLater(text: Promise<string>): Promise<void> {
  try {
    return typeof ClipboardItem === "undefined"
      ? text.then((t) => navigator.clipboard.writeText(t))
      : navigator.clipboard.write([
          new ClipboardItem({
            "text/plain": text.then(
              (t) => new Blob([t], { type: "text/plain" }),
            ),
          }),
        ]);
  } catch {
    return Promise.reject(new Error("No clipboard."));
  }
}

export function copyDetails(issue: IssueRow): Promise<string> {
  // No clipboard on a page served over plain HTTP from another machine.
  return writeLater(detailsOf(issue)).then(
    () => COPIED_DETAILS,
    () => CANNOT_COPY_DETAILS,
  );
}

// The hub's report on a group of related issues, with how many it holds of
// those asked for and how many it could not read.
export type GroupDetails = {
  text: string | null;
  members: number;
  included: number;
  unread: number;
};

export const COPY_GROUP = "Copy for your agent";

// What became of a group's copy, counted against the issues the row says it
// holds, which may be more than the ids it carries.
export function groupCopiedText(found: GroupDetails, members: number): string {
  const total = Math.max(members, found.members);
  if (found.included === total) {
    return `Copied the details of all ${count(total)} issues for your agent.`;
  }
  const parts = [
    `Copied the details of ${count(found.included)} of ${count(total)} issues for your agent.`,
  ];
  if (found.unread > 0) {
    parts.push(
      found.unread === 1
        ? "1 could not be read."
        : `${count(found.unread)} could not be read.`,
    );
  }
  const left = total - found.included - found.unread;
  if (left > 0) parts.push(`${count(left)} left out to keep it short.`);
  return parts.join(" ");
}

const NOTHING_READ =
  "None of these issues could be read, so nothing was copied.";
const CANNOT_COPY_GROUP =
  "The details could not be copied: this browser gave the page no clipboard.";

// Every issue of a problem in one report, asked of the hub by the ids its row
// carries, in the row's own order.
export function copyGroupDetails(problem: Problem): Promise<string> {
  const asked = api<GroupDetails>("POST", "/api/issues/agent-details", {
    ids: problem.ids,
  });
  const text = asked.then((found) => {
    if (found.text === null) throw new Error(NOTHING_READ);
    return found.text;
  });
  return writeLater(text).then(
    () => asked.then((found) => groupCopiedText(found, problem.members)),
    // A failure to read the report is told as the hub or the page said it;
    // otherwise the clipboard refused.
    () =>
      text.then(
        () => CANNOT_COPY_GROUP,
        (caught: unknown) =>
          caught instanceof Error && caught.message === NOTHING_READ
            ? NOTHING_READ
            : messageOf(caught),
      ),
  );
}

// A failure leads, since it is what the owner has still to deal with.
export function outcomeText(action: ListAction, outcome: Outcome): string {
  const parts: string[] = [];
  const [first] = outcome.failed;
  if (first !== undefined) {
    parts.push(
      outcome.failed.length === 1
        ? `1 failed: ${first.message}`
        : `${count(outcome.failed.length)} failed, the first: ${first.message}`,
    );
  }
  if (outcome.done.length > 0 || first === undefined) {
    const alone =
      outcome.done.length === 1 &&
      outcome.failed.length === 0 &&
      outcome.skipped === 0;
    parts.push(doneText(action, outcome.done.length, alone));
  }
  if (outcome.skipped > 0) parts.push(`${count(outcome.skipped)} skipped.`);
  return parts.join(" ");
}
