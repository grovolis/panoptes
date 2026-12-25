import type { IssueRow } from "./issue";

// What the rule found, as the hub returns it: how many began together and
// within how long, from when, on which hosts, the host they all name, and
// each that joined later while they went on.
export type Rule = {
  together: number;
  together_ids?: number[];
  within_ms: number;
  began_ms: number;
  hosts: string[];
  named: string | null;
  late: { issue_id: number; title: string; after_ms: number }[];
};

export type StoryMember = {
  issue_id: number;
  // The model's name for the problem where it gave one, shown only as text.
  title: string;
  joined_by: "together" | "names" | "depends" | "late" | "drop";
  onset_ms: number;
  bucket: string | null;
  // Open and not set aside, so drawn in the story.
  shown: boolean;
  issue: IssueRow | null;
};

export type Story = {
  id: number;
  // The model's when it wrote one, shown only as text; else the hub's.
  title: string;
  hub_title: string;
  // The model's sentence of likely cause, shown only as text.
  cause: string | null;
  began_ms: number;
  group: string | null;
  hosts: string[];
  rule: Rule | Record<string, never>;
  resolved_ms: number | null;
  members: StoryMember[];
  // The member it most likely began with by the hub's own rule, and why.
  cause_issue_id?: number | null;
  cause_by?: CauseBy | null;
  // "caused" where the hub found evidence tying that member to another, else
  // "related": the issues began together, and nothing more is known.
  link?: "caused" | "related";
  evidence?: Evidence | null;
  // For several hosts lost at once, what was seen and where to look, in the
  // hub's own sentences; null for any other story.
  drop?: string[] | null;
};

export type Evidence = "restart" | "depends" | "names" | "chain" | "entity";

// Said of a story whose issues only began together, so that the owner never
// reads coincidence as cause.
export const TOGETHER_ONLY = "Nothing shows that one caused another.";

export type CauseBy =
  "unreachable" | "depended_on" | "named" | "changed" | "first";

// Why the hub points at a member first, in the page's words.
export const CAUSE_WORDS: Record<CauseBy, string> = {
  unreachable:
    "Look here first: its host went out of reach or its container stopped.",
  depended_on: "Look here first: the other hosts depend on this one.",
  named: "Look here first: the others name its host.",
  changed: "Look here first: something changed on it just before.",
  first: "Look here first: it began first.",
};

const MIN = 60_000;
const H = 60 * MIN;
const DAY = 24 * H;
const NUMBERS = [
  "",
  "one",
  "two",
  "three",
  "four",
  "five",
  "six",
  "seven",
  "eight",
  "nine",
];
const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];

function number(n: number): string {
  return NUMBERS[n] ?? String(n);
}

function listed(names: string[]): string {
  if (names.length <= 1) return names[0] ?? "";
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1] ?? ""}`;
}

function startOfDay(ms: number): number {
  const at = new Date(ms);
  return new Date(at.getFullYear(), at.getMonth(), at.getDate()).getTime();
}

function hhmm(ms: number): string {
  const at = new Date(ms);
  return `${String(at.getHours()).padStart(2, "0")}:${String(at.getMinutes()).padStart(2, "0")}`;
}

function onDay(ms: number, now: number): string {
  const today = startOfDay(now);
  if (ms >= today) return `today at ${hhmm(ms)}`;
  if (ms >= today - DAY) return `yesterday at ${hhmm(ms)}`;
  const at = new Date(ms);
  if (ms >= today - 6 * DAY)
    return `on ${WEEKDAYS[at.getDay()] ?? ""} at ${hhmm(ms)}`;
  return `on ${String(at.getDate())} ${at.toLocaleString("en-GB", { month: "long" })} at ${hhmm(ms)}`;
}

function minutes(ms: number): string {
  const n = Math.max(1, Math.ceil(ms / MIN));
  if (n % 60 === 0) return n === 60 ? "1 hour" : `${String(n / 60)} hours`;
  return n === 1 ? "1 minute" : `${String(n)} minutes`;
}

// The rule's own sentence, which every story has whether or not a model
// worded it. `names` gives the page's name for a late member by its id.
export function ruleWords(
  rule: Rule,
  names: Record<number, string>,
  now: number,
): string {
  const sameMinute =
    Math.floor(rule.began_ms / MIN) ===
    Math.floor((rule.began_ms + rule.within_ms) / MIN);
  const close = sameMinute
    ? "in the same minute"
    : `within ${minutes(rule.within_ms)} of each other`;
  const lateName = (late: Rule["late"][number]) =>
    names[late.issue_id] ?? late.title;
  // The facts are of the members shown, so the sentence says no more than
  // they bear out once those that began the story are resolved or set aside.
  if (rule.together === 0) {
    const first = `The issues that began this story ${onDay(rule.began_ms, now)} are no longer shown.`;
    const later = rule.late.map(
      (late) =>
        ` ${lateName(late)} began ${minutes(late.after_ms)} after them.`,
    );
    return first + later.join("");
  }
  const named = rule.named !== null && !rule.hosts.includes(rule.named);
  if (rule.together === 1) {
    const id = rule.together_ids?.[0];
    const who = (id === undefined ? undefined : names[id]) ?? "One";
    const name = named ? `, and names ${rule.named ?? ""}` : "";
    const first = `${who} began ${onDay(rule.began_ms, now)}, on ${listed(rule.hosts)}${name}.`;
    const later = rule.late.map(
      (late) => ` ${lateName(late)} began ${minutes(late.after_ms)} later.`,
    );
    return first + later.join("");
  }
  const name = named
    ? `, and ${rule.together === 2 ? "both name" : "each names"} ${rule.named ?? ""}`
    : "";
  const first = `These ${number(rule.together)} began ${close} ${onDay(rule.began_ms, now)}, on ${listed(rule.hosts)}${name}.`;
  const later = rule.late.map(
    (late) =>
      ` ${lateName(late)} began ${minutes(late.after_ms)} later, while ${rule.together === 2 ? "both were" : "they were"} still going.`,
  );
  return first + later.join("");
}

// Why a story's issues belong together: the rule's own sentence, then the
// model's sentence of likely cause where the hub found evidence for one, or
// else that nothing shows one. Hosts lost together say so in the hub's words.
export function storyWhy(
  story: Pick<Story, "rule" | "cause" | "link" | "drop">,
  names: Record<number, string>,
  now: number,
): string {
  if (story.drop) return story.drop.join(" ");
  const rule =
    "together" in story.rule ? ruleWords(story.rule as Rule, names, now) : "";
  const after = story.link === "related" ? TOGETHER_ONLY : (story.cause ?? "");
  return [rule, after].filter((part) => part !== "").join(" ");
}

// The members the story draws: those open and not set aside, by onset.
export function shownMembers(story: Story): StoryMember[] {
  return story.members.filter((m) => m.shown && m.issue !== null);
}
