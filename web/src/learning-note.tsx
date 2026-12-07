import type { JSX } from "preact";

import { clock } from "./format";
import { GoLink } from "./ui";

export type LearningSource = {
  source_id: number;
  name: string;
  until_ms: number;
};

// Grouped by the time as shown, so that sources ending in the same minute
// read as one, in the order their learning ends.
export function learningGroups(
  learning: LearningSource[],
  now: number,
): { until: string; names: string[] }[] {
  const groups: { until: string; at: number; names: string[] }[] = [];
  for (const source of [...learning].sort((a, b) => a.until_ms - b.until_ms)) {
    const until = clock(source.until_ms, now);
    const found = groups.find((group) => group.until === until);
    if (found === undefined) {
      groups.push({ until, at: source.until_ms, names: [source.name] });
    } else {
      found.names.push(source.name);
    }
  }
  return groups.map(({ until, names }) => ({ until, names }));
}

export function LearnMore(): JSX.Element {
  return <GoLink href="/tuning/learning">What learning does</GoLink>;
}

export function LearningNote(props: {
  learning: LearningSource[];
  now: number;
}): JSX.Element | null {
  const groups = learningGroups(props.learning, props.now);
  if (groups.length === 0) return null;
  const until = groups
    .map((group) => `${group.until} (${group.names.join(", ")})`)
    .join(" and ");
  return (
    <p class="muted learning-note">
      {`Learning until ${until}. Problems their logs show are recorded on the Issues page, but kept off this page and not sent to the model or alerted on until then. Health checks and crashes still show here. `}
      <LearnMore />
    </p>
  );
}
