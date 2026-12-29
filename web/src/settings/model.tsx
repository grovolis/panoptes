import { useEffect, useId, useRef, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { kept } from "../kept";
import { NoAnswer, readWithin } from "../limit";
import { SaveBar } from "../save-bar";
import { SelectField, TextField } from "../fields";
import { Button, ErrorAlert, messageOf, useAction } from "../ui";
import { useTurn } from "../unsaved";
import { changeInTime, UNANSWERED, unlessSaved, unsettledIn } from "./change";
import { SecretField, take } from "./channels";
import { useDraft } from "./draft";
import { Section, Tag, Waiting, useRead } from "./parts";
import { MODEL, PRESETS } from "./paths";

type Capability = "json_schema" | "json_object" | "prompt_only";

type PresetPrice = {
  input: string | null;
  output: string | null;
  cache_read: string | null;
  cache_write: string | null;
};

export type Preset = {
  id: string;
  name: string;
  adapter: string;
  base_url: string | null;
  auth: "x_api_key" | "bearer" | "api_key_header" | "none";
  key_required: boolean;
  triage_model: string | null;
  digest_model: string | null;
  capability: Capability;
  prices: Record<string, PresetPrice>;
  local: boolean;
  tested: boolean;
};

type Job = "triage" | "digest";

type JobPrice = {
  input: string;
  output: string;
  cache_read: string | null;
  cache_write: string | null;
};

export type JobValue = {
  preset: string | null;
  model: string | null;
  base_url: string | null;
  capability: string | null;
  price: JobPrice | null;
};

export type ModelSettings = {
  triage: JobValue & { key_set: boolean };
  digest: JobValue & { key_set: boolean };
  privacy: "standard" | "strict";
  about_setup: string;
  dry_run: boolean;
  keep_request_bodies: boolean;
  timeout_seconds: number;
  monthly_cap_usd: string | null;
  monthly_token_cap: number | null;
  digest_effort: Effort;
  digest_max_tokens: number;
};

type Effort = "low" | "medium" | "high";

const EFFORTS: [Effort, string][] = [
  ["low", "Low"],
  ["medium", "Medium"],
  ["high", "High"],
];

const MAX_ABOUT_SETUP = 2000;
const NO_PRICE =
  "No known price for this model. Enter one to use a cap in dollars.";
export const NO_DEFAULT_MODEL =
  "This preset has no default model, so enter one.";
export const MODEL_NEEDED = "Enter the model's name.";
const LOCALHOST =
  "Inside the Panoptes container, localhost is the container itself. Use the address of the machine that runs the model.";
const KEY_NOT_SAVED = "The key was not saved, so nothing else was.";
// The field is emptied as it is sent, so there is nothing left to try again.
const KEY_AGAIN =
  "The hub did not answer, so the key may not be saved. Type it again.";
export const KEY_UNSURE = "The key may not be saved, so nothing else was.";
const ONLY_KEY_UNSURE = "The settings are saved, but the key may not be.";

export function takesAddress(p: Preset): boolean {
  return p.local || p.id === "custom" || p.base_url === null;
}

export function needsAddress(p: Preset): boolean {
  return p.base_url === null;
}

function defaultModel(preset: Preset, job: Job): string | null {
  return job === "triage" ? preset.triage_model : preset.digest_model;
}

// The jobs whose chosen preset has no model of its own and none typed, which
// the hub would accept and then run without the model.
export function missingModels(
  presets: Preset[],
  jobs: Partial<Record<Job, JobValue>>,
): Record<string, string> {
  const missing: Record<string, string> = {};
  for (const [job, value] of Object.entries(jobs) as [Job, JobValue][]) {
    const preset = presets.find((p) => p.id === value.preset);
    if (
      preset !== undefined &&
      value.model === null &&
      defaultModel(preset, job) === null
    ) {
      missing[`${job}.model`] = MODEL_NEEDED;
    }
  }
  return missing;
}

// A blank field leaves the choice to the preset.
function orNull(text: string): string | null {
  return text.trim() === "" ? null : text;
}

function FieldError(props: { id: string; message: string | undefined }) {
  if (props.message === undefined) return null;
  return (
    <p id={props.id} class="field-error">
      {props.message}
    </p>
  );
}

const PRICE_FIELDS: [keyof JobPrice, string][] = [
  ["input", "Input"],
  ["output", "Output"],
  ["cache_read", "Cache read"],
  ["cache_write", "Cache write"],
];

function PriceFields(props: {
  known: PresetPrice | undefined;
  value: JobPrice | null;
  onChange: (price: JobPrice | null) => void;
  error: string | undefined;
}) {
  const id = useId();
  function change(name: keyof JobPrice, text: string) {
    const was = props.value ?? {
      input: "",
      output: "",
      cache_read: null,
      cache_write: null,
    };
    const next: JobPrice =
      name === "input" || name === "output"
        ? { ...was, [name]: text.trim() }
        : { ...was, [name]: orNull(text.trim()) };
    const empty =
      next.input === "" &&
      next.output === "" &&
      next.cache_read === null &&
      next.cache_write === null;
    props.onChange(empty ? null : next);
  }
  return (
    <fieldset
      class="set-price"
      aria-describedby={
        props.error === undefined ? `${id}-hint` : `${id}-hint ${id}-error`
      }
    >
      <legend>Price, in dollars per million tokens</legend>
      <div class="set-prices">
        {PRICE_FIELDS.map(([name, label]) => (
          <TextField
            key={name}
            label={label}
            inputmode="decimal"
            value={props.value?.[name] ?? ""}
            placeholder={props.known?.[name] ?? undefined}
            onInput={(text) => {
              change(name, text);
            }}
          />
        ))}
      </div>
      <p id={`${id}-hint`} class="set-note">
        {props.known === undefined
          ? NO_PRICE
          : "Leave empty for the preset's price."}
      </p>
      <FieldError id={`${id}-error`} message={props.error} />
    </fieldset>
  );
}

function capabilityName(capability: Capability): string {
  switch (capability) {
    case "json_schema":
      return "JSON schema";
    case "json_object":
      return "JSON object";
    case "prompt_only":
      return "Prompt only";
  }
}

export function addressHint(preset: Preset): string | undefined {
  if (preset.local) return LOCALHOST;
  if (!needsAddress(preset)) return undefined;
  return preset.id === "azure"
    ? "Azure OpenAI needs your resource's https address."
    : "Custom needs the address of the server.";
}

// The keys of the hub's field errors that a job's fields show, so that the
// rest can be listed with the form's error rather than lost.
export function shownFields(
  job: Job,
  presets: Preset[],
  value: JobValue,
  compact = false,
): string[] {
  const shown = [`${job}.preset`];
  const preset = presets.find((p) => p.id === value.preset);
  if (preset === undefined || compact) return shown;
  shown.push(`${job}.model`, `${job}.capability`);
  if (takesAddress(preset)) shown.push(`${job}.base_url`);
  if (!preset.local) shown.push(`${job}.price`);
  return shown;
}

export function OtherErrors(props: {
  errors: Record<string, string>;
  shown: string[];
}) {
  const rest = Object.entries(props.errors).filter(
    ([field]) => !props.shown.includes(field),
  );
  if (rest.length === 0) return null;
  return (
    <ul class="set-errors">
      {rest.map(([field, sentence]) => (
        <li key={field} class="field-error">
          {field}: {sentence}
        </li>
      ))}
    </ul>
  );
}

function stopsSentence(usedBy: Job[]): string {
  if (usedBy.includes("triage") && usedBy.includes("digest")) {
    return "Triage and the digest stop using the model until a key is set again.";
  }
  if (usedBy.includes("digest")) {
    return "The digest stops using the model until a key is set again.";
  }
  return "Triage stops using the model until a key is set again.";
}

export function JobFields(props: {
  job: Job;
  presets: Preset[];
  value: JobValue;
  onChange: (v: JobValue) => void;
  errors: Record<string, string>;
  compact?: boolean;
}) {
  const { job, value } = props;
  const preset = props.presets.find((p) => p.id === value.preset);
  const ordered = [
    ...props.presets.filter((p) => p.tested),
    ...props.presets.filter((p) => !p.tested),
  ];
  const error = (field: string) => props.errors[`${job}.${field}`];
  const fallback = preset === undefined ? null : defaultModel(preset, job);
  const priceModel = value.model ?? fallback;

  return (
    <div class="set-fields">
      <SelectField
        label="Provider"
        value={value.preset ?? ""}
        options={[
          ["", "None (run without a model)"],
          ...ordered.map((p): [string, string] => [p.id, p.name]),
        ]}
        error={error("preset")}
        onChange={(id) => {
          // The hub starts a job again when its preset changes, so the form does too.
          props.onChange({
            preset: id === "" ? null : id,
            model: null,
            base_url: null,
            capability: null,
            price: null,
          });
        }}
      >
        {preset !== undefined && (
          <div class="set-tags">
            {preset.tested ? <Tag>Tested</Tag> : <Tag>Community</Tag>}
            {preset.local && <Tag>Local</Tag>}
          </div>
        )}
      </SelectField>
      {preset !== undefined && props.compact !== true && (
        <>
          <TextField
            label="Model"
            value={value.model ?? ""}
            required={fallback === null}
            placeholder={fallback ?? undefined}
            hint={
              fallback === null
                ? NO_DEFAULT_MODEL
                : `Leave empty for ${fallback}.`
            }
            error={error("model")}
            onInput={(text) => {
              props.onChange({ ...value, model: orNull(text) });
            }}
          />
          {takesAddress(preset) && (
            <TextField
              label="Address"
              value={value.base_url ?? ""}
              required={needsAddress(preset)}
              placeholder={preset.base_url ?? undefined}
              hint={addressHint(preset)}
              error={error("base_url")}
              onInput={(text) => {
                props.onChange({ ...value, base_url: orNull(text) });
              }}
            />
          )}
          <SelectField
            label="Capability"
            value={value.capability ?? ""}
            options={[
              ["", `Preset's choice (${capabilityName(preset.capability)})`],
              ["json_schema", "JSON schema"],
              ["json_object", "JSON object"],
              ["prompt_only", "Prompt only"],
            ]}
            hint="Lower it only if the provider refuses requests."
            error={error("capability")}
            onChange={(capability) => {
              props.onChange({
                ...value,
                capability: capability === "" ? null : capability,
              });
            }}
          />
          {!preset.local && (
            <PriceFields
              known={
                priceModel === null ? undefined : preset.prices[priceModel]
              }
              value={value.price}
              error={error("price")}
              onChange={(price) => {
                props.onChange({ ...value, price });
              }}
            />
          )}
        </>
      )}
    </div>
  );
}

function KeyMoves(props: {
  job: Job;
  saved: ModelSettings;
  form: Form;
  unsure: Unsure;
}) {
  const { saved, form, job, unsure } = props;
  if (!saved[job].key_set || !addressMoved(saved, form, job, unsure)) {
    return null;
  }
  return (
    <p class="set-note">
      Saving the new address removes the stored key, so that it is never sent to
      another server. Type the key again for the new address.
    </p>
  );
}

// A key typed and not yet saved, which the form around the field saves with
// its own Save, so that it is not lost when the page or the step moves on.
export type PendingKey = { current: (() => Promise<boolean>) | null };

// A key typed and not sent, one on its way to the hub, or one the hub refused
// or never answered, whose field is empty again; none is all of them saved or
// never typed.
export type KeyStatus = "none" | "typed" | "sending" | "refused" | "unanswered";

// What a test of a key or an address found, in the hub's words.
type KeyTest = {
  ok: boolean;
  level: "ok" | "warn" | "fail";
  outcome: string;
  sentence: string;
};

type Tested = { text: string; warn: boolean };

export async function savePendingKeys(pending: PendingKey[]): Promise<boolean> {
  for (const key of pending) {
    const send = key.current;
    if (send !== null && !(await send())) return false;
  }
  return true;
}

export function KeyField(props: {
  preset: Preset;
  keySet: boolean;
  onChanged: (keySet: boolean) => void;
  // The jobs whose saved preset this is, which removing the key stops.
  usedBy?: Job[];
  pending?: PendingKey;
  // Told the state of the field, never what is in it.
  onStatus?: (status: KeyStatus) => void;
  // The address the key is for, for a provider whose address is the owner's
  // and not saved yet: the hub keeps such a key for one address alone. For a
  // provider that takes no key, the address a test asks.
  address?: string | null;
  // The model the job uses, which a test looks for.
  model?: string | null;
}) {
  const field = useRef<HTMLInputElement>(null);
  // The field itself, which still holds the key when the page is left before
  // its turn to be saved comes.
  const held = useRef<HTMLInputElement | null>(null);
  const [typed, setTyped] = useState(false);
  const [replacing, setReplacing] = useState(false);
  const [confirming, setConfirming] = useState(false);
  const [refusal, setRefusal] = useState<string | undefined>(undefined);
  const { busy, error, setError, run } = useAction();
  const inTurn = useTurn();
  const unanswered = refusal === KEY_AGAIN;
  const confirmId = useId();
  const path = `/api/settings/model/keys/${encodeURIComponent(props.preset.id)}`;
  const { onStatus } = props;
  const [tested, setTested] = useState<Tested | null>(null);
  const [testing, setTesting] = useState(false);
  const keyless = props.preset.auth === "none";

  // A result is of the provider, address and model it was asked with.
  useEffect(() => {
    setTested(null);
  }, [props.preset.id, props.model, props.address]);

  async function test(justSaved: boolean) {
    setTesting(true);
    setTested(null);
    try {
      const answer = await api<KeyTest>("POST", `${path}/test`, {
        model: props.model ?? null,
        // A key goes only to the address it was saved for, which the hub knows.
        ...(keyless ? { base_url: props.address ?? null } : {}),
      });
      const text =
        justSaved && answer.level === "fail"
          ? `${answer.sentence} The key is saved: replace it if it is wrong.`
          : answer.sentence;
      setTested({ text, warn: answer.level !== "ok" });
    } catch (refused) {
      setTested({ text: messageOf(refused), warn: true });
    } finally {
      setTesting(false);
    }
  }

  const result = (
    // Mounted empty, so that a screen reader announces what fills it.
    <p
      role="status"
      aria-live="polite"
      class={tested?.warn === true ? "set-said warn" : "set-said"}
    >
      {tested?.text}
    </p>
  );

  function noteTyped(now: boolean) {
    setTyped(now);
    onStatus?.(now ? "typed" : "none");
  }

  // Nothing more is to come of a key the hub never answered.
  function giveUp() {
    take(field);
    noteTyped(false);
    setRefusal(undefined);
    setReplacing(false);
  }

  // Found stored where there was none, or gone: what had no answer was done.
  useEffect(() => {
    if (props.keySet && unanswered && !typed) giveUp();
    if (error === UNANSWERED) {
      setError(null);
      setConfirming(false);
    }
  }, [props.keySet]);

  // False once it is refused; a key with no answer throws, since nobody can
  // say that it was not saved.
  async function send(): Promise<boolean> {
    // Out of the field before the request goes, whatever comes back.
    const sent = take(held);
    setTyped(false);
    onStatus?.("sending");
    setRefusal(undefined);
    setError(null);
    try {
      const answer = await changeInTime<{ key_set: boolean }>(
        "PUT",
        path,
        {
          key: sent,
          ...(props.address == null ? {} : { base_url: props.address }),
        },
        KEY_AGAIN,
      );
      onStatus?.("none");
      setReplacing(false);
      props.onChanged(answer.key_set);
      void test(true);
      return true;
    } catch (refused) {
      if (refused instanceof NoAnswer) {
        onStatus?.("unanswered");
        setRefusal(KEY_AGAIN);
        throw new NoAnswer(KEY_UNSURE);
      }
      // Still not saved, though nothing is left to send.
      onStatus?.("refused");
      const reason =
        refused instanceof ApiError ? refused.fields?.key : undefined;
      if (reason === undefined) setError(messageOf(refused));
      else setRefusal(reason);
      return false;
    }
  }

  const { pending } = props;
  useEffect(() => {
    if (pending === undefined) return undefined;
    pending.current = typed ? send : null;
    return () => {
      pending.current = null;
    };
  });

  // A field that goes away takes what was typed in it with it.
  useEffect(
    () => () => {
      onStatus?.("none");
    },
    [onStatus],
  );

  if (keyless) {
    return (
      <div class="set-stack">
        <p class="set-words">This provider takes no key.</p>
        <div class="set-acts">
          <Button
            disabled={testing}
            onClick={() => {
              void test(false);
            }}
          >
            Test address
          </Button>
        </div>
        {result}
      </div>
    );
  }

  function save() {
    if (busy || (unanswered && !typed)) return;
    void run(async () => {
      try {
        await inTurn(send);
      } catch (failed) {
        // Told under the field.
        if (!(failed instanceof NoAnswer)) throw failed;
      }
    });
  }

  function remove() {
    void run(async () => {
      const answer = await inTurn(() =>
        changeInTime<{ key_set: boolean }>("DELETE", path),
      );
      setConfirming(false);
      props.onChanged(answer.key_set);
    });
  }

  if (props.keySet && !replacing) {
    return (
      <div class="set-stack">
        <div class="set-secret">
          <p>
            <b>A key is stored.</b>
            <span>It is sealed on the hub and never shown again.</span>
          </p>
          {!confirming && (
            <div class="set-acts">
              <Button
                disabled={testing}
                onClick={() => {
                  void test(false);
                }}
              >
                Test key
              </Button>
              <Button
                onClick={() => {
                  setError(null);
                  setReplacing(true);
                }}
              >
                Replace key
              </Button>
              <Button
                onClick={() => {
                  setError(null);
                  setConfirming(true);
                }}
              >
                Remove key
              </Button>
            </div>
          )}
        </div>
        {confirming && (
          <div class="set-confirm" role="group" aria-labelledby={confirmId}>
            <p id={confirmId}>
              Remove the key? {stopsSentence(props.usedBy ?? ["triage"])}
            </p>
            <div class="set-acts">
              <Button disabled={busy} onClick={remove}>
                Remove
              </Button>
              <Button
                onClick={() => {
                  setConfirming(false);
                }}
              >
                Cancel
              </Button>
            </div>
          </div>
        )}
        {result}
        <ErrorAlert message={error} />
      </div>
    );
  }

  return (
    // No form of its own: it sits inside the page's form, so Enter is caught here.
    <div
      class="set-key"
      onKeyDown={(event) => {
        if (event.key === "Enter" && event.target instanceof HTMLInputElement) {
          event.preventDefault();
          save();
        }
      }}
    >
      <SecretField
        label="Key"
        inputRef={field}
        error={refusal}
        onEdit={() => {
          held.current = field.current;
          const now = (field.current?.value ?? "") !== "";
          noteTyped(now);
          // Emptied again, it is still the key that had no answer.
          if (!now && unanswered) onStatus?.("unanswered");
        }}
      />
      <div class="set-acts">
        <Button disabled={busy} onClick={save}>
          Save key
        </Button>
        {replacing ? (
          <Button onClick={giveUp}>Keep</Button>
        ) : (
          unanswered &&
          !props.preset.key_required && (
            <Button onClick={giveUp}>Go on without the key</Button>
          )
        )}
      </div>
      <ErrorAlert message={error} />
    </div>
  );
}

// What the form holds beside the two jobs.
type Shared = {
  about_setup: string;
  timeout_seconds: string;
  keep_request_bodies: boolean;
  digest_effort: Effort;
  digest_max_tokens: string;
};
type Form = Shared & { triage: JobValue; digest: JobValue };
// The fields the owner touched of which it is not known what the hub has.
type Unsure = {
  shared: (keyof Shared)[];
  triage: (keyof JobValue)[];
  digest: (keyof JobValue)[];
};

function jobValue(job: JobValue): JobValue {
  return {
    preset: job.preset,
    model: job.model,
    base_url: job.base_url,
    capability: job.capability,
    price: job.price,
  };
}

function sharedOf(settings: ModelSettings): Shared {
  return {
    about_setup: settings.about_setup,
    timeout_seconds: String(settings.timeout_seconds),
    keep_request_bodies: settings.keep_request_bodies,
    digest_effort: settings.digest_effort,
    digest_max_tokens: String(settings.digest_max_tokens),
  };
}

function keysOf(settings: ModelSettings): Record<string, boolean> {
  const keys: Record<string, boolean> = {};
  for (const job of [settings.digest, settings.triage]) {
    if (job.preset !== null) keys[job.preset] = job.key_set;
  }
  return keys;
}

const JOB_FIELDS = ["model", "base_url", "capability", "price"] as const;

function jobChanges(
  before: JobValue,
  after: JobValue,
  unsure: (keyof JobValue)[],
): Partial<JobValue> | null {
  const changed: Partial<JobValue> = {};
  if (after.preset !== before.preset || unsure.includes("preset")) {
    // The hub drops the rest of the job for a new preset; only what was typed
    // since, an address the preset needs, say, goes with it.
    changed.preset = after.preset;
    for (const field of JOB_FIELDS) {
      if (after[field] !== null)
        Object.assign(changed, { [field]: after[field] });
    }
    return changed;
  }
  for (const field of JOB_FIELDS) {
    if (
      unsure.includes(field) ||
      JSON.stringify(after[field]) !== JSON.stringify(before[field])
    ) {
      Object.assign(changed, { [field]: after[field] });
    }
  }
  return Object.keys(changed).length === 0 ? null : changed;
}

// A job kept on its provider and sent to another address. The hub keeps a key
// for that one address, so a key typed with the new address goes after it,
// whether or not one was stored before.
function addressMoved(
  saved: ModelSettings,
  form: Form,
  job: Job,
  unsure: Unsure,
): boolean {
  return (
    form[job].preset === saved[job].preset &&
    (unsure[job].includes("base_url") ||
      (form[job].base_url ?? "") !== (saved[job].base_url ?? ""))
  );
}

function addressMoves(
  saved: ModelSettings,
  form: Form,
  unsure: Unsure,
): boolean {
  return (
    addressMoved(saved, form, "triage", unsure) ||
    addressMoved(saved, form, "digest", unsure)
  );
}

function changesOf(
  saved: ModelSettings,
  form: Form,
  unsure: Unsure,
): Record<string, unknown> {
  const differs = (name: keyof Shared) =>
    form[name] !== sharedOf(saved)[name] || unsure.shared.includes(name);
  const body: Record<string, unknown> = {};
  for (const job of ["triage", "digest"] as const) {
    const changed = jobChanges(jobValue(saved[job]), form[job], unsure[job]);
    if (changed !== null) body[job] = changed;
  }
  if (differs("about_setup")) {
    body.about_setup = form.about_setup;
  }
  if (differs("timeout_seconds")) {
    // Empty goes as null, which the hub refuses by name.
    const text = form.timeout_seconds.trim();
    body.timeout_seconds = text === "" ? null : Number(text);
  }
  if (differs("keep_request_bodies")) {
    body.keep_request_bodies = form.keep_request_bodies;
  }
  if (differs("digest_effort")) {
    body.digest_effort = form.digest_effort;
  }
  if (differs("digest_max_tokens")) {
    // Empty goes as null, which the hub refuses by name.
    const text = form.digest_max_tokens.trim();
    body.digest_max_tokens = text === "" ? null : Number(text);
  }
  return body;
}

// Characters as the hub counts them, so that an emoji is one, not two.
function length(text: string): number {
  return Array.from(text).length;
}

function Notes(props: {
  value: string;
  error: string | undefined;
  onInput: (value: string) => void;
}) {
  const id = useId();
  return (
    <div class="field">
      <label for={id}>About my setup</label>
      <textarea
        id={id}
        class="input"
        rows={4}
        value={props.value}
        aria-invalid={props.error === undefined ? undefined : true}
        aria-describedby={
          props.error === undefined
            ? `${id}-count ${id}-hint`
            : `${id}-count ${id}-hint ${id}-error`
        }
        onInput={(event) => {
          props.onInput(event.currentTarget.value);
        }}
      />
      <p id={`${id}-count`} class="hint set-count">
        {length(props.value)} / {MAX_ABOUT_SETUP}
      </p>
      <p id={`${id}-hint`} class="hint">
        Sent to the provider with every request. Do not put secrets here.
      </p>
      <FieldError id={`${id}-error`} message={props.error} />
    </div>
  );
}

function CheckField(props: {
  label: string;
  hint: string;
  checked: boolean;
  error: string | undefined;
  onChange: (checked: boolean) => void;
}) {
  const id = useId();
  return (
    <div class="field">
      <label class="set-check">
        <input
          type="checkbox"
          checked={props.checked}
          aria-describedby={
            props.error === undefined ? `${id}-hint` : `${id}-hint ${id}-error`
          }
          onChange={(event) => {
            props.onChange(event.currentTarget.checked);
          }}
        />
        {props.label}
      </label>
      <p id={`${id}-hint`} class="hint">
        {props.hint}
      </p>
      <FieldError id={`${id}-error`} message={props.error} />
    </div>
  );
}

export function ModelProviders() {
  const [presets, setPresets] = useState<Preset[] | null>(null);
  const [saved, setSaved] = useState<ModelSettings | null>(null);
  const unsettled = unsettledIn(MODEL);
  const shared = useDraft<Shared>((name) => unsettled.has(name));
  const jobs = {
    triage: useDraft<JobValue>(() => unsettled.has("triage")),
    digest: useDraft<JobValue>(() => unsettled.has("digest")),
  };
  const unsure: Unsure = {
    shared: shared.unsure,
    triage: jobs.triage.unsure,
    digest: jobs.digest.unsure,
  };
  const [keys, setKeys] = useState<Record<string, boolean>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [done, setDone] = useState(false);
  // How often the form was put back. A typed key is only ever in its field, so
  // the fields are drawn anew to empty them.
  const [discards, setDiscards] = useState(0);
  const { busy, error, setError, run } = useAction();
  const triageKey = useRef<(() => Promise<boolean>) | null>(null);
  const digestKey = useRef<(() => Promise<boolean>) | null>(null);
  // Each job's key field as it stands: a typed key Save sends first, one on
  // its way, or one refused that is still not saved.
  const [triageKeyStatus, setTriageKeyStatus] = useState<KeyStatus>("none");
  const [digestKeyStatus, setDigestKeyStatus] = useState<KeyStatus>("none");
  const keySending =
    triageKeyStatus === "sending" || digestKeyStatus === "sending";
  const first = useRead(
    (signal) =>
      Promise.all([
        readWithin<{ presets: Preset[] }>(PRESETS, signal),
        readWithin<ModelSettings>(MODEL, signal),
      ]),
    ([listed, loaded]) => {
      setPresets(listed.presets);
      setSaved(loaded);
      setKeys(keysOf(loaded));
    },
    () => {
      const listed = kept<{ presets: Preset[] }>(PRESETS);
      const loaded = kept<ModelSettings>(MODEL);
      return listed === undefined || loaded === undefined
        ? undefined
        : ([listed, loaded] as [{ presets: Preset[] }, ModelSettings]);
    },
  );

  if (presets === null || saved === null) {
    return (
      <Section title="Triage">
        <Waiting
          words="Loading the settings."
          error={first.error}
          onRetry={first.again}
        />
      </Section>
    );
  }

  const stored = sharedOf(saved);
  const form: Form = {
    ...shared.over(stored),
    triage: jobs.triage.over(jobValue(saved.triage)),
    digest: jobs.digest.over(jobValue(saved.digest)),
  };

  function setJob(job: Job, next: JobValue) {
    if (saved === null) return;
    const kept = jobValue(saved[job]);
    // On another preset the job is the owner's whole, and none of the saved
    // one's fields stand in it.
    if (next.preset !== kept.preset) jobs[job].edit(next, {});
    // Back on the saved preset, its saved fields come back with it. The hub
    // may have started the job again, so they are then all to be sent.
    else if (next.preset !== form[job].preset) {
      if (unsettled.has(job)) jobs[job].edit(kept, {});
      else jobs[job].discard();
    } else jobs[job].edit(next, kept);
  }

  function setShared(change: Partial<Shared>) {
    shared.edit(change, stored);
  }

  async function save() {
    if (saved === null || presets === null) return;
    // A key on its way decides whether the rest goes; wait for it.
    if (keySending) return;
    setDone(false);
    // Its field is empty, so this Save would go on without it.
    if ([triageKeyStatus, digestKeyStatus].includes("unanswered")) {
      setError(KEY_UNSURE);
      return;
    }
    const missing = missingModels(presets, {
      triage: form.triage,
      digest: form.digest,
    });
    setErrors(missing);
    if (Object.keys(missing).length > 0) return;
    const body = changesOf(saved, form, unsure);
    // The hub forgets a key when its job moves to a new address, so a key typed
    // with the new address is sent after it, for that address.
    const moving = addressMoves(saved, form, unsure);
    await run(async () => {
      if (!moving && !(await savePendingKeys([triageKey, digestKey]))) {
        setError(KEY_NOT_SAVED);
        return;
      }
      try {
        const answer =
          Object.keys(body).length === 0
            ? saved
            : await changeInTime<ModelSettings>("PATCH", MODEL, body);
        setSaved(answer);
        shared.settle(form);
        jobs.triage.settle(form.triage);
        jobs.digest.settle(form.digest);
        setKeys((was) => ({ ...was, ...keysOf(answer) }));
        if (moving) {
          try {
            if (!(await savePendingKeys([triageKey, digestKey]))) {
              setError(KEY_NOT_SAVED);
              return;
            }
          } catch {
            setError(ONLY_KEY_UNSURE);
            return;
          }
        }
        // A key refused before and not typed again is given up by this Save:
        // its refusal stays under its field.
        setTriageKeyStatus((was) => (was === "refused" ? "none" : was));
        setDigestKeyStatus((was) => (was === "refused" ? "none" : was));
        setDone(true);
      } catch (refused) {
        if (refused instanceof ApiError && refused.fields !== undefined) {
          setErrors(refused.fields);
        }
        setError(messageOf(refused));
      }
    });
  }

  // The key goes with the saved preset: until a new one is saved, the key
  // shown would belong to another provider.
  function keyFor(job: Job) {
    if (saved === null || presets === null) return null;
    const chosen = form[job].preset;
    const preset = presets.find((p) => p.id === chosen);
    if (preset === undefined) return null;
    if (chosen !== saved[job].preset) {
      if (preset.auth === "none") return null;
      return (
        <p class="set-words">
          The key for {preset.name} can be set once this change is saved.
        </p>
      );
    }
    const triageShowsIt =
      job === "digest" &&
      form.triage.preset === chosen &&
      saved.triage.preset === chosen;
    if (triageShowsIt) return null;
    return (
      <KeyField
        key={`${preset.id} ${String(discards)}`}
        preset={preset}
        keySet={keys[preset.id] ?? false}
        model={
          form[job].model ??
          (job === "triage" ? preset.triage_model : preset.digest_model)
        }
        address={preset.auth === "none" ? form[job].base_url : undefined}
        pending={job === "triage" ? triageKey : digestKey}
        onStatus={job === "triage" ? setTriageKeyStatus : setDigestKeyStatus}
        usedBy={(["triage", "digest"] as const).filter(
          (j) => saved[j].preset === preset.id,
        )}
        onChanged={(keySet) => {
          setKeys((was) => ({ ...was, [preset.id]: keySet }));
        }}
      />
    );
  }

  const changed =
    Object.keys(changesOf(saved, form, unsure)).length > 0 ||
    triageKeyStatus !== "none" ||
    digestKeyStatus !== "none";
  return (
    <form class="set-sections" noValidate>
      <Section title="Triage">
        <div class="set-form">
          <JobFields
            job="triage"
            presets={presets}
            value={form.triage}
            errors={errors}
            onChange={(next) => {
              setJob("triage", next);
            }}
          />
          {keyFor("triage")}
          <KeyMoves job="triage" saved={saved} form={form} unsure={unsure} />
        </div>
      </Section>
      <Section title="Digest">
        <div class="set-form">
          <JobFields
            job="digest"
            presets={presets}
            value={form.digest}
            errors={errors}
            onChange={(next) => {
              setJob("digest", next);
            }}
          />
          {keyFor("digest")}
          <KeyMoves job="digest" saved={saved} form={form} unsure={unsure} />
          <div class="set-fields">
            <SelectField
              label="Effort"
              value={form.digest_effort}
              options={EFFORTS}
              hint="Only Anthropic uses this."
              error={errors.digest_effort}
              onChange={(effort) => {
                setShared({ digest_effort: effort as Effort });
              }}
            />
            <TextField
              label="Longest answer, in tokens"
              type="number"
              inputmode="numeric"
              min={512}
              max={8192}
              step={1}
              value={form.digest_max_tokens}
              hint="Default 2048. From 512 to 8192."
              error={errors.digest_max_tokens}
              onInput={(digest_max_tokens) => {
                setShared({ digest_max_tokens });
              }}
            />
          </div>
        </div>
      </Section>
      <Section title="Requests">
        <div class="set-form">
          <Notes
            value={form.about_setup}
            error={errors.about_setup}
            onInput={(about_setup) => {
              setShared({ about_setup });
            }}
          />
          <div class="set-fields">
            <TextField
              label="Request time-out, in seconds"
              type="number"
              inputmode="numeric"
              min={5}
              max={300}
              step={1}
              value={form.timeout_seconds}
              hint="Default 60. From 5 to 300."
              error={errors.timeout_seconds}
              onInput={(timeout_seconds) => {
                setShared({ timeout_seconds });
              }}
            />
          </div>
          <CheckField
            label="Keep request bodies"
            hint="Stores each request as it was sent, redacted, for checking. Nothing prunes them yet, so turn it off when done."
            checked={form.keep_request_bodies}
            error={errors.keep_request_bodies}
            onChange={(keep_request_bodies) => {
              setShared({ keep_request_bodies });
            }}
          />
        </div>
      </Section>
      <div class="set-foot">
        <ErrorAlert message={unlessSaved(error, changed)} />
        <OtherErrors
          errors={errors}
          shown={[
            ...shownFields("triage", presets, form.triage),
            ...shownFields("digest", presets, form.digest),
            "about_setup",
            "timeout_seconds",
            "keep_request_bodies",
            "digest_effort",
            "digest_max_tokens",
          ]}
        />
        <SaveBar
          changed={changed}
          busy={busy || keySending}
          saved={done}
          onSave={save}
          onDiscard={() => {
            shared.discard();
            jobs.triage.discard();
            jobs.digest.discard();
            setErrors({});
            setError(null);
            setDone(false);
            setDiscards((n) => n + 1);
          }}
        />
      </div>
    </form>
  );
}
