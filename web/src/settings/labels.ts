// The settings a volume preset fills, in the order the Custom form shows them.
export const PRESET_SETTINGS: string[] = [
  "interval_seconds",
  "triage_min_level",
  "triage_samples",
  "samples_first",
  "samples_recent",
  "escalation_multiple",
  "triage_max_groups",
  "triage_first_sightings",
  "triage_context_lines",
];

const LABELS: Record<string, string> = {
  interval_seconds: "Seconds between runs",
  min_level: "Lowest log level to look at",
  first_read_hours: "Hours of log to read the first time",
  max_events_per_stream: "Most events to read from one stream in a run",
  max_line_bytes: "Longest log line to keep, in bytes",
  max_batch_bytes: "Most log text to read from one stream in a run, in bytes",
  samples_first: "Samples kept from an issue's first events",
  samples_recent: "Samples kept from an issue's latest events",
  escalation_multiple:
    "Rate, as a multiple of normal, at which an issue gets worse",
  escalation_min_count: "Fewest events before an issue can get worse",
  resolve_after_hours:
    "Longest wait, in hours without an event, before an issue is resolved",
  learning_days: "Days of learning after a host is added",
  unhealthy_after_minutes: "Minutes unhealthy before it is reported",
  restart_loop_count: "Restarts that make a restart loop",
  restart_loop_minutes: "Minutes in which those restarts are counted",
  unreachable_after_minutes: "Minutes unreachable before it is reported",
  silence_after_hours: "Hours of silence before a steady stream is reported",
  max_new_issues_per_stream_run: "Most new issues from one stream in a run",
  max_patterns_per_stream: "Most message patterns remembered for a stream",
  triage_max_groups: "Most issues sent to the model in a run",
  triage_samples: "Sample lines sent with each issue",
  triage_min_level: "Lowest log level sent to the model",
  triage_first_sightings: "Also send anything a stream has never logged before",
  triage_context_lines: "Lines sent from either side of each sample",
  first_read_entries: "Home Assistant log entries to read the first time",
  ha_expected_offline_label:
    "Home Assistant label of devices expected to be offline",
  keep_runs_days: "Keep runs, deliveries and model calls (days)",
  keep_resolved_days: "Keep a resolved issue's samples and history (days)",
  keep_digests_days: "Keep digests (days)",
  keep_placeholders_days: "Forget unused Strict placeholders after (days)",
  keep_gone_days: "Forget a container that is gone after (days)",
};

export const LEVEL_FIELDS = new Set(["min_level", "triage_min_level"]);

export const LEVELS: [number, string][] = [
  [10, "Debug"],
  [20, "Info"],
  [30, "Warning"],
  [40, "Error"],
  [50, "Critical"],
];

// The one setting that is a fraction; the rest are whole numbers.
export const DECIMAL = new Set(["escalation_multiple"]);

export function labelOf(name: string): string {
  return LABELS[name] ?? name.replaceAll("_", " ");
}

export function hintOf(
  name: string,
  fallback: number | boolean | string | undefined,
  [low, high]: [number, number],
  afterRestart: string[],
): string {
  const restart = afterRestart.includes(name)
    ? " A change applies after the hub restarts."
    : "";
  const range = LEVEL_FIELDS.has(name)
    ? `Default ${LEVELS.find(([level]) => level === fallback)?.[1] ?? String(fallback)}.`
    : `Default ${String(fallback)}. From ${String(low)} to ${String(high)}.`;
  return range + restart;
}

export function textHintOf(
  fallback: number | boolean | string | undefined,
  [shortest, longest]: [number, number],
): string {
  return `Default ${String(fallback)}. From ${String(shortest)} to ${String(longest)} characters.`;
}

export function asText(
  values: Record<string, number | boolean | string>,
  names: string[],
): Record<string, string> {
  return Object.fromEntries(
    names
      .filter((name) => ["number", "string"].includes(typeof values[name]))
      .map((name) => [name, String(values[name])]),
  );
}

// An empty field goes as null, which the hub refuses by name, rather than
// as 0, which it might accept.
export function asNumber(text: string): number | null {
  return text.trim() === "" ? null : Number(text);
}
