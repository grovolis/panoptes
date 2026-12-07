import { LEVELS } from "./issue";

// The most the hub lists at once.
export const MAX_LIST = 200;
// The hub refuses a longer search.
export const MAX_SEARCH = 100;

export function kindText(issue: {
  kind: string;
  level: number | null;
}): string {
  if (issue.kind === "observation") return "Observation";
  return (issue.level === null ? undefined : LEVELS[issue.level]) ?? "Log";
}
