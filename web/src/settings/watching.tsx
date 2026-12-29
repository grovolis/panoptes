import { useState } from "preact/hooks";

import { ApiError } from "../api";
import { kept } from "../kept";
import { readWithin } from "../limit";
import { Link } from "../router";
import { SaveBar } from "../save-bar";
import { SelectField, TextField } from "../fields";
import { ErrorAlert, messageOf, useAction } from "../ui";
import { changeInTime, unlessSaved, unsettledIn } from "./change";
import { useDraft } from "./draft";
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
  const unsettled = unsettledIn(PIPELINE);
  const draft = useDraft<Record<string, string>>((name) => unsettled.has(name));
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState(false);
  const { busy, error, setError, run } = useAction();
  const first = useRead(
    (signal) => readWithin<Pipeline>(PIPELINE, signal),
    setPipeline,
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
  const form = draft.over(loaded);
  // Only these are sent, so that a setting nobody touched here is not put back
  // to what this page last read of it.
  const changed = Object.keys(form).filter(
    (name) => form[name] !== loaded[name] || draft.unsure.includes(name),
  );

  async function save() {
    setSaved(false);
    setFieldErrors({});
    await run(async () => {
      const body = Object.fromEntries(
        changed.map((name) => [
          name,
          name in lengths ? (form[name] ?? "") : asNumber(form[name] ?? ""),
        ]),
      );
      try {
        // Nothing is left to send when the hub was found to have it already.
        if (changed.length > 0) {
          setPipeline(await changeInTime<Pipeline>("PATCH", PIPELINE, body));
        }
        draft.settle(form);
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
      <form class="set-form" noValidate>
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
                    draft.edit({ [name]: value }, loaded);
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
                  draft.edit({ [name]: value }, loaded);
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
                  draft.edit({ [name]: value }, loaded);
                }}
              />
            );
          })}
        </div>
        <ErrorAlert message={unlessSaved(error, changed.length > 0)} />
        <SaveBar
          changed={changed.length > 0}
          busy={busy}
          saved={saved}
          onSave={save}
          onDiscard={() => {
            draft.discard();
            setFieldErrors({});
            setError(null);
            setSaved(false);
          }}
        />
      </form>
    </Section>
  );
}
