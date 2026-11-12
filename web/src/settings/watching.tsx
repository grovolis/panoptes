import { useEffect, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import {
  Button,
  ErrorAlert,
  Panel,
  TextField,
  messageOf,
  useAction,
} from "../ui";

// A switch has no bounds, so the form, which shows what has bounds, leaves it out.
type Pipeline = {
  values: Record<string, number | boolean>;
  defaults: Record<string, number | boolean>;
  bounds: Record<string, [number, number]>;
  after_restart: string[];
};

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
  resolve_after_hours: "Hours without an event before an issue is resolved",
  learning_days: "Days of learning after a source is added",
  unhealthy_after_minutes: "Minutes unhealthy before it is reported",
  restart_loop_count: "Restarts that make a restart loop",
  restart_loop_minutes: "Minutes in which those restarts are counted",
  unreachable_after_minutes: "Minutes unreachable before it is reported",
  silence_after_hours: "Hours of silence before a steady stream is reported",
  max_new_issues_per_stream_run: "Most new issues from one stream in a run",
  max_patterns_per_stream: "Most message patterns remembered for a stream",
  triage_max_groups: "Most problems sent to the model in a run",
  triage_samples: "Sample lines sent with each problem",
  triage_min_level: "Lowest log level sent to the model",
  triage_context_lines: "Lines sent from either side of each sample",
};

const LEVEL_FIELDS = new Set(["min_level", "triage_min_level"]);

const LEVELS: [number, string][] = [
  [10, "Debug"],
  [20, "Info"],
  [30, "Warning"],
  [40, "Error"],
  [50, "Critical"],
];

// The one setting that is a fraction; the rest are whole numbers.
const DECIMAL = new Set(["escalation_multiple"]);

function labelOf(name: string): string {
  return LABELS[name] ?? name.replaceAll("_", " ");
}

function asText(
  values: Record<string, number | boolean>,
): Record<string, string> {
  return Object.fromEntries(
    Object.entries(values)
      .filter(([, value]) => typeof value === "number")
      .map(([name, value]) => [name, String(value)]),
  );
}

// An empty field goes as null, which the hub refuses by name, rather than
// as 0, which it might accept.
function asNumber(text: string): number | null {
  return text.trim() === "" ? null : Number(text);
}

function LevelField(props: {
  id: string;
  name: string;
  value: string;
  error: string | undefined;
  hint: string;
  onChange: (value: string) => void;
}) {
  const hintId = `${props.id}-hint`;
  const errorId = `${props.id}-error`;
  return (
    <div class="field">
      <label for={props.id}>{labelOf(props.name)}</label>
      <select
        id={props.id}
        class="input"
        value={props.value}
        aria-invalid={props.error === undefined ? undefined : true}
        aria-describedby={
          props.error === undefined ? hintId : `${hintId} ${errorId}`
        }
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        {LEVELS.map(([level, name]) => (
          <option key={level} value={String(level)}>
            {name}
          </option>
        ))}
      </select>
      <p id={hintId} class="hint">
        {props.hint}
      </p>
      {props.error !== undefined && (
        <p id={errorId} class="field-error">
          {props.error}
        </p>
      )}
    </div>
  );
}

export function Watching() {
  const [pipeline, setPipeline] = useState<Pipeline | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState(false);
  const [loadError, setLoadError] = useState<string | null>(null);
  const { busy, error, setError, run } = useAction();

  useEffect(() => {
    api<Pipeline>("GET", "/api/settings/pipeline").then(
      (loaded) => {
        setPipeline(loaded);
        setForm(asText(loaded.values));
      },
      (failed: unknown) => {
        setLoadError(messageOf(failed));
      },
    );
  }, []);

  if (pipeline === null) {
    return (
      <Panel title="Watching">
        <div class="body">
          {loadError === null ? (
            <p role="status" class="muted">
              Loading the settings.
            </p>
          ) : null}
          <ErrorAlert message={loadError} />
        </div>
      </Panel>
    );
  }

  function submit(event: Event) {
    event.preventDefault();
    setSaved(false);
    setFieldErrors({});
    void run(async () => {
      const body = Object.fromEntries(
        Object.keys(form).map((name) => [name, asNumber(form[name] ?? "")]),
      );
      try {
        const answer = await api<Pipeline>(
          "PATCH",
          "/api/settings/pipeline",
          body,
        );
        setPipeline(answer);
        setForm(asText(answer.values));
        setSaved(true);
      } catch (refused) {
        if (refused instanceof ApiError && refused.fields !== undefined) {
          setFieldErrors(refused.fields);
        }
        setError(messageOf(refused));
      }
    });
  }

  return (
    <Panel title="Watching">
      {/* The hub's sentence for a value out of range is the one to show, under its field, not the browser's bubble. */}
      <form onSubmit={submit} noValidate>
        <div class="body stack">
          <p class="muted">
            How often Panoptes reads and how it decides what matters. Each
            setting shows the range it accepts and its default.
          </p>
          <div class="fields">
            {Object.entries(pipeline.bounds).map(([name, [low, high]]) => {
              const id = `setting-${name}`;
              const fallback = pipeline.defaults[name];
              const restart = pipeline.after_restart.includes(name)
                ? " A change applies after the hub restarts."
                : "";
              const hint =
                (LEVEL_FIELDS.has(name)
                  ? `Default ${LEVELS.find(([level]) => level === fallback)?.[1] ?? String(fallback)}.`
                  : `Default ${String(fallback)}. From ${String(low)} to ${String(high)}.`) +
                restart;
              return LEVEL_FIELDS.has(name) ? (
                <LevelField
                  key={name}
                  id={id}
                  name={name}
                  value={form[name] ?? ""}
                  error={fieldErrors[name]}
                  hint={hint}
                  onChange={(value) => {
                    setForm({ ...form, [name]: value });
                  }}
                />
              ) : (
                <TextField
                  key={name}
                  label={labelOf(name)}
                  type="number"
                  inputmode={DECIMAL.has(name) ? "decimal" : "numeric"}
                  step={DECIMAL.has(name) ? "any" : 1}
                  min={low}
                  max={high}
                  value={form[name] ?? ""}
                  hint={hint}
                  error={fieldErrors[name]}
                  onInput={(value) => {
                    setForm({ ...form, [name]: value });
                  }}
                />
              );
            })}
          </div>
          <ErrorAlert message={error} />
          {saved && (
            <p role="status" class="notice ok">
              Settings saved.
            </p>
          )}
        </div>
        <div class="panel-actions">
          <Button type="submit" primary disabled={busy}>
            Save settings
          </Button>
        </div>
      </form>
    </Panel>
  );
}
