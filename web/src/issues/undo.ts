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
    case "ignore":
      return "Ignore rule added";
    case "mute":
      return action.minutes === null
        ? "Muted"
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

// The requests that take back what one action did to one row, as it was
// before; null when there is nothing to take back.
export function undoOf(
  action: ListAction | "copy",
  before: IssueRow,
  answer: { rule_id?: number | null },
): (() => Promise<void>) | null {
  if (action === "copy") return null;
  switch (action.kind) {
    case "resolve":
      return () => post(before, "reopen");
    case "reopen":
      return () => post(before, "resolve");
    case "mute":
      return () => post(before, "unmute");
    case "pin":
      return () => post(before, "pin", { pin: before.pin });
    case "ignore": {
      // A rule that was there before this press is not this press's to
      // remove.
      const rule = answer.rule_id;
      return async () => {
        if (typeof rule === "number") {
          await api<unknown>("DELETE", `/api/ignore-rules/${String(rule)}`);
        }
        await post(before, "reopen");
      };
    }
  }
}
