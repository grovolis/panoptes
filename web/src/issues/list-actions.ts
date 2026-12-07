import { api } from "../api";
import { count, plural } from "../format";
import { messageOf } from "../ui";
import type { IssueRow, Pin } from "./issue";

export type ListAction =
  | { kind: "resolve" }
  | { kind: "mute"; minutes: number | null; label: string; reason?: string }
  | { kind: "ignore"; reason?: string }
  | { kind: "pin"; pin: Pin; label: string }
  | { kind: "unmute" }
  | { kind: "reopen" };

// The hub's answer to one action on one issue: the row as it is now, with
// the rule an ignore added, null when the rule was already there.
export type Answer = IssueRow & { changed?: boolean; rule_id?: number | null };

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

function path(issue: IssueRow, action: ListAction): string {
  return `/api/issues/${String(issue.id)}/${action.kind}`;
}

// One request at a time, in the order shown, so that a failure stops nothing
// after it and each answer is the hub's own.
export async function runAction(
  issues: IssueRow[],
  action: ListAction,
): Promise<Outcome> {
  const outcome: Outcome = { done: [], skipped: 0, failed: [] };
  for (const issue of issues) {
    if (!fits(issue, action)) {
      outcome.skipped += 1;
      continue;
    }
    const why =
      (action.kind === "mute" || action.kind === "ignore") &&
      action.reason !== undefined
        ? { reason: action.reason }
        : {};
    const body =
      action.kind === "mute"
        ? { for_minutes: action.minutes, ...why }
        : action.kind === "pin"
          ? { pin: action.pin }
          : action.kind === "ignore" && action.reason !== undefined
            ? why
            : undefined;
    try {
      const after = await api<Answer>("POST", path(issue, action), body);
      // Resolved by a pass or another tab before this request came.
      if (after.changed === false) outcome.skipped += 1;
      else outcome.done.push(after);
    } catch (caught) {
      outcome.failed.push({ issue, message: messageOf(caught) });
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
export function copyDetails(issue: IssueRow): Promise<string> {
  const text = detailsOf(issue);
  let done: Promise<void>;
  try {
    done =
      typeof ClipboardItem === "undefined"
        ? text.then((t) => navigator.clipboard.writeText(t))
        : navigator.clipboard.write([
            new ClipboardItem({
              "text/plain": text.then(
                (t) => new Blob([t], { type: "text/plain" }),
              ),
            }),
          ]);
  } catch {
    done = Promise.reject(new Error("No clipboard."));
  }
  // No clipboard on a page served over plain HTTP from another machine.
  return done.then(
    () => COPIED_DETAILS,
    () => CANNOT_COPY_DETAILS,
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
