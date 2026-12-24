// The owner's watches, as the hub answers them, and the words every page
// uses for them. A watch's title is an issue's title, a topic or a service's
// name: text from a log or a model, shown only as text.

import { count, plural } from "./format";

export type Scope = "issue" | "topic_host" | "topic" | "stream";
export type Loud = "alert" | "digest";
export type Cadence = "once" | "back" | "again" | "lasts" | "escalate";
type Timed = "again" | "lasts" | "escalate";

export type Watch = {
  id: number;
  scope: Scope;
  title: string;
  host: { id: number; name: string } | null;
  service: { id: number; name: string } | null;
  topic: string | null;
  loud: Loud;
  cadence: Cadence;
  every_minutes: number | null;
  through_quiet: boolean;
  reason: string | null;
  origin: string;
  from_issue_id: number | null;
  created_ms: number;
  changed_ms: number;
  // The issues it matched in the last 30 days, and how many of them Panoptes
  // alerted on by itself.
  matched?: number;
  alerted_anyway?: number;
};

export type Option = {
  scope: Scope;
  title: string;
  // What a watch this wide would have matched in the last 30 days, and how
  // much of it Panoptes alerted on by itself.
  matched?: number;
  alerted_anyway?: number;
};

// What the owner chooses beyond how wide, which a watch can change later.
export type Choice = {
  loud: Loud;
  cadence: Cadence;
  every_minutes: number | null;
  through_quiet: boolean;
  reason: string;
};

// The hub keeps no longer a reason.
export const MAX_WATCH_REASON = 500;

// The waits each timed cadence offers, in minutes, and the one it starts on.
export const WAITS: Record<Timed, readonly number[]> = {
  again: [60, 120, 360, 720, 1440],
  lasts: [15, 30, 60],
  escalate: [60, 120, 360, 720, 1440],
};
const FIRST_WAIT: Record<Timed, number> = {
  again: 360,
  lasts: 30,
  escalate: 120,
};

export function isTimed(cadence: Cadence): cadence is Timed {
  return cadence === "again" || cadence === "lasts" || cadence === "escalate";
}

export const NEW_CHOICE: Choice = {
  loud: "alert",
  cadence: "once",
  every_minutes: null,
  through_quiet: false,
  reason: "",
};

export function choiceOf(watch: Watch): Choice {
  return {
    loud: watch.loud,
    cadence: watch.cadence,
    every_minutes: watch.every_minutes,
    through_quiet: watch.through_quiet,
    reason: watch.reason ?? "",
  };
}

// A choice as it changes: a cadence brings its own wait, and the digest
// keeps only the cadences that need no alert of their own.
export function withCadence(choice: Choice, cadence: Cadence): Choice {
  return {
    ...choice,
    cadence,
    every_minutes: isTimed(cadence) ? FIRST_WAIT[cadence] : null,
  };
}

export function withLoud(choice: Choice, loud: Loud): Choice {
  if (loud === "alert") return { ...choice, loud };
  const kept = choice.cadence === "back" ? "back" : "once";
  return { ...withCadence(choice, kept), loud, through_quiet: false };
}

export function cadencesFor(loud: Loud): Cadence[] {
  return loud === "alert"
    ? ["once", "back", "again", "lasts", "escalate"]
    : ["once", "back"];
}

export function waitWords(minutes: number): string {
  if (minutes % 1440 === 0) {
    const days = minutes / 1440;
    return days === 1 ? "1 day" : `${String(days)} days`;
  }
  if (minutes % 60 === 0) {
    const hours = minutes / 60;
    return hours === 1 ? "1 hour" : `${String(hours)} hours`;
  }
  return `${String(minutes)} minutes`;
}

// A wait after "every": "every day", not "every 1 day".
function everyWords(minutes: number): string {
  if (minutes === 60) return "hour";
  if (minutes === 1440) return "day";
  return waitWords(minutes);
}

// How often, as the choice is named in a list of them.
export function cadenceWords(cadence: Cadence): string {
  switch (cadence) {
    case "once":
      return "When it begins or comes back";
    case "back":
      return "Every time, even if it keeps coming and going";
    case "again":
      return "Again and again while it goes on";
    case "lasts":
      return "Only once it has gone on a while";
    case "escalate":
      return "In the digest, then an alert if still open";
  }
}

// How often, said of a watch as it is.
export function oftenWords(watch: {
  cadence: Cadence;
  every_minutes: number | null;
  through_quiet: boolean;
}): string {
  const wait = waitWords(watch.every_minutes ?? 0);
  const said: Record<Cadence, string> = {
    once: "When it begins or comes back",
    back: "Every time it comes back",
    again: `Again every ${everyWords(watch.every_minutes ?? 0)} while it goes on`,
    lasts: `Once it has gone on for ${wait}`,
    escalate: `In the digest, then an alert after ${wait}`,
  };
  return (
    said[watch.cadence] + (watch.through_quiet ? ", quiet hours included" : "")
  );
}

// How wide, as the sheet offers it for an issue.
export function optionWords(
  option: Option,
  host: string,
  service: string | null,
): { title: string; detail: string } {
  switch (option.scope) {
    case "issue":
      return {
        title: "This issue",
        detail: `“${option.title}”, every time it appears`,
      };
    case "topic_host":
      return {
        title: `“${option.title}” on ${host}`,
        detail: "Any issue Panoptes files under this topic on this host",
      };
    case "topic":
      return {
        title: `“${option.title}” on any host`,
        detail: "Any issue Panoptes files under this topic, wherever it is",
      };
    case "stream":
      return {
        title: `Everything ${service ?? option.title} logs`,
        detail: `Every issue of ${service ?? option.title} on ${host}`,
      };
  }
}

// What a watch watches, as a list names it.
export function watchedWords(watch: Watch): string {
  const host = watch.host?.name ?? "";
  switch (watch.scope) {
    case "issue":
      return `“${watch.title}”${watch.service !== null ? ` on ${watch.service.name}` : host === "" ? "" : ` on ${host}`}`;
    case "topic_host":
      return `Anything about “${watch.title}” on ${host}`;
    case "topic":
      return `Anything about “${watch.title}”, on any host`;
    case "stream":
      return `Everything ${watch.title} on ${host} logs`;
  }
}

function subjectOf(
  scope: Scope,
  title: string,
  host: string,
  service: string | null,
): string {
  switch (scope) {
    case "issue":
      return "this issue";
    case "topic_host":
      return `anything about “${title}” on ${host}`;
    case "topic":
      return `anything about “${title}”, on any host,`;
    case "stream":
      return `anything ${service ?? title} logs`;
  }
}

// The sheet's sentence: what will happen from now on, in one line.
export function fromNow(
  scope: Scope,
  title: string,
  host: string,
  service: string | null,
  choice: Choice,
): string {
  const subject = subjectOf(scope, title, host, service);
  const wait = waitWords(choice.every_minutes ?? 0);
  const quiet =
    choice.loud === "alert" && choice.through_quiet
      ? ", quiet hours included"
      : "";
  const told =
    choice.loud === "digest"
      ? "goes in your digest"
      : {
          once: "alerts you when it begins or comes back",
          back: "alerts you every time it comes back, even if it keeps coming and going",
          again: `alerts you, and again every ${everyWords(choice.every_minutes ?? 0)} while it goes on`,
          lasts: `alerts you once it has gone on for ${wait}`,
          escalate: `goes in your digest, then alerts you if it is still open after ${wait}`,
        }[choice.cadence];
  return `From now on, ${subject} ${told}${quiet}.`;
}

// What a way to watch would have matched, before it is chosen.
export function wouldWords(option: Option): string | null {
  const { matched, alerted_anyway: anyway } = option;
  if (matched === undefined || anyway === undefined) return null;
  if (matched === 0) return "This would have matched nothing in 30 days.";
  if (matched === 1) {
    return `This would have matched 1 issue in 30 days, which ${anyway === 1 ? "alerted anyway" : "did not alert by itself"}.`;
  }
  const found = `This would have matched ${plural(matched, "issue")} in 30 days`;
  return anyway === 0
    ? `${found}; Panoptes alerted on none of them by itself.`
    : `${found}; ${count(anyway)} of them alerted anyway.`;
}

// What a watch adds, said only when everything it matched in the last 30
// days alerted anyway.
export function addsWords(watch: Watch): string | null {
  const matched = watch.matched ?? 0;
  if (matched === 0 || watch.alerted_anyway !== matched) return null;
  return watch.cadence === "once"
    ? "Panoptes alerted on everything this matched by itself, so it adds nothing."
    : "Panoptes alerted on everything this matched by itself; the watch only adds the repeats.";
}
