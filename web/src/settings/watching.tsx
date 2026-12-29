import { useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { kept, readKept } from "../kept";
import { Link } from "../router";
import { SaveBar } from "../save-bar";
import { SelectField, TextField } from "../fields";
import { ErrorAlert, messageOf, useAction } from "../ui";
import {
  DECIMAL,
  LEVEL_FIELDS,
  LEVELS,
  PRESET_SETTINGS,
  asNumber,
  asText,
  hintOf,
  labelOf,
  textHintOf,
} from "./labels";
import { Section, Waiting, useRead } from "./parts";
import { PIPELINE } from "./paths";

// A switch has no bounds, so the form, which shows what has bounds or a length, leaves it out.
export type Pipeline = {
  values: Record<string, number | boolean | string>;
  defaults: Record<string, number | boolean | string>;
  bounds: Record<string, [number, number]>;
  // The settings that are text, with their shortest and longest value.
  lengths?: Record<string, [number, number]>;
  after_restart: string[];
};

export function LevelField(props: {
  id: string;
  name: string;
  value: string;
  error: string | undefined;
  hint: string;
  onChange: (value: string) => void;
}) {
  return (
    <SelectField
      id={props.id}
      label={labelOf(props.name)}
      value={props.value}
      options={LEVELS.map(([level, name]) => [String(level), name])}
      hint={props.hint}
      {...(props.error === undefined ? {} : { error: props.error })}
      onChange={props.onChange}
    />
  );
}

// Those a volume preset fills are set on their own page.
function shownNames(pipeline: Pipeline): string[] {
  return [
    ...Object.keys(pipeline.bounds),
    ...Object.keys(pipeline.lengths ?? {}),
  ].filter((name) => !PRESET_SETTINGS.includes(name));
}

export function Watching() {
  const [pipeline, setPipeline] = useState<Pipeline | null>(null);
  const [form, setForm] = useState<Record<string, string>>({});
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState(false);
  const { busy, error, setError, run } = useAction();
  const first = useRead(
    () => readKept<Pipeline>(PIPELINE),
    (loaded) => {
      setPipeline(loaded);
      setForm(asText(loaded.values, shownNames(loaded)));
    },
    () => kept<Pipeline>(PIPELINE),
  );

  if (pipeline === null) {
    return (
      <Section title="Reading and issues">
        <Waiting
          words="Loading the settings."
          error={first.error}
          onRetry={first.again}
        />
      </Section>
    );
  }

  const lengths = pipeline.lengths ?? {};
  const loaded = asText(pipeline.values, shownNames(pipeline));

  function submit(event: Event) {
    event.preventDefault();
    setSaved(false);
    setFieldErrors({});
    void run(async () => {
      const body = Object.fromEntries(
        Object.keys(form).map((name) => [
          name,
          name in lengths ? (form[name] ?? "") : asNumber(form[name] ?? ""),
        ]),
      );
      try {
        const answer = await api<Pipeline>(
          "PATCH",
          "/api/settings/pipeline",
          body,
        );
        setPipeline(answer);
        setForm(asText(answer.values, shownNames(answer)));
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
    <Section title="Reading and issues">
      {/* The hub's sentence for a value out of range is the one to show, under its field, not the browser's bubble. */}
      <form class="set-form" onSubmit={submit} noValidate>
        <p class="set-words">
          How Panoptes reads and when a problem becomes an issue. Each setting
          shows the range it accepts and its default.
        </p>
        <p class="set-words">
          The settings a volume preset sets are on{" "}
          <Link href="/settings/volume">Volume and privacy</Link>.
        </p>
        <div class="set-fields">
          {shownNames(pipeline).map((name) => {
            const length = lengths[name];
            if (length !== undefined) {
              return (
                <TextField
                  key={name}
                  label={labelOf(name)}
                  value={form[name] ?? ""}
                  hint={textHintOf(pipeline.defaults[name], length)}
                  error={fieldErrors[name]}
                  onInput={(value) => {
                    setForm({ ...form, [name]: value });
                  }}
                />
              );
            }
            const [low, high] = pipeline.bounds[name] ?? [0, 0];
            const id = `setting-${name}`;
            const hint = hintOf(
              name,
              pipeline.defaults[name],
              [low, high],
              pipeline.after_restart,
            );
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
        <SaveBar
          changed={Object.keys(form).some(
            (name) => form[name] !== loaded[name],
          )}
          busy={busy}
          saved={saved}
          onDiscard={() => {
            setForm(loaded);
            setFieldErrors({});
            setError(null);
            setSaved(false);
          }}
        />
      </form>
    </Section>
  );
}
