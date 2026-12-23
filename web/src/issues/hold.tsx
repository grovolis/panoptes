// Whether an issue the owner resolved has stayed away since, and what says
// so. The hub decides which it is; this only writes the sentence.

import { clock, plural } from "../format";
import { awayFor } from "./fix";
import type { Hold, IssueRow } from "./issue";

const HEADS = {
  holding: "Holding.",
  waiting: "Can’t tell yet.",
  unknown: "Can’t tell.",
};

const timesOf = (n: number) =>
  n === 1 ? "once" : n === 2 ? "twice" : plural(n, "time");

export function holdWords(
  hold: Hold,
  issue: Pick<IssueRow, "stream" | "source">,
  now: number,
): string {
  const host = issue.source.name;
  const service = issue.stream?.name ?? host;
  const away = awayFor(now - hold.since_ms);
  const read =
    hold.read_ms === null ? "yet" : `since ${clock(hold.read_ms, now)}`;
  switch (hold.on) {
    case "logged":
      return `Not seen for ${away}, and ${service} has logged since.`;
    case "ran":
      return `Not seen for ${away}, and ${hold.routine ?? service} has run ${timesOf(hold.runs)} since.`;
    case "checked":
      return `Clear at every check for ${away}.`;
    case "silent":
      return `${service} has logged nothing since you resolved it.`;
    case "not_run":
      return `${hold.routine ?? service} has not run since you resolved it.`;
    case "not_checked":
      return `${service} has not been checked since you resolved it.`;
    case "off":
      return `Panoptes is set not to read ${host}.`;
    case "host":
      return `${host} has not been read ${read}.`;
    case "checks":
      return `${host}’s health checks have not been read ${read}.`;
    case "gone":
      return `${service} is no longer on ${host}.`;
    case "skipped":
      return `Panoptes does not read ${service}.`;
    case "service":
      return `${service} could not be read the last time.`;
    case "ignored":
      return "A rule of yours ignores this pattern.";
  }
}

export function HoldLine(props: {
  hold: Hold;
  issue: Pick<IssueRow, "stream" | "source">;
  now: number;
}) {
  return (
    <p>
      <b>{HEADS[props.hold.state]}</b>{" "}
      {holdWords(props.hold, props.issue, props.now)}
    </p>
  );
}
