import { type IssueRow, LEVELS } from "./issue";

// The most the hub lists at once.
export const MAX_LIST = 200;
// The hub refuses a longer search.
export const MAX_SEARCH = 100;

// The type a filter asks for, as the hub names types.
const LEVEL_TYPES: Record<number, string> = {
  50: "critical",
  40: "error",
  30: "warning",
  20: "info",
  10: "debug",
};

export function typeOf(issue: IssueRow): string {
  if (issue.kind === "observation") return "observation";
  return (
    (issue.level === null ? undefined : LEVEL_TYPES[issue.level]) ?? "other"
  );
}

export function kindText(issue: {
  kind: string;
  level: number | null;
}): string {
  if (issue.kind === "observation") return "Observation";
  return (issue.level === null ? undefined : LEVELS[issue.level]) ?? "Log";
}
