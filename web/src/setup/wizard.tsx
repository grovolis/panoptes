import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { Gate, GateNote, Lockup } from "../brand";
import { CheckIcon } from "../icons";
import { RecoveryCodes } from "../recovery-codes";
import { ChannelForm, ChannelList, useChannels } from "../settings/channels";
import { HomeAssistantForm, type Source } from "../hosts/sources";
import {
  type JobValue,
  JobFields,
  KeyField,
  type ModelSettings,
  NO_DEFAULT_MODEL,
  OtherErrors,
  type Preset,
  addressHint,
  needsAddress,
  type KeyStatus,
  savePendingKeys,
  shownFields,
  takesAddress,
} from "../settings/model";
import {
  PrivacyChoice,
  StrictDoesNotHide,
  VolumeChoice,
  useVolumePrivacy,
} from "../settings/volume";
import {
  HowToSetUp,
  type Need,
  RestoreFile,
  StillNeedsSecret,
} from "./restore";
import { StepHead } from "./step-head";
import { Stopped, useStopped } from "../unsaved";
import { changeInTime } from "../settings/change";
import { TextField } from "../fields";
import {
  Button,
  CopyButton,
  ErrorAlert,
  type Kind,
  PASSWORDS_DIFFER,
  State,
  messageOf,
  useAction,
  useTitle,
} from "../ui";

type Pending = { secret: string; uri: string; qr: string };
type Opened = { recovery_codes: string[]; csrf: string };
type Docker = {
  configured: boolean;
  name: string | null;
  watching: boolean;
  reachable: boolean | null;
  containers: number;
  error: string | null;
};

const STEPS = [
  "Your account",
  "Second factor",
  "Recovery codes",
  "Docker host",
  "Home Assistant",
  "Privacy",
  "Model provider",
  "Volume",
  "Notifications",
];

const RESTORE_STEPS = [
  "Your account",
  "Second factor",
  "Recovery codes",
  "Restore",
  "Secrets",
];

// Until the owner chooses how to set up, neither branch's count is known.
const CHOOSING = [...STEPS.slice(0, 3), "How to set up"];

// The steps where the frame's pages are, in the bar's pill. Only the step now
// has the room for its name. The others give theirs to a pointer and a screen
// reader alone: there is nothing to do on them, so the keyboard does not stop.
function Steps({ names, now }: { names: string[]; now: number }) {
  return (
    <ol class="wiz-steps" aria-label="Steps">
      {names.map((name, index) => {
        const n = index + 1;
        const state = n < now ? "done" : n === now ? "now" : undefined;
        return (
          <li
            key={name}
            class={state}
            aria-current={n === now ? "step" : undefined}
            data-tip={n === now ? undefined : name}
          >
            <span class="wiz-n" aria-hidden="true">
              {n < now ? <CheckIcon /> : String(n)}
            </span>
            <span class={n === now ? undefined : "sr"}>
              {name}
              {n < now && <span class="sr"> (done)</span>}
            </span>
          </li>
        );
      })}
    </ol>
  );
}

// The same on a phone, whose bar has no room for the pill.
function Progress({ names, now }: { names: string[]; now: number }) {
  const total = names === CHOOSING ? "" : ` of ${String(names.length)}`;
  return (
    <>
      <div class="wiz-progress" aria-hidden="true">
        {names.map((name, index) => (
          <span key={name} class={index < now ? "on" : undefined} />
        ))}
      </div>
      <p class="wiz-now">
        Step {String(now)}
        {total}: {names[now - 1]}
      </p>
    </>
  );
}

function SetupLayout(props: {
  names: string[];
  now: number;
  children: ComponentChildren;
}) {
  useTitle("Set up");
  return (
    <div class="gate wiz">
      <header class="masthead">
        <Lockup />
        <Steps names={props.names} now={props.now} />
      </header>
      <main class="wiz-main">
        <div class="wiz-top">
          <h1>Set up Panoptes</h1>
          <p class="wiz-about">
            About five minutes. Panoptes only reads what it watches, and sends
            something only to the model and the channels you choose.
          </p>
          <Progress names={props.names} now={props.now} />
        </div>
        {props.children}
      </main>
    </div>
  );
}

function Account(props: { onPending: (pending: Pending) => void }) {
  const [setupCode, setSetupCode] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const { busy, error, setError, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    if (again !== password) {
      setError(PASSWORDS_DIFFER);
      return;
    }
    void run(async () => {
      const pending = await api<Pending>("POST", "/api/setup/account", {
        setup_code: setupCode,
        username,
        password,
      });
      props.onPending(pending);
    });
  }

  const id = useId();
  return (
    <form aria-labelledby={id} onSubmit={submit}>
      <h1 id={id}>Create the owner's account</h1>
      <p class="gate-lede">
        Step 1 of {String(STEPS.length)}. This is the only account, and the
        hub's settings are reached through it.
      </p>
      <GateNote message={error} />
      <TextField
        label="Setup code"
        value={setupCode}
        onInput={setSetupCode}
        autocomplete="off"
        hint="The hub prints it in its log when it starts. To read it, run docker compose logs panoptes."
        required
      />
      <TextField
        label="User name"
        value={username}
        onInput={setUsername}
        autocomplete="username"
        required
      />
      <TextField
        label="Password"
        type="password"
        value={password}
        onInput={setPassword}
        autocomplete="new-password"
        hint="12 to 256 characters. A few unrelated words make a good password."
        required
      />
      <TextField
        label="Repeat the password"
        type="password"
        value={again}
        onInput={setAgain}
        autocomplete="new-password"
        required
      />
      <Button type="submit" primary block disabled={busy}>
        Continue
      </Button>
    </form>
  );
}

function SecondFactor(props: {
  pending: Pending;
  onOpened: (codes: string[]) => void;
  onRestart: () => void;
}) {
  const [code, setCode] = useState("");
  const [lapsed, setLapsed] = useState(false);
  const { busy, error, setError, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    void run(async () => {
      try {
        const opened = await api<Opened>("POST", "/api/setup/second-factor", {
          code,
        });
        props.onOpened(opened.recovery_codes);
      } catch (refused) {
        // 410: the hub no longer holds this setup, so no code can finish it.
        setLapsed(refused instanceof ApiError && refused.status === 410);
        setCode("");
        setError(messageOf(refused));
      }
    });
  }

  const id = useId();
  return (
    <form class="panel wiz-step" aria-labelledby={id} onSubmit={submit}>
      <StepHead
        id={id}
        title="Add a second factor"
        lead="Scan the code with an authenticator app, then enter the six digits it shows."
      />
      <div class="wiz-body wiz-two">
        <div class="wiz-qr">
          <img
            src={props.pending.qr}
            alt="QR code for your authenticator app"
            width="176"
            height="176"
          />
        </div>
        <div class="wiz-stack">
          <div class="field">
            <p class="label">Or enter this key by hand</p>
            <div class="wiz-secret">
              <code>{props.pending.secret}</code>
              <CopyButton text={props.pending.secret} label="Copy secret" />
            </div>
            {/* A link opens whatever its scheme names, so only an authenticator's is ever one. */}
            {props.pending.uri.startsWith("otpauth://") && (
              <a class="gate-link" href={props.pending.uri}>
                Open in an authenticator app on this device
              </a>
            )}
          </div>
          <TextField
            label="Code from your authenticator"
            value={code}
            onInput={setCode}
            autocomplete="one-time-code"
            inputmode="numeric"
            code
            required
          />
          <ErrorAlert message={error} />
        </div>
      </div>
      <footer>
        <span class="wiz-aside">
          The account is created when this code is confirmed.
        </span>
        {lapsed ? (
          <Button primary onClick={props.onRestart}>
            Start again
          </Button>
        ) : (
          <Button type="submit" primary disabled={busy}>
            Confirm
          </Button>
        )}
      </footer>
    </form>
  );
}

function Codes(props: { codes: string[]; onContinue: () => void }) {
  const [saved, setSaved] = useState(false);
  const id = useId();
  return (
    <section class="panel wiz-step" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Save your recovery codes"
        lead="Each code signs you in once if you lose your authenticator. They are shown only now, so keep them somewhere safe."
      />
      <div class="wiz-body">
        <RecoveryCodes codes={props.codes} />
        <label class="gate-check">
          <input
            type="checkbox"
            checked={saved}
            onChange={(event) => {
              setSaved(event.currentTarget.checked);
            }}
          />
          I have saved these codes
        </label>
      </div>
      <footer>
        <Button primary disabled={!saved} onClick={props.onContinue}>
          Continue
        </Button>
      </footer>
    </section>
  );
}

// A host that does not answer is out of reach, which is said in red.
function reachability(docker: Docker) {
  const [kind, word]: [Kind, string] =
    docker.reachable === true
      ? ["ok", "Reachable"]
      : docker.reachable === false
        ? ["serious", "Not reachable"]
        : ["quiet", "Not checked yet"];
  return <State kind={kind}>{word}</State>;
}

function Choice(props: {
  title: string;
  detail: string;
  checked: boolean;
  disabled: boolean;
  onChoose: () => void;
}) {
  const id = useId();
  return (
    <label class={props.checked ? "picked" : undefined}>
      <input
        type="radio"
        name="watch"
        checked={props.checked}
        aria-labelledby={`${id}-title`}
        aria-describedby={`${id}-detail`}
        aria-disabled={props.disabled ? "true" : undefined}
        onClick={(event) => {
          // Kept focusable while busy, so a second choice waits its turn.
          if (props.disabled) event.preventDefault();
        }}
        onChange={() => {
          if (!props.disabled) props.onChoose();
        }}
      />
      <span>
        <b id={`${id}-title`}>{props.title}</b>
        <small id={`${id}-detail`}>{props.detail}</small>
      </span>
    </label>
  );
}

function DockerHost(props: { onContinue: () => void }) {
  const [docker, setDocker] = useState<Docker | null>(null);
  const { busy, error, run } = useAction();
  const id = useId();

  function load() {
    return run(async () => {
      setDocker(await api<Docker>("GET", "/api/setup/docker"));
    });
  }
  // Once, when the step opens.
  useEffect(() => {
    void load();
  }, []);

  function watch(watching: boolean) {
    void run(async () => {
      setDocker(
        await api<Docker>("POST", "/api/setup/docker", { watch: watching }),
      );
    });
  }

  return (
    <section class="panel wiz-step" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Confirm the Docker host"
        lead="Panoptes reads the Docker on the machine it runs on, with GET requests only."
      />
      <div class="wiz-body">
        {docker === null && error === null && (
          <p role="status" class="gate-wait">
            Checking the Docker host.
          </p>
        )}
        {docker?.configured === false && (
          <p>
            There is no local Docker host to watch. To watch one, set{" "}
            <code>PANOPTES_DOCKER_HOST</code> and restart the hub. You can
            finish the setup without it.
          </p>
        )}
        {docker?.configured === true && (
          <>
            <div class="well wiz-host">
              <b>{docker.name}</b>
              {reachability(docker)}
              <p>
                <span>
                  <b>{String(docker.containers)}</b> containers
                </span>
                {docker.error !== null && (
                  <span class="wiz-problem">{docker.error}</span>
                )}
              </p>
            </div>
            <fieldset class="set-choice">
              <legend class="sr">Whether to watch this Docker host</legend>
              <Choice
                title="Watch this Docker host"
                detail="Every container's logs and health, read on each run."
                checked={docker.watching}
                disabled={busy}
                onChoose={() => {
                  watch(true);
                }}
              />
              <Choice
                title="Don't watch it"
                detail="Panoptes leaves it alone."
                checked={!docker.watching}
                disabled={busy}
                onChoose={() => {
                  watch(false);
                }}
              />
            </fieldset>
          </>
        )}
        <ErrorAlert message={error} />
      </div>
      <footer>
        <Button
          disabled={busy}
          onClick={() => {
            void load();
          }}
        >
          Check again
        </Button>
        <Button primary onClick={props.onContinue}>
          Continue
        </Button>
      </footer>
    </section>
  );
}

function HomeAssistant(props: { onContinue: () => void }) {
  const [added, setAdded] = useState<Source | null>(null);
  const [loaded, setLoaded] = useState(false);
  const skipping = useAction();
  const id = useId();

  function skip() {
    void skipping.run(async () => {
      await api("POST", "/api/setup/home-assistant/skip");
      props.onContinue();
    });
  }

  // A reload after adding it must not offer to add it again.
  useEffect(() => {
    let live = true;
    api<{ sources: Source[] }>("GET", "/api/sources").then(
      (body) => {
        if (!live) return;
        setAdded(body.sources.find((s) => s.kind === "home_assistant") ?? null);
        setLoaded(true);
      },
      () => {
        // The form still works: the hub refuses a second Home Assistant.
        if (live) setLoaded(true);
      },
    );
    return () => {
      live = false;
    };
  }, []);

  return (
    <section class="panel wiz-step" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Add Home Assistant"
        lead="Panoptes can read the logs and health of Home Assistant beside Docker, and notice when it is updated. This is optional, and you can add it later on the Hosts page."
      />
      <div class="wiz-body">
        {!loaded && (
          <p role="status" class="gate-wait">
            Checking for Home Assistant.
          </p>
        )}
        {loaded && added !== null && (
          <p role="status" class="gate-said">
            <State kind="ok">{`${added.name} is added.`}</State>
          </p>
        )}
        {loaded && added === null && (
          <HomeAssistantForm
            add={(body) =>
              api<Source>("POST", "/api/setup/home-assistant", body)
            }
            onAdded={setAdded}
          />
        )}
        <ErrorAlert message={skipping.error} />
      </div>
      <footer>
        <span class="wiz-aside">
          Panoptes only reads Home Assistant, and keeps its token sealed.
        </span>
        {added === null ? (
          <Button disabled={skipping.busy} onClick={skip}>
            Skip for now
          </Button>
        ) : (
          <Button primary onClick={props.onContinue}>
            Continue
          </Button>
        )}
      </footer>
    </section>
  );
}

const NO_JOB: JobValue = {
  preset: null,
  model: null,
  base_url: null,
  capability: null,
  price: null,
};

function ModelProvider(props: { onContinue: () => void }) {
  const [presets, setPresets] = useState<Preset[] | null>(null);
  const [value, setValue] = useState<JobValue>(NO_JOB);
  const [keys, setKeys] = useState<Record<string, boolean>>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [loadError, setLoadError] = useState<string | null>(null);
  const { busy, error, setError, run } = useAction();
  const id = useId();
  const stopped = useStopped();
  const pendingKey = useRef<(() => Promise<boolean>) | null>(null);
  // A key typed and not yet saved lets the step go on: Continue saves it
  // first. One refused, its field empty again, does not.
  const [keyStatus, setKeyStatus] = useState<KeyStatus>("none");

  useEffect(() => {
    Promise.all([
      api<{ presets: Preset[] }>("GET", "/api/settings/presets"),
      api<ModelSettings>("GET", "/api/settings/model"),
    ]).then(
      ([listed, saved]) => {
        setPresets(listed.presets);
        setValue({
          ...NO_JOB,
          preset: saved.triage.preset,
          model: saved.triage.model,
          base_url: saved.triage.base_url,
        });
        // The hub says whether a key is set only for the presets in use.
        const known: Record<string, boolean> = {};
        for (const job of [saved.digest, saved.triage]) {
          if (job.preset !== null) known[job.preset] = job.key_set;
        }
        setKeys(known);
      },
      (failed: unknown) => {
        setLoadError(messageOf(failed));
      },
    );
  }, []);

  const preset = presets?.find((p) => p.id === value.preset);
  // A preset with no model of its own needs one named, or the hub would run
  // without the model.
  const modelShown = preset !== undefined && preset.triage_model === null;
  // A key on its way decides whether the step can go on; wait for it. A key's
  // own save or removal may be what stopped the page, and this step did not ask it.
  const blocked =
    stopped ||
    presets === null ||
    keyStatus === "sending" ||
    (preset !== undefined &&
      ((preset.key_required &&
        keys[preset.id] !== true &&
        keyStatus !== "typed") ||
        (needsAddress(preset) && value.base_url === null) ||
        (modelShown && value.model === null)));

  function submit(event: Event) {
    event.preventDefault();
    if (blocked) return;
    setErrors({});
    // One choice serves both jobs, so the digest needs no step of its own.
    const job: Partial<JobValue> = { preset: value.preset };
    if (value.base_url !== null) job.base_url = value.base_url;
    const triage = modelShown ? { ...job, model: value.model } : job;
    const digest = modelShown && preset.digest_model === null ? triage : job;
    void run(async () => {
      if (!(await savePendingKeys([pendingKey]))) return;
      try {
        await changeInTime("PATCH", "/api/settings/model", { triage, digest });
        props.onContinue();
      } catch (refused) {
        if (refused instanceof ApiError && refused.fields !== undefined) {
          setErrors(refused.fields);
        }
        setError(messageOf(refused));
      }
    });
  }

  const addressShown = preset !== undefined && takesAddress(preset);
  return (
    <form
      class="panel wiz-step"
      aria-labelledby={id}
      onSubmit={submit}
      noValidate
    >
      <StepHead
        id={id}
        title="Choose a model provider"
        lead="Panoptes sends what is left after its filters to this model to decide what matters. You can change it later in Settings."
      />
      <div class="wiz-body">
        {presets === null && loadError === null && (
          <p role="status" class="gate-wait">
            Loading the providers.
          </p>
        )}
        {presets !== null && (
          <>
            <JobFields
              job="triage"
              presets={presets}
              value={value}
              errors={errors}
              compact
              onChange={setValue}
            />
            {modelShown && (
              <div class="fields">
                <TextField
                  label="Model"
                  value={value.model ?? ""}
                  required
                  hint={NO_DEFAULT_MODEL}
                  error={errors["triage.model"] ?? errors["digest.model"]}
                  onInput={(text) => {
                    setValue({
                      ...value,
                      model: text.trim() === "" ? null : text,
                    });
                  }}
                />
              </div>
            )}
            {preset !== undefined && addressShown && (
              <div class="fields">
                <TextField
                  label="Address"
                  value={value.base_url ?? ""}
                  required={needsAddress(preset)}
                  placeholder={preset.base_url ?? undefined}
                  hint={addressHint(preset)}
                  error={errors["triage.base_url"] ?? errors["digest.base_url"]}
                  onInput={(text) => {
                    setValue({
                      ...value,
                      base_url: text.trim() === "" ? null : text,
                    });
                  }}
                />
              </div>
            )}
            {preset !== undefined && (
              <KeyField
                key={preset.id}
                preset={preset}
                keySet={keys[preset.id] ?? false}
                pending={pendingKey}
                onStatus={setKeyStatus}
                address={takesAddress(preset) ? value.base_url : null}
                model={value.model ?? preset.triage_model}
                usedBy={["triage", "digest"]}
                onChanged={(keySet) => {
                  setKeys((was) => ({ ...was, [preset.id]: keySet }));
                }}
              />
            )}
            <OtherErrors
              errors={errors}
              shown={[
                ...shownFields("triage", presets, value, true),
                "triage.base_url",
                "digest.base_url",
                ...(modelShown ? ["triage.model", "digest.model"] : []),
              ]}
            />
          </>
        )}
        <ErrorAlert message={loadError} />
        <ErrorAlert message={error} />
        <Stopped />
      </div>
      <footer>
        <span class="wiz-aside">
          Without a model, hard rules still alert and every issue is listed.
        </span>
        <Button disabled={busy || stopped} onClick={props.onContinue}>
          Skip, run without a model
        </Button>
        <Button type="submit" primary disabled={busy || blocked}>
          Continue
        </Button>
      </footer>
    </form>
  );
}

// What the first read costs, said before it is made: what it finds goes to
// the model at once, within the month's cap when there is one.
export function firstReadSpend(cap: string | null): string {
  const within =
    cap === null
      ? "No monthly cap on spending is set; you can set one in Settings, Spending."
      : "It is held to the monthly cap on spending of $" + cap + ".";
  return (
    "When Panoptes first reads your hosts, what it finds is sent to the model at once, so that the first look can say what needs you. " +
    within
  );
}

// Before the model step, since what a pass finds goes to the model as soon as
// one is saved: Strict chosen after that could not recall what was sent.
function Privacy(props: { onContinue: () => void }) {
  const v = useVolumePrivacy();
  const { privacy } = v;
  const id = useId();
  const stopped = useStopped();

  return (
    <section class="panel wiz-step" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Choose privacy"
        lead="What is hidden from the model, chosen before anything is sent to it."
      />
      <div class="wiz-body">
        {privacy === null && v.loadError === null && (
          <p role="status" class="gate-wait">
            Loading the settings.
          </p>
        )}
        {privacy !== null && (
          <>
            {v.cap !== undefined && (
              <p class="gate-note">{firstReadSpend(v.cap)}</p>
            )}
            <PrivacyChoice value={privacy} onChoose={v.protect} />
            <ErrorAlert message={v.protecting.error} />
            <p role="status" aria-live="polite" class="gate-result">
              {v.privacySaved}
            </p>
            <StrictDoesNotHide />
          </>
        )}
        <ErrorAlert message={v.loadError} />
        <Stopped />
      </div>
      <footer>
        <Button
          primary
          disabled={v.protecting.busy || stopped}
          onClick={props.onContinue}
        >
          Continue
        </Button>
      </footer>
    </section>
  );
}

function Volume(props: { onContinue: () => void }) {
  const v = useVolumePrivacy();
  const { volume, preview } = v;
  const id = useId();
  const stopped = useStopped();

  return (
    <section class="panel wiz-step" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Choose volume"
        lead="How much is sent to the model."
      />
      <div class="wiz-body">
        {volume === null && v.loadError === null && (
          <p role="status" class="gate-wait">
            Loading the settings.
          </p>
        )}
        {volume !== null && (
          <>
            <section class="wiz-group">
              {volume === "custom" && (
                <p class="gate-warn">
                  You have custom values; choosing a preset replaces them.
                </p>
              )}
              <VolumeChoice
                value={volume}
                onChoose={v.choose}
                preview={preview}
                allowCustom={false}
              />
              {preview === null && v.previewError !== null && (
                <p class="gate-wait">
                  The last 24 hours could not be estimated. {v.previewError}
                </p>
              )}
              <ErrorAlert message={v.choosing.error} />
              <p role="status" aria-live="polite" class="gate-result">
                {v.chosen}
              </p>
            </section>
          </>
        )}
        <ErrorAlert message={v.loadError} />
        <Stopped />
      </div>
      <footer>
        <Button
          primary
          disabled={v.choosing.busy || stopped}
          onClick={props.onContinue}
        >
          Continue
        </Button>
      </footer>
    </section>
  );
}

function NotificationChannels(props: { onDone: () => void }) {
  const channels = useChannels();
  const finishing = useAction();
  // Changes in flight, so that Finish setup does not leave before one lands.
  const [saving, setSaving] = useState(0);
  const id = useId();

  function tracked<Args extends unknown[], Result>(
    change: (...args: Args) => Promise<Result>,
  ): (...args: Args) => Promise<Result> {
    return async (...args) => {
      setSaving((n) => n + 1);
      try {
        return await change(...args);
      } finally {
        setSaving((n) => n - 1);
      }
    };
  }

  function finish() {
    void finishing.run(async () => {
      await api("POST", "/api/setup/finish");
      props.onDone();
    });
  }

  const loaded = !channels.loading && channels.error === null;
  const none = loaded && channels.channels.length === 0;
  return (
    <section class="panel wiz-step" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Add a notification channel"
        lead="Panoptes sends alerts, the daily digest and system notices to the channels you add here. You can add more in Settings. The first message for each host is its first look: what was already wrong when Panoptes started watching it."
      />
      <div class="wiz-body">
        {channels.loading && (
          <p role="status" class="gate-wait">
            Loading the channels.
          </p>
        )}
        <ErrorAlert message={channels.error} />
        {loaded && (
          <>
            <ChannelList
              channels={channels.channels}
              onTest={channels.test}
              onRemove={tracked(channels.remove)}
              onReplace={tracked(channels.replaceAddress)}
              onAssign={tracked(channels.update)}
            />
            <ChannelForm
              add={tracked(channels.add)}
              defaults={{ alerts: true, digest: true, notices: true }}
              onSaved={() => {
                // The hook's add has already put it in the list.
              }}
            />
          </>
        )}
        <ErrorAlert message={finishing.error} />
      </div>
      <footer>
        {none && (
          <span class="wiz-aside">
            Without a channel nothing is sent. Issues are still listed here.
          </span>
        )}
        {none && (
          <Button disabled={finishing.busy || saving > 0} onClick={finish}>
            Skip for now
          </Button>
        )}
        <Button
          primary
          disabled={finishing.busy || saving > 0}
          onClick={finish}
        >
          Finish setup
        </Button>
      </footer>
    </section>
  );
}

type Step =
  | { kind: "account" }
  | { kind: "second-factor"; pending: Pending }
  | { kind: "codes"; codes: string[] }
  | { kind: "choice" }
  | { kind: "restore" }
  | { kind: "secrets"; needs: Need[] | null; notice: string | null }
  | { kind: "docker" }
  | { kind: "home-assistant" }
  | { kind: "privacy" }
  | { kind: "model" }
  | { kind: "volume" }
  | { kind: "notifications" };

const NOW: Record<Step["kind"], [string[], number]> = {
  account: [STEPS, 1],
  "second-factor": [STEPS, 2],
  codes: [STEPS, 3],
  choice: [CHOOSING, 4],
  restore: [RESTORE_STEPS, 4],
  secrets: [RESTORE_STEPS, 5],
  docker: [STEPS, 4],
  "home-assistant": [STEPS, 5],
  privacy: [STEPS, 6],
  model: [STEPS, 7],
  volume: [STEPS, 8],
  notifications: [STEPS, 9],
};

export function Wizard(props: { from: 1 | 4; onDone: () => void }) {
  const [step, setStep] = useState<Step>(
    // Resumed after a reload or a sign-in, the owner may have been on either
    // branch, so they choose again; a restore already written leads on to its
    // secrets from there.
    props.from === 1 ? { kind: "account" } : { kind: "choice" },
  );
  let body;
  switch (step.kind) {
    case "account":
      body = (
        <Account
          onPending={(pending) => {
            setStep({ kind: "second-factor", pending });
          }}
        />
      );
      break;
    case "second-factor":
      body = (
        <SecondFactor
          pending={step.pending}
          onOpened={(codes) => {
            setStep({ kind: "codes", codes });
          }}
          onRestart={() => {
            setStep({ kind: "account" });
          }}
        />
      );
      break;
    case "codes":
      body = (
        <Codes
          codes={step.codes}
          onContinue={() => {
            setStep({ kind: "choice" });
          }}
        />
      );
      break;
    case "choice":
      // Opened from the start, the owner saw the codes a moment ago; opened
      // after a reload or a sign-in, they may never have saved them.
      body = (
        <HowToSetUp
          resumed={props.from === 4}
          onScratch={() => {
            setStep({ kind: "docker" });
          }}
          onRestore={() => {
            setStep({ kind: "restore" });
          }}
        />
      );
      break;
    case "restore":
      body = (
        <RestoreFile
          onBack={() => {
            setStep({ kind: "choice" });
          }}
          onRestored={(needs) => {
            setStep({ kind: "secrets", needs, notice: null });
          }}
          onAlreadyRestored={(notice) => {
            setStep({ kind: "secrets", needs: null, notice });
          }}
        />
      );
      break;
    case "secrets":
      body = (
        <StillNeedsSecret
          needs={step.needs}
          notice={step.notice}
          onDone={props.onDone}
          onBack={
            step.notice === null
              ? undefined
              : () => {
                  setStep({ kind: "choice" });
                }
          }
        />
      );
      break;
    case "docker":
      body = (
        <DockerHost
          onContinue={() => {
            setStep({ kind: "home-assistant" });
          }}
        />
      );
      break;
    case "home-assistant":
      body = (
        <HomeAssistant
          onContinue={() => {
            setStep({ kind: "privacy" });
          }}
        />
      );
      break;
    case "privacy":
      body = (
        <Privacy
          onContinue={() => {
            setStep({ kind: "model" });
          }}
        />
      );
      break;
    case "model":
      body = (
        <ModelProvider
          onContinue={() => {
            setStep({ kind: "volume" });
          }}
        />
      );
      break;
    case "volume":
      body = (
        <Volume
          onContinue={() => {
            setStep({ kind: "notifications" });
          }}
        />
      );
      break;
    case "notifications":
      body = <NotificationChannels onDone={props.onDone} />;
      break;
  }
  // The first step is the owner's first sight of the hub, so it opens like
  // sign-in; the steps that follow carry the list of what is left.
  if (step.kind === "account") {
    return (
      <Gate title="Set up" firstStart>
        {body}
      </Gate>
    );
  }
  const [names, now] = NOW[step.kind];
  return (
    <SetupLayout names={names} now={now}>
      {body}
    </SetupLayout>
  );
}
