import { midnight } from "../format";

// The page's tabs and first reads, apart from the page so that the frame can
// tell a tab's address and read the page ahead without loading its code.

export type TabName =
  | "suggestions"
  | "facts"
  | "watches"
  | "rules"
  | "severity"
  | "quiet-hours"
  | "routines"
  | "dependencies"
  | "learning";

export type Counts = {
  suggestions: number;
  facts: number;
  rules: number;
  severity: number;
  quiet_hours: number;
  routines: number;
  watches: number;
};

// The tabs in their order, each with its address and the count it carries,
// if it carries one.
export const TABS: Record<
  TabName,
  { label: string; href: string; of?: keyof Counts }
> = {
  suggestions: { label: "Suggestions", href: "/tuning", of: "suggestions" },
  facts: { label: "Facts", href: "/tuning/facts", of: "facts" },
  watches: { label: "Watches", href: "/tuning/watches", of: "watches" },
  rules: { label: "Ignore rules", href: "/tuning/rules", of: "rules" },
  severity: { label: "Severity", href: "/tuning/severity", of: "severity" },
  "quiet-hours": {
    label: "Quiet hours",
    href: "/tuning/quiet-hours",
    of: "quiet_hours",
  },
  routines: { label: "Routines", href: "/tuning/routines", of: "routines" },
  dependencies: { label: "Dependencies", href: "/tuning/dependencies" },
  learning: { label: "Learning", href: "/tuning/learning" },
};

export function isTab(name: string): name is TabName {
  return Object.hasOwn(TABS, name);
}

// The days the heading's sentence looks back over.
export const DAYS = 30;
export const NOISE = `/api/diagnostics/noise?days=${String(DAYS)}`;

export function summaryPath(): string {
  return `/api/tuning?day_start_ms=${String(midnight(Date.now()))}`;
}

// What the page reads first on its default tab, the suggestions.
export function tuningFirstReads(): string[] {
  return [summaryPath(), NOISE, "/api/suggestions"];
}
