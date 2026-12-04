import { type IssueRow, LEVELS } from "./issue";

// The most the hub lists at once.
export const MAX_LIST = 200;
// The hub refuses a longer search.
export const MAX_SEARCH = 100;

// Each type's glyph: a ring, a diamond, a triangle, or a small dot for the
// rest.
const TYPE_PATHS: Record<string, string> = {
  observation:
    "M5 1a4 4 0 1 1 0 8a4 4 0 1 1 0-8ZM5 2.7a2.3 2.3 0 1 0 0 4.6a2.3 2.3 0 1 0 0-4.6Z",
  critical: "M5 0.6 9.4 5 5 9.4 0.6 5Z",
  error: "M5 0.6 9.4 5 5 9.4 0.6 5Z",
  warning: "M5 1.2 9.4 8.8 0.6 8.8Z",
};

const DOT = "M5 2a3 3 0 1 1 0 6a3 3 0 1 1 0-6Z";

// The type a row is tinted by, as the hub names types.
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

export function kindText(issue: IssueRow): string {
  if (issue.kind === "observation") return "Observation";
  return (issue.level === null ? undefined : LEVELS[issue.level]) ?? "Log";
}

// A type's glyph in its colour, as the review draws it.
export function TypeGlyph(props: { type: string }) {
  return (
    <svg
      class={`type-glyph type-${props.type}`}
      width="10"
      height="10"
      viewBox="0 0 10 10"
      aria-hidden="true"
    >
      <path d={TYPE_PATHS[props.type] ?? DOT} />
    </svg>
  );
}
