import { Fragment } from "preact";

import type { MaintenanceRef } from "../maintenance";
import type { ModelStatus } from "../model-status";

export type Pin = "alert" | "digest" | "ignore";
// `trial` is a pin Panoptes set by itself and has not yet kept.
export type PinOrigin = "owner" | "suggestion" | "trial";

// A host or a service by its id and the name the owner knows it by.
export type Ref = { id: number; name: string };

export type IssueRow = {
  id: number;
  title: string;
  kind: string;
  status: string;
  hard_rule: boolean;
  level: number | null;
  count: number;
  first_seen_ms: number;
  last_seen_ms: number;
  source: Ref;
  stream: Ref | null;
  muted_until_ms: number | null;
  muted: boolean;
  pin: string | null;
  severity: Pin | null;
  stream_pin: Pin | null;
  stream_pin_origin: PinOrigin | null;
  flapping: boolean;
  // There before Panoptes watched: found by its host's first read.
  baseline: boolean;
  alert_sent_ms: number | null;
  // Written by a model, so shown only as text.
  summary: string | null;
  // The fold the issue would be shown in when there are enough of its kind.
  fold: string | null;
  // The model's name for the underlying problem, shown only as text.
  topic: string | null;
  // How many other issues on the hub share its topic and are not resolved.
  related: number;
  // The group it belongs to by its own state; null once resolved.
  bucket?: string | null;
  // Its last 24 clock hours, oldest first: sightings of a log pattern.
  last_day?: number[];
  // For an observation, whether its condition held in each of those hours.
  present?: boolean[] | null;
  // The model's suggestion when the issue can still take it.
  action?: string | null;
  action_reason?: string | null;
  // Sightings an hour before the issue got worse.
  baseline_per_hour?: number | null;
  // The window of maintenance that explained how it began.
  maintenance?: MaintenanceRef | null;
  // Its story, when two or more of the issues that began with it are open and
  // not set aside; the title may be a model's, shown only as text.
  story?: { id: number; shown: number; title: string } | null;
};

// Every key can be null: the hub passes on what the stored verdict holds.
export type Assessment = {
  summary: string | null;
  cause: string | null;
  next_step: string | null;
  by: string | null;
  model: string | null;
  note: string | null;
  at_ms: number | null;
  model_severity: Pin | null;
  base: Pin | null;
  // One the page can act on, else null; never applied by the page.
  action: string | null;
  action_reason: string | null;
  // What a model was given to go by beyond the problem itself, as its
  // request held them; nothing for a verdict no model wrote, or an older one.
  given?: { episodes: number; facts: number } | null;
};

// What the owner says fixed the issue, kept with one resolution of theirs.
export type Fix = {
  resolved_ms: number;
  at_ms: number;
  text: string;
  // When it was found again after that resolution.
  returned_ms: number | null;
};

// Whether an issue the owner resolved has stayed away, as the hub worked out,
// and what that rests on.
export type Hold = {
  state: "holding" | "waiting" | "unknown";
  on:
    | "logged"
    | "ran"
    | "checked"
    | "silent"
    | "not_run"
    | "not_checked"
    | "ignored"
    | "off"
    | "host"
    | "checks"
    | "gone"
    | "skipped"
    | "service";
  since_ms: number;
  read_ms: number | null;
  routine: string | null;
  runs: number;
};

// One of the earlier times an issue appeared, and what happened in it.
export type EarlierTime = {
  began_ms: number;
  ended_ms: number;
  alerted: boolean;
  muted: boolean;
  ignored: boolean;
  // The owner's resolve ended it, not the hub's.
  by_owner: boolean;
  // What the owner said fixed it that time.
  fix?: string | null;
};

// The earlier times as triage is told them, in counts, and the latest of
// them, oldest first.
export type Before = {
  episodes: number;
  alerted: number;
  muted: number;
  ignored: number;
  resolved_by_owner: number;
  cleared_alone: number;
  usual_minutes: number;
  this_time_minutes: number;
  latest: EarlierTime[];
};

export type Sample = { at_ms: number; slot: string; text: string };
// The lines kept around one beginning of the problem; `trigger` is where in
// them the line it began with is.
export type KeptWindow = {
  onset_ms: number;
  trigger: number;
  lines: { at_ms: number; text: string }[];
};
// A change near when the problem began: on its own service, another of its
// host's, or a host its lines name.
export type LinkedChange = {
  at_ms: number;
  // How long before the problem last began.
  before_ms: number;
  kind: string;
  relation: "stream" | "host" | "named";
  host: { id: number; name: string };
  stream: { id: number; name: string } | null;
  detail: Record<string, string>;
};
// A stream logging far more than usual: its busiest hour against its usual
// one, and the patterns most counted in it.
export type Spike = {
  start_ms: number;
  end_ms: number | null;
  lines: number;
  usual: number;
  times_usual: number;
  top: { count: number; times_usual: number | null; example: string }[];
};
export type HourCount = { hour_ms: number; count: number };
export type Happening = {
  at_ms: number;
  type: string;
  detail: Record<string, unknown>;
};
export type Change = {
  at_ms: number;
  kind: string;
  detail: Record<string, unknown>;
};

export type IssueDetail = IssueRow & {
  samples: Sample[];
  hours: HourCount[];
  baseline_per_hour: number | null;
  events: Happening[];
  changes: Change[];
  first_logged_ms: number | null;
  last_logged_ms: number | null;
  assessment: Assessment | null;
  // When Panoptes first read the issue's host, null until it has.
  source_first_read_ms: number | null;
  model?: ModelStatus;
  agent_details?: string | null;
  // The other issues on the hub with its topic, not resolved.
  related_issues?: IssueRow[];
  // Nothing for an issue seen once.
  before?: Before | null;
  // The note of the resolution it has now, and whether it can have one.
  fix?: Fix | null;
  can_say_fix?: boolean;
  hold?: Hold | null;
  // The latest note after which it came back, while it is not resolved.
  // `last_time` says it came back into the present time, not an earlier one.
  last_fix?: (Fix & { last_time: boolean }) | null;
  // Newest first; none for an issue whose beginnings kept no lines.
  windows?: KeptWindow[];
  // In the two hours before it last began, the most likely first.
  linked_changes?: LinkedChange[];
  // The spike its stream was in when it last began.
  spike?: Spike | null;
  // An observation's episodes in the last day and week; null for a log
  // pattern, whose count is of lines.
  episodes?: { day: Episodes; week: Episodes } | null;
};

// The episodes of an observation that began in a period, and of its time in
// the period how long the longest held and all of them together.
export type Episodes = {
  times: number;
  longest_ms: number;
  held_ms: number;
  ongoing: boolean;
};

export const LEVELS: Record<number, string> = {
  10: "Debug",
  20: "Info",
  30: "Warning",
  40: "Error",
  50: "Critical",
};

const SEVERITIES: Record<Pin, string> = {
  alert: "Alert",
  digest: "Digest",
  ignore: "Noise",
};

export function severityWord(severity: Pin): string {
  return SEVERITIES[severity];
}

// A redaction shows as a muted mark inside the text, never as markup.
export function Redacted(props: { text: string }) {
  const parts = props.text.split("[redacted]");
  return (
    <>
      {parts.map((part, index) => (
        <Fragment key={index}>
          {index > 0 && <span class="iss-redacted">[redacted]</span>}
          {part}
        </Fragment>
      ))}
    </>
  );
}

// A sample is as many lines as it holds; a final newline ends the last one
// rather than starting another.
export function linesOf(text: string): string[] {
  return text.replace(/\n+$/, "").split("\n");
}

// Off or a dry run sends nothing; a failing provider may still answer.
export function canAssess(model: ModelStatus | undefined): boolean {
  return (
    model === undefined || model.state === "on" || model.state === "failing"
  );
}
