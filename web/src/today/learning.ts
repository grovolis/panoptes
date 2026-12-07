import { clock } from "../format";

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
