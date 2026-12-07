import { api } from "../api";
import type { IssueRow } from "./issue";
import type { ListAction } from "./list-actions";

// What a row's own action did, and how to take it back when it can be.
export type Done = { words: string; undo: (() => Promise<void>) | null };

const MUTED: Record<number, string> = {
  60: "Muted for an hour",
  1440: "Muted for a day",
  10080: "Muted for a week",
};

const PINNED: Record<string, string> = {
  ignore: "Set to Noise",
  digest: "Set to Digest only",
  alert: "Set to Always alert",
};

// What a row says it had done to it, where its suggestion was.
export function doneWords(action: ListAction | "copy" | "ignore"): string {
  if (action === "copy") return "Details copied";
  if (action === "ignore") return "Ignore rule added";
  switch (action.kind) {
    case "resolve":
      return "Resolved";
    case "reopen":
      return "Reopened";
    case "unmute":
      return "Unmuted";
    case "ignore":
      return "Ignore rule added";
    case "mute":
      return action.minutes === null
        ? "Muted until you unmute"
        : (MUTED[action.minutes] ?? "Muted");
    case "pin":
      return PINNED[action.pin] ?? `Set to ${action.label}`;
  }
}

function post(issue: IssueRow, what: string, body?: unknown): Promise<void> {
  return api<unknown>(
    "POST",
    `/api/issues/${String(issue.id)}/${what}`,
    body,
  ).then(() => undefined);
}

// A mute is taken back to the mute the row had: until unmuted, or for the
// minutes it had left, rounded up; none, or one run out since, is an unmute.
function remute(before: IssueRow, now: () => number): Promise<void> {
  if (!before.muted) return post(before, "unmute");
  const until = before.muted_until_ms;
  if (until === null) return post(before, "mute", { for_minutes: null });
  const left = Math.ceil((until - now()) / 60_000);
  return left > 0
    ? post(before, "mute", { for_minutes: left })
    : post(before, "unmute");
}

// The requests that take back what one action did to one row, as it was
// before; null when there is nothing to take back. `now` is the hub's clock.
export function undoOf(
  action: ListAction | "copy",
  before: IssueRow,
  answer: { rule_id?: number | null },
  now: () => number = Date.now,
): (() => Promise<void>) | null {
  if (action === "copy") return null;
  switch (action.kind) {
    case "resolve":
      return () => post(before, "reopen");
    case "reopen":
      return () => post(before, "resolve");
    case "mute":
    case "unmute":
      return () => remute(before, now);
    case "pin":
      return () => post(before, "pin", { pin: before.pin });
    case "ignore": {
      // A rule that was there before this press is not this press's to
      // remove. Once removed it is forgotten, so that an undo whose reopen
      // failed can be tried again.
      let rule = answer.rule_id;
      return async () => {
        if (typeof rule === "number") {
          await api<unknown>("DELETE", `/api/ignore-rules/${String(rule)}`);
          rule = null;
        }
        await post(before, "reopen");
      };
    }
  }
}
