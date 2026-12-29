import type { JSX } from "preact";

import { count } from "../format";
import { Link } from "../router";
import { Chip, CopyButton } from "../ui";

export type MadeKind = "ignored" | "issue" | "harmless" | "new" | "known";
export type Made = { kind: MadeKind; rule?: number; issue?: number };

export type Pattern = {
  fingerprint: string;
  text: string;
  level: number | null;
  lines: number;
  first_seen_ms: number | null;
  last_ms: number;
  made: Made;
};

export type Fold = {
  lines: number;
  patterns: number;
  in_issue: number;
  ignored: number;
};

// The patterns and their sum once a live read's are added: a tail's answer
// counts only the lines it read, so a pattern seen before keeps when it was
// first seen and adds its lines, and one not seen before joins the list.
export function followed(
  was: { patterns: Pattern[]; fold: Fold | null },
  added: { patterns?: Pattern[]; fold?: Fold },
): { patterns: Pattern[]; fold: Fold | null } {
  const found = added.patterns ?? [];
  if (found.length === 0 && added.fold === undefined) return was;
  const known = new Map(was.patterns.map((p) => [p.fingerprint, p]));
  const isIssue = (p: Pattern) => p.made.kind === "issue";
  let fresh = 0;
  let inIssue = 0;
  for (const p of found) {
    const old = known.get(p.fingerprint);
    if (old === undefined) {
      fresh += 1;
      inIssue += isIssue(p) ? 1 : 0;
      known.set(p.fingerprint, p);
      continue;
    }
    inIssue += (isIssue(p) ? 1 : 0) - (isIssue(old) ? 1 : 0);
    known.set(p.fingerprint, {
      ...p,
      lines: old.lines + p.lines,
      level:
        old.level === null || (p.level !== null && p.level > old.level)
          ? p.level
          : old.level,
      first_seen_ms: old.first_seen_ms ?? p.first_seen_ms,
    });
  }
  const fold =
    was.fold === null || added.fold === undefined
      ? (was.fold ?? added.fold ?? null)
      : {
          lines: was.fold.lines + added.fold.lines,
          patterns: was.fold.patterns + fresh,
          in_issue: Math.max(0, was.fold.in_issue + inIssue),
          ignored: was.fold.ignored + added.fold.ignored,
        };
  return { patterns: [...known.values()], fold };
}

export type LineIssue = { name: string; level: number | null; needs: boolean };
export type Named = {
  rules: Record<string, { note: string | null }>;
  issues: Record<string, LineIssue>;
};

// What the "only what is new or part of an issue" control keeps, as the hub
// does.
export const WORTH = new Set<MadeKind>(["issue", "harmless", "new"]);

export function worth(made: Made | undefined): boolean {
  return made !== undefined && WORTH.has(made.kind);
}

// The level as a line's own word.
const LEVEL_WORDS: Record<number, string> = {
  10: "debug",
  20: "info",
  30: "warning",
  40: "error",
  50: "critical",
};

export function levelWord(level: number | null): string {
  return level === null ? "" : (LEVEL_WORDS[level] ?? "");
}

function issueOf(made: Made | undefined, named: Named): LineIssue | null {
  if (made?.issue === undefined) return null;
  return named.issues[String(made.issue)] ?? null;
}

// The class of a line or a pattern's row, which colours its edge and its
// ground by what became of it: amber only where its issue needs the owner.
export function madeClass(made: Made | undefined, named: Named): string {
  if (made === undefined) return "";
  switch (made.kind) {
    case "issue":
      return issueOf(made, named)?.needs === true ? " m-needs" : " m-issue";
    case "harmless":
    case "new":
      return " m-new";
    case "ignored":
      return " m-ignored";
    default:
      return " m-known";
  }
}

// What Panoptes made of a line, in words; an issue's are the way to it.
export function MadeWords(props: {
  made: Made | undefined;
  named: Named;
}): JSX.Element | null {
  const { made, named } = props;
  if (made === undefined) return null;
  switch (made.kind) {
    case "issue": {
      const issue = issueOf(made, named);
      const words = `Part of: ${issue?.name ?? "an open issue"}`;
      return made.issue === undefined ? (
        <>{words}</>
      ) : (
        <Chip
          href={`/issues/${String(made.issue)}`}
          {...(issue?.needs === true ? { tone: "amber" as const } : {})}
        >
          {words}
        </Chip>
      );
    }
    case "harmless":
      return <>New, sent to the model, judged harmless</>;
    case "new":
      return <>New, not yet judged</>;
    case "ignored": {
      const note = named.rules[String(made.rule)]?.note ?? null;
      return (
        <>
          {note === null
            ? "Ignored by one of your rules"
            : `Ignored by your rule: ${note}`}
        </>
      );
    }
    default:
      return <>Seen before, nothing new</>;
  }
}

// A pattern as the hub masks it: what varies, and what it redacted, as
// tokens, the rest as text.
export function PatternText(props: { text: string }) {
  const parts = props.text.split(/(<[a-z]+>|\[redacted\])/);
  return (
    <>
      {parts.map((part, index) => {
        const token = /^<([a-z]+)>$/.exec(part)?.[1];
        if (part === "[redacted]")
          return (
            <span key={index} class="logs-tok">
              redacted
            </span>
          );
        if (token !== undefined)
          return (
            <span key={index} class="logs-tok">
              {token}
            </span>
          );
        return <span key={index}>{part}</span>;
      })}
    </>
  );
}

const WEEKDAYS = [
  "Sunday",
  "Monday",
  "Tuesday",
  "Wednesday",
  "Thursday",
  "Friday",
  "Saturday",
];
const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];
const DAY = 86_400_000;

function two(n: number): string {
  return String(n).padStart(2, "0");
}

// When a pattern was first seen, as the owner would say it: today at a time,
// a day this week by its name, and before that its date.
export function seenWords(ms: number | null, now: number): string {
  // Not stored yet: no pass has read it.
  if (ms === null) return "just now";
  const at = new Date(ms);
  const today = new Date(now);
  today.setHours(0, 0, 0, 0);
  if (ms >= today.getTime())
    return `today at ${two(at.getHours())}:${two(at.getMinutes())}`;
  if (ms >= today.getTime() - 6 * DAY) return WEEKDAYS[at.getDay()] ?? "";
  const date = `${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
  return at.getFullYear() === today.getFullYear()
    ? date
    : `${date} ${String(at.getFullYear())}`;
}

// A chosen line, opened in place: its pattern, how many share it and since
// when, and what to do. `what` is its level and what became of it, where the
// line itself has no room to say so.
export function Detail(props: {
  text: string;
  pattern: Pattern | undefined;
  made: Made | undefined;
  period: string;
  now: number;
  what?: JSX.Element | undefined;
  onPattern: () => void;
}) {
  const { pattern, made } = props;
  return (
    <div class="logs-detail">
      {props.what}
      {pattern !== undefined && (
        <>
          <div class="logs-pattern">
            <PatternText text={pattern.text} />
          </div>
          <p>
            {pattern.lines === 1
              ? "This is the only line"
              : `This line is one of ${count(pattern.lines)}`}{" "}
            with this pattern {props.period}. The pattern was first seen{" "}
            {seenWords(pattern.first_seen_ms, props.now)}.
          </p>
        </>
      )}
      <div class="logs-acts">
        {made?.issue !== undefined && made.kind === "issue" && (
          <Link class="btn" href={`/issues/${String(made.issue)}`}>
            Open the issue
          </Link>
        )}
        {pattern !== undefined && (
          <button type="button" class="btn" onClick={props.onPattern}>
            Show only this pattern
          </button>
        )}
        <Link class="btn" href="/tuning/rules">
          {made?.kind === "ignored" ? "Open the rule" : "Add an ignore rule"}
        </Link>
        <CopyButton
          text={props.text}
          label="Copy the line"
          copied="Copied the line."
        />
      </div>
    </div>
  );
}
