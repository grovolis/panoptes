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

// What the owner is there to do, in the order the page lists it.
export const GROUPS = ["Review", "How loud", "What it knows"] as const;

// The page's parts in their order, each under its group, with its address and
// the count it carries, if it carries one.
export const TABS: Record<
  TabName,
  {
    label: string;
    href: string;
    group: (typeof GROUPS)[number];
    of?: keyof Counts;
  }
> = {
  suggestions: {
    label: "Suggestions",
    href: "/tuning",
    group: "Review",
    of: "suggestions",
  },
  learning: { label: "Learning", href: "/tuning/learning", group: "Review" },
  watches: {
    label: "Watches",
    href: "/tuning/watches",
    group: "How loud",
    of: "watches",
  },
  severity: {
    label: "Severity",
    href: "/tuning/severity",
    group: "How loud",
    of: "severity",
  },
  rules: {
    label: "Ignore rules",
    href: "/tuning/rules",
    group: "How loud",
    of: "rules",
  },
  "quiet-hours": {
    label: "Quiet hours",
    href: "/tuning/quiet-hours",
    group: "How loud",
    of: "quiet_hours",
  },
  facts: {
    label: "Facts",
    href: "/tuning/facts",
    group: "What it knows",
    of: "facts",
  },
  routines: {
    label: "Routines",
    href: "/tuning/routines",
    group: "What it knows",
    of: "routines",
  },
  dependencies: {
    label: "Dependencies",
    href: "/tuning/dependencies",
    group: "What it knows",
  },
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
