import { patternParts } from "../pattern";
import type { IssueRow } from "./issue";

// Seen within the last hour, or dated ahead of the hub's clock.
export const LIVE_MS = 3_600_000;

export function isLive(lastSeenMs: number, now: number): boolean {
  return lastSeenMs >= now - LIVE_MS;
}

function topicOf(issue: IssueRow): string | null {
  return issue.topic !== null && issue.topic !== "" ? issue.topic : null;
}

// What a row is called in its controls' names: the topic, or the pattern
// with each placeholder by its name.
export function headlineText(issue: IssueRow): string {
  return (
    topicOf(issue) ??
    patternParts(issue.title)
      .map((p) => (typeof p === "string" ? p : p.slot))
      .join("")
  );
}
