import { ago, count } from "../format";
import { Pattern } from "../pattern";
import { statusWord } from "../states";
import type { Mark } from "../ui";
import type { IssueRow } from "./issue";
import { Strip, sumHours } from "./strip";

// Seen within the last hour, or dated ahead of the hub's clock.
export const LIVE_MS = 3_600_000;

const QUIET_DAY = Array<number>(24).fill(0);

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

// The topic names the problem in a few words; the pattern it came from stays
// under it, small, for a log issue. Both are model or log text: text only.
export function Headline(props: { issue: IssueRow; id?: string }) {
  const { issue } = props;
  const topic = issue.topic !== null && issue.topic !== "" ? issue.topic : null;
  return (
    <>
      <span class="title headline" id={props.id}>
        {topic ?? <Pattern text={issue.title} />}
      </span>
      {topic !== null && issue.kind === "log" && (
        <span class="tmpl">
          <Pattern text={issue.title} />
        </span>
      )}
    </>
  );
}

export function When(props: { rows: IssueRow[]; now: number; seen?: number }) {
  const last = Math.max(...props.rows.map((r) => r.last_seen_ms));
  const live = isLive(last, props.now);
  const activity = sumHours(
    props.rows.map((r) => ({
      hours: r.last_day ?? QUIET_DAY,
      present: r.present ?? null,
    })),
  );
  return (
    <>
      <Strip hours={activity.hours} present={activity.present} live={live} />
      <span class="when">
        <span class={live ? "now" : undefined}>
          {live ? "Still happening" : `Last ${ago(last, props.now)}`}
        </span>
        {props.seen !== undefined && (
          <span class="seen">{`${count(props.seen)} seen`}</span>
        )}
      </span>
    </>
  );
}
