import { patternParts } from "../pattern";
import { statusWord } from "../states";
import type { Mark } from "../ui";
import type { IssueRow } from "./issue";

// Seen within the last hour, or dated ahead of the hub's clock.
export const LIVE_MS = 3_600_000;

export function isLive(lastSeenMs: number, now: number): boolean {
  return lastSeenMs >= now - LIVE_MS;
}

// How the row stands, led by its severity: what is serious or changed first,
// then the severity the assessment gave, then the status for one without.
export function rowState(issue: {
  status: string;
  hard_rule: boolean;
  severity: string | null;
}): [Mark, string] {
  if (issue.status === "resolved") return ["done", "Resolved"];
  if (issue.hard_rule) return ["down", "Serious"];
  if (issue.status === "worse") return ["worse", "Worse"];
  if (issue.status === "returned") return ["new", "Returned"];
  if (issue.status === "new" || issue.status === "untriaged") {
    return ["new", statusWord(issue.status)];
  }
  if (issue.severity === "alert") return ["new", "Alert"];
  if (issue.severity === "digest") return ["quiet", "Digest"];
  if (issue.severity === "ignore") return ["quiet", "Noise"];
  return ["quiet", statusWord(issue.status)];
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

// The topic names the problem in a few words; without one, the pattern with
// its placeholders as chips. Both are model or log text: text only.
export function Headline(props: {
  issue: IssueRow;
  id?: string;
  // A topic as the headline's own text, as a phone's row sets it, where
  // the desktop's wraps it as one of its parts.
  bare?: boolean;
}) {
  const topic = topicOf(props.issue);
  return (
    <span class="lrow-headline" id={props.id}>
      {topic !== null ? (
        props.bare === true ? (
          topic
        ) : (
          <span>{topic}</span>
        )
      ) : (
        patternParts(props.issue.title).map((part, i) =>
          typeof part === "string" ? (
            // The parts of one title never move, so the index is their key.
            <span key={i}>{part}</span>
          ) : (
            <span key={i} class="tok">
              {part.slot}
            </span>
          ),
        )
      )}
    </span>
  );
}
