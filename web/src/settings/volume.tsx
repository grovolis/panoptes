import { useEffect, useId, useState } from "preact/hooks";

import { ApiError } from "../api";
import { kept, readKept } from "../kept";
import { inTime, NO_ANSWER, readWithin, UNREAD } from "../limit";
import { approx, costText, count, plural, usd } from "../format";
import { changeInTime, doubtsOf, unlessSaved, unsettledIn } from "./change";
import { useDraft } from "./draft";
import type { ModelSettings } from "./model";
import {
  DECIMAL,
  LEVEL_FIELDS,
  PRESET_SETTINGS,
  asNumber,
  asText,
  hintOf,
  labelOf,
} from "./labels";
import { LevelField, type Pipeline } from "./watching";
import { SaveBar } from "../save-bar";
import { TextField } from "../fields";
import { ErrorAlert, messageOf, useAction } from "../ui";
import { useReadAfterChanges, useTurn } from "../unsaved";
import { Section, Waiting } from "./parts";
import { MODEL, PIPELINE, PREVIEW, VOLUME } from "./paths";

export { PRESET_SETTINGS };

type Preset = "frugal" | "balanced" | "thorough";
type Volume = Preset | "custom";
type Privacy = "standard" | "strict";
type CostUnknown = "no_provider" | "unpriced";

type Estimate = { groups: number; requests: number; cost_usd: string | null };

export type PreviewBody = {
  window_hours: number;
  recorded: {
    runs: number;
    triaged: number;
    cost_usd: string;
    cost_known: boolean;
  };
  current: Estimate;
  presets: Record<Preset, Estimate>;
  cost_unknown: CostUnknown | null;
};

type VolumeBody = { preset: Volume };

export const COST_UNKNOWN: Record<CostUnknown, string> = {
  no_provider: "no model provider is set up",
  unpriced: "the model has no known price",
};

const FIRST_SIGHTINGS = "triage_first_sightings";

const VOLUMES: { value: Volume; title: string; detail: string }[] = [
  {
    value: "frugal",
    title: "Frugal",
    detail:
      "Errors and health problems, every 15 minutes. Warnings are counted in the digest only.",
  },
  {
    value: "balanced",
    title: "Balanced (default)",
    detail: "Warnings and above, every 5 minutes.",
  },
  {
    value: "thorough",
    title: "Thorough",
    detail:
      "Warnings and above plus anything new, with the lines around each sample.",
  },
  { value: "custom", title: "Custom", detail: "Your own values, below." },
];

// A priced model always costs something for a group sent, so nothing for
// some groups is a local model's.
function costOf(estimate: Estimate, unknown: CostUnknown | null): string {
  if (unknown !== null || estimate.cost_usd === null) {
    return `cost unknown: ${COST_UNKNOWN[unknown ?? "no_provider"]}`;
  }
  if (estimate.groups > 0 && Number(estimate.cost_usd) === 0) return "free";
  return approx(estimate.cost_usd);
}

function previewOf(estimate: Estimate, unknown: CostUnknown | null): string {
  return `Last 24 hours: about ${count(estimate.groups)} sent in ${plural(estimate.requests, "request")}, ${costOf(estimate, unknown)}.`;
}

function recordedOf(recorded: PreviewBody["recorded"]): string {
  const cost = recorded.cost_known
    ? `for ${usd(recorded.cost_usd)}`
    : costText(recorded.cost_usd, false);
  return `As set now, the last 24 hours sent ${plural(recorded.triaged, "issue")} to the model in ${plural(recorded.runs, "run")}, ${cost}.`;
}

function Choice(props: {
  name: string;
  title: string;
  lines: string[];
  checked: boolean;
  disabled?: boolean;
  onChoose: () => void;
}) {
  const id = useId();
  const lines = props.lines.map((_, i) => `${id}-line-${String(i)}`);
  return (
    <label class={props.checked ? "picked" : undefined}>
      <input
        type="radio"
        name={props.name}
        checked={props.checked}
        aria-labelledby={`${id}-title`}
        aria-describedby={lines.join(" ")}
        aria-disabled={props.disabled === true ? "true" : undefined}
        onClick={(event) => {
          if (props.disabled === true) event.preventDefault();
        }}
        onChange={() => {
          if (props.disabled !== true) props.onChoose();
        }}
      />
      <span>
        <b id={`${id}-title`}>{props.title}</b>
        {props.lines.map((line, i) => (
          <small key={line} id={lines[i]}>
            {line}
          </small>
        ))}
      </span>
    </label>
  );
}

export function VolumeChoice(props: {
  // Null while it is not known, so that any of them can be chosen.
  value: Volume | null;
  onChoose: (p: Preset) => void;
  preview: PreviewBody | null;
  allowCustom: boolean;
}) {
  const name = useId();
  // With no runs to go on every estimate is nothing, which would make each
  // preset look as cheap as the next.
  const preview =
    props.preview !== null && props.preview.recorded.runs > 0
      ? props.preview
      : null;
  const empty = props.preview !== null && preview === null;
  return (
    <div class="set-stack">
      {preview !== null && <p>{recordedOf(preview.recorded)}</p>}
      <fieldset class="set-choice">
        <legend class="set-sr">Volume</legend>
        {VOLUMES.filter((v) => props.allowCustom || v.value !== "custom").map(
          (v) => {
            const estimate =
              v.value === "custom"
                ? props.value === "custom"
                  ? preview?.current
                  : undefined
                : preview?.presets[v.value];
            const lines =
              estimate === undefined || preview === null
                ? [v.detail]
                : [v.detail, previewOf(estimate, preview.cost_unknown)];
            const value = v.value;
            return (
              <Choice
                key={value}
                name={name}
                title={v.title}
                lines={lines}
                checked={props.value === value}
                // Custom is what editing a value below makes, not a choice.
                disabled={value === "custom" && props.value !== "custom"}
                onChoose={() => {
                  if (value !== "custom") props.onChoose(value);
                }}
              />
            );
          },
        )}
      </fieldset>
      {preview !== null && (
        <p class="set-note">
          An estimate from what the last 24 hours recorded. Estimates leave out
          the one-off triage of what a host&apos;s first read found.
        </p>
      )}
      {empty && (
        <p class="set-note">
          Nothing recorded yet to estimate from; the estimate appears after the
          first runs.
        </p>
      )}
    </div>
  );
}

const PRIVACY: { value: Privacy; title: string; detail: string }[] = [
  {
    value: "standard",
    title: "Standard",
    detail: "Secrets are removed before anything is stored or sent.",
  },
  {
    value: "strict",
    title: "Strict",
    detail:
      "Secrets are removed, and addresses, hostnames, email addresses and MAC addresses are replaced with placeholders such as host-3 before a request is sent, and put back in the answer here.",
  },
];

export function PrivacyChoice(props: {
  // Null while it is not known, as the volume is.
  value: Privacy | null;
  onChoose: (v: Privacy) => void;
}) {
  const name = useId();
  return (
    <fieldset class="set-choice">
      <legend class="set-sr">Privacy</legend>
      {PRIVACY.map((p) => (
        <Choice
          key={p.value}
          name={name}
          title={p.title}
          lines={[p.detail]}
          checked={props.value === p.value}
          onChoose={() => {
            props.onChoose(p.value);
          }}
        />
      ))}
    </fieldset>
  );
}

// docs/privacy.md, "What Strict does not hide", word for word.
export function StrictDoesNotHide() {
  return (
    <div class="set-limits">
      <p>Strict does not hide:</p>
      <ul>
        <li>
          container and image names (<code>web</code>,{" "}
          <code>nextcloud/server:29</code>), except a registry host in an
          image's name, which is a hostname;
        </li>
        <li>Compose project and service names;</li>
        <li>Home Assistant entity names, areas and device names;</li>
        <li>
          user names, names of people, and anything in the text of a log message
          that is not shaped like an address;
        </li>
        <li>file paths and directory names;</li>
        <li>
          a hostname that is a single word and not in a URL (<code>nas</code>,{" "}
          <code>proxmox01</code>), since nothing separates it from any other
          word, except where it is the source's name: the Docker host's name is
          hidden in the request's source field, but not where a log line or a
          container's name spells it out;
        </li>
        <li>
          a hostname under a public suffix that is not in the built-in list, or
          written in non-Latin letters outside a URL;
        </li>
        <li>
          an IPv6 or MAC address written straight after a hexadecimal digit or a
          colon (<code>dead2001:db8::1</code>), and an IPv4 address written
          straight after a digit (<code>1192.0.2.10</code>);
        </li>
        <li>
          a MAC address written as <code>aabb.ccdd.eeff</code> (the Cisco form)
          or without separators (<code>aabbccddeeff</code>);
        </li>
        <li>
          an address spelled into a name with dashes (<code>ip-192-0-2-10</code>
          ), and a hostname that is encoded (<code>xn--</code> forms) or whose
          last label has a hyphen;
        </li>
        <li>
          an email address with an apostrophe in the part before the{" "}
          <code>@</code> (<code>o'brien@example.org</code> is found from{" "}
          <code>brien@</code> on, so the first part stays), or whose domain
          holds anything but ASCII letters, digits and hyphens;
        </li>
        <li>
          an IPv6 address next to a letter when it holds no digit at all (
          <code>dead::beef</code>), which is read as a word.
        </li>
      </ul>
    </div>
  );
}

const TITLES: Record<Preset, string> = {
  frugal: "Frugal",
  balanced: "Balanced",
  thorough: "Thorough",
};

function restartNote(before: Pipeline, after: Pipeline): string {
  const changed = after.after_restart.filter(
    (name) => before.values[name] !== after.values[name],
  );
  if (changed.length === 0) return "";
  const names = changed.map((name) => labelOf(name).toLowerCase()).join(", ");
  return ` The change to ${names} applies after the hub restarts.`;
}

function CustomValues(props: {
  pipeline: Pipeline;
  onSaved: (pipeline: Pipeline) => Promise<void>;
}) {
  const { pipeline } = props;
  const unsettled = unsettledIn(PIPELINE);
  // A preset sets them all.
  const doubted = (name: string) =>
    unsettled.has(name) || unsettled.has("preset");
  const draft = useDraft<Record<string, string>>(doubted);
  const loaded = asText(pipeline.values, PRESET_SETTINGS);
  const form = draft.over(loaded);
  const box = useDraft<{ checked: boolean }>(() => doubted(FIRST_SIGHTINGS));
  const stored = { checked: pipeline.values[FIRST_SIGHTINGS] === true };
  const firstSightings = box.over(stored).checked;
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState(false);
  const [restart, setRestart] = useState("");
  const { busy, error, setError, run } = useAction();
  const checkId = useId();

  const changes: Record<string, number | boolean | null> = {};
  for (const [name, text] of Object.entries(form)) {
    const value = asNumber(text);
    if (value !== pipeline.values[name] || draft.unsure.includes(name)) {
      changes[name] = value;
    }
  }
  if (firstSightings !== stored.checked || box.unsure.length > 0) {
    changes[FIRST_SIGHTINGS] = firstSightings;
  }

  async function save() {
    setSaved(false);
    setRestart("");
    setFieldErrors({});
    await run(async () => {
      try {
        const answer =
          Object.keys(changes).length === 0
            ? pipeline
            : await changeInTime<Pipeline>("PATCH", PIPELINE, changes);
        draft.settle(form);
        box.settle({ checked: firstSightings });
        await props.onSaved(answer);
        setSaved(true);
        setRestart(restartNote(pipeline, answer).trim());
      } catch (refused) {
        if (refused instanceof ApiError && refused.fields !== undefined) {
          setFieldErrors(refused.fields);
        }
        setError(messageOf(refused));
      }
    });
  }

  return (
    <Section title="Custom values">
      <form class="set-form" noValidate>
        <p class="set-words">
          Editing any of these makes the volume Custom. Each shows the range it
          accepts and its default.
        </p>
        <div class="set-fields">
          {PRESET_SETTINGS.filter((name) => name in pipeline.bounds).map(
            (name) => {
              const [low, high] = pipeline.bounds[name] ?? [0, 0];
              const hint = hintOf(
                name,
                pipeline.defaults[name],
                [low, high],
                pipeline.after_restart,
              );
              const onChange = (value: string) => {
                draft.edit({ [name]: value }, loaded);
              };
              return LEVEL_FIELDS.has(name) ? (
                <LevelField
                  key={name}
                  id={`volume-${name}`}
                  name={name}
                  value={form[name] ?? ""}
                  error={fieldErrors[name]}
                  hint={hint}
                  onChange={onChange}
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
                  onInput={onChange}
                />
              );
            },
          )}
        </div>
        {FIRST_SIGHTINGS in pipeline.values && (
          <div class="field">
            <label class="set-check">
              <input
                type="checkbox"
                checked={firstSightings}
                aria-describedby={
                  fieldErrors[FIRST_SIGHTINGS] === undefined
                    ? undefined
                    : `${checkId}-error`
                }
                onChange={(event) => {
                  box.edit({ checked: event.currentTarget.checked }, stored);
                }}
              />
              {labelOf(FIRST_SIGHTINGS)}
            </label>
            {fieldErrors[FIRST_SIGHTINGS] !== undefined && (
              <p id={`${checkId}-error`} class="field-error">
                {fieldErrors[FIRST_SIGHTINGS]}
              </p>
            )}
          </div>
        )}
        <ErrorAlert
          message={unlessSaved(error, Object.keys(changes).length > 0)}
        />
        {/* Present before it is filled, so that the note is announced. */}
        <p role="status" aria-live="polite" class="set-said">
          {restart}
        </p>
        <SaveBar
          changed={Object.keys(changes).length > 0}
          busy={busy}
          saved={saved}
          onSave={save}
          onDiscard={() => {
            draft.discard();
            box.discard();
            setFieldErrors({});
            setError(null);
            setSaved(false);
            setRestart("");
          }}
        />
      </form>
    </Section>
  );
}

// The three answers the page draws from, when this session has all of them.
function keptVolume(): { v: VolumeBody; p: Pipeline; m: ModelSettings } | null {
  const v = kept<VolumeBody>(VOLUME);
  const p = kept<Pipeline>(PIPELINE);
  const m = kept<ModelSettings>(MODEL);
  return v === undefined || p === undefined || m === undefined
    ? null
    : { v, p, m };
}

// What the settings page and the setup wizard share: the volume, the
// pipeline it sets, the privacy level and the preview, and choosing each.
// The settings page draws what this session last read while it reads again;
// the setup wizard, where nothing has been read before, starts empty.
export function useVolumePrivacy(fromKept = false) {
  const had = fromKept ? keptVolume() : null;
  const [volume, setVolume] = useState<Volume | null>(had?.v.preset ?? null);
  const [pipeline, setPipeline] = useState<Pipeline | null>(had?.p ?? null);
  const [privacy, setPrivacy] = useState<Privacy | null>(
    had?.m.privacy ?? null,
  );
  // The month's cap on spending, null for none, undefined until read.
  const [cap, setCap] = useState<string | null | undefined>(
    had?.m.monthly_cap_usd,
  );
  const [preview, setPreview] = useState<PreviewBody | null>(
    fromKept ? (kept<PreviewBody>(PREVIEW) ?? null) : null,
  );
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [privacySaved, setPrivacySaved] = useState<string | null>(null);
  // A preset rewrites the values, so a form of them starts again from them.
  const [chosenCount, setChosenCount] = useState(0);
  const choosing = useAction();
  const protecting = useAction();
  const inTurn = useTurn();
  // What was last asked for, which the hub may be found to have.
  const [asked, setAsked] = useState<{ volume?: Preset; privacy?: Privacy }>(
    {},
  );

  const [tries, setTries] = useState(0);

  function read(signal?: AbortSignal): Promise<void> {
    setLoadError(null);
    readKept<PreviewBody>(PREVIEW).then(setPreview, (failed: unknown) => {
      setPreviewError(messageOf(failed));
    });
    return Promise.all([
      readWithin<VolumeBody>(VOLUME, signal),
      readWithin<Pipeline>(PIPELINE, signal),
      readWithin<ModelSettings>(MODEL, signal),
    ]).then(
      ([v, p, m]) => {
        setVolume(v.preset);
        setPipeline(p);
        setPrivacy(m.privacy);
        setCap(m.monthly_cap_usd);
      },
      (failed: unknown) => {
        setLoadError(signal?.aborted === true ? NO_ANSWER : messageOf(failed));
        // For what is waiting on this read to know that it failed.
        if (signal !== undefined) throw failed;
      },
    );
  }

  useEffect(() => {
    void read();
  }, [tries]);
  useReadAfterChanges(
    read,
    () => volume !== null && pipeline !== null && privacy !== null,
  );

  // Asked for again, as Try again does when the first read failed.
  function again() {
    setPreviewError(null);
    setTries((n) => n + 1);
  }

  function choose(preset: Preset) {
    if (choosing.busy || pipeline === null) return;
    const before = pipeline;
    setChosen(null);
    setAsked((was) => ({ ...was, volume: preset }));
    void choosing.run(async () => {
      const answer = await inTurn(() =>
        changeInTime<Pipeline & VolumeBody>("PUT", VOLUME, { preset }),
      );
      setPipeline(answer);
      setVolume(answer.preset);
      setChosenCount((n) => n + 1);
      setChosen(`${TITLES[preset]} is set.${restartNote(before, answer)}`);
    });
  }

  function protect(level: Privacy) {
    if (protecting.busy) return;
    setPrivacySaved(null);
    setAsked((was) => ({ ...was, privacy: level }));
    void protecting.run(async () => {
      const answer = await inTurn(() =>
        changeInTime<ModelSettings>("PATCH", MODEL, { privacy: level }),
      );
      setPrivacy(answer.privacy);
      setPrivacySaved(
        answer.privacy === "strict" ? "Strict is set." : "Standard is set.",
      );
    });
  }

  async function valuesSaved(answer: Pipeline) {
    setPipeline(answer);
    setChosen(null);
    // The hub decides which preset the values now match, if any.
    const read = await inTime(
      (signal) => readWithin<VolumeBody>(VOLUME, signal),
      UNREAD,
    );
    setVolume(read.preset);
  }

  const volumeKnown = doubtsOf(VOLUME).size === 0;
  const privacyKnown = !doubtsOf(MODEL).has("privacy");
  return {
    volume,
    volumeShown: volumeKnown ? volume : null,
    privacyShown: privacyKnown ? privacy : null,
    pipeline,
    privacy,
    cap,
    preview,
    previewError,
    loadError,
    chosen,
    privacySaved,
    chosenCount,
    again,
    choose,
    protect,
    valuesSaved,
    choosing: {
      busy: choosing.busy,
      error: unlessSaved(
        choosing.error,
        !volumeKnown || volume !== asked.volume,
      ),
    },
    protecting: {
      busy: protecting.busy,
      error: unlessSaved(
        protecting.error,
        !privacyKnown || privacy !== asked.privacy,
      ),
    },
  };
}

export function VolumePrivacy() {
  const v = useVolumePrivacy(true);
  const { volume, pipeline, privacy, preview } = v;

  if (volume === null || pipeline === null || privacy === null) {
    return (
      <Section title="Volume">
        <Waiting
          words="Loading the settings."
          error={v.loadError}
          onRetry={v.again}
        />
      </Section>
    );
  }

  return (
    <>
      <Section title="Volume">
        <div class="set-form">
          <p class="set-words">
            How much Panoptes sends to the model, and how often.
          </p>
          <VolumeChoice
            value={v.volumeShown}
            onChoose={v.choose}
            preview={preview}
            allowCustom
          />
          {preview === null && v.previewError !== null && (
            <p class="set-words">
              The last 24 hours could not be estimated. {v.previewError}
            </p>
          )}
          <ErrorAlert message={v.choosing.error} />
          <p role="status" aria-live="polite" class="set-said">
            {v.chosen}
          </p>
        </div>
      </Section>
      <CustomValues
        key={v.chosenCount}
        pipeline={pipeline}
        onSaved={v.valuesSaved}
      />
      <Section title="Privacy">
        <div class="set-form">
          <PrivacyChoice value={v.privacyShown} onChoose={v.protect} />
          <ErrorAlert message={v.protecting.error} />
          <p role="status" aria-live="polite" class="set-said">
            {v.privacySaved}
          </p>
          <StrictDoesNotHide />
        </div>
      </Section>
    </>
  );
}
