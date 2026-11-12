import type { ComponentChildren } from "preact";
import { useEffect, useId, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { CheckIcon } from "../icons";
import { RecoveryCodes } from "../recovery-codes";
import { Link } from "../router";
import {
  type JobValue,
  JobFields,
  KeyField,
  type ModelSettings,
  OtherErrors,
  type Preset,
  addressHint,
  needsAddress,
  shownFields,
  takesAddress,
} from "../settings/model";
import {
  type Preset as VolumePreset,
  type PreviewBody,
  type Privacy,
  PrivacyChoice,
  TITLES,
  type Volume,
  type VolumeBody,
  VolumeChoice,
  restartNote,
} from "../settings/volume";
import type { Pipeline } from "../settings/watching";
import { Bare } from "../shell";
import {
  Badge,
  Button,
  CopyButton,
  ErrorAlert,
  PASSWORDS_DIFFER,
  TextField,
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
  "Model provider",
  "Volume and privacy",
];

const LATER_STEPS = ["Home Assistant", "Notifications"];

function Steps({ now }: { now: number }) {
  const laterId = useId();
  return (
    <>
      <ol class="steps" aria-label="Steps">
        {STEPS.map((name, index) => {
          const n = index + 1;
          const state = n < now ? "done" : n === now ? "now" : "";
          return (
            <li
              key={name}
              class={state}
              aria-current={n === now ? "step" : undefined}
            >
              <span class="n" aria-hidden="true">
                {n < now ? <CheckIcon /> : String(n)}
              </span>
              <span>
                {name}
                {n < now && <span class="sr"> (done)</span>}
              </span>
            </li>
          );
        })}
      </ol>
      <p id={laterId} class="group-label steps-later-label">
        In a later version
      </p>
      <ul class="steps later" aria-labelledby={laterId}>
        {LATER_STEPS.map((name) => (
          <li key={name}>
            <span class="n" aria-hidden="true" />
            {name}
          </li>
        ))}
      </ul>
      <div class="progress" aria-hidden="true">
        {STEPS.map((name, index) => (
          <span key={name} class={index < now ? "on" : undefined} />
        ))}
      </div>
      <p class="progress-label">
        Step {String(now)} of {String(STEPS.length)}: {STEPS[now - 1]}
      </p>
    </>
  );
}

function SetupLayout(props: { now: number; children: ComponentChildren }) {
  useTitle("Set up");
  return (
    <Bare label="Setup">
      <main class="setup">
        <div class="intro">
          <h1>Set up Panoptes</h1>
          <p>
            About five minutes. Panoptes only reads what it watches, and sends
            nothing anywhere.
          </p>
          <Steps now={props.now} />
        </div>
        <div class="setup-card">{props.children}</div>
      </main>
    </Bare>
  );
}

function CardHead(props: { id: string; title: string; lead?: string }) {
  return (
    <header>
      <h2 id={props.id}>{props.title}</h2>
      {props.lead !== undefined && <p>{props.lead}</p>}
    </header>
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
    <form class="card" aria-labelledby={id} onSubmit={submit}>
      <CardHead
        id={id}
        title="Create your account"
        lead="This is the only account. You will add a second factor next."
      />
      <div class="content">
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
        <ErrorAlert message={error} />
      </div>
      <footer>
        <Button type="submit" primary disabled={busy}>
          Continue
        </Button>
      </footer>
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
    <form class="card" aria-labelledby={id} onSubmit={submit}>
      <CardHead
        id={id}
        title="Add a second factor"
        lead="Scan the code with an authenticator app, then enter the six digits it shows."
      />
      <div class="content two">
        <div class="qr">
          <img
            src={props.pending.qr}
            alt="QR code for your authenticator app"
            width="176"
            height="176"
          />
        </div>
        <div class="stack">
          <div class="field">
            <p class="label">Or enter this key by hand</p>
            <div class="secret">
              <code>{props.pending.secret}</code>
              <CopyButton text={props.pending.secret} label="Copy secret" />
            </div>
            {/* A link opens whatever its scheme names, so only an authenticator's is ever one. */}
            {props.pending.uri.startsWith("otpauth://") && (
              <a class="hint" href={props.pending.uri}>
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
        <span class="left">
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
    <section class="card" aria-labelledby={id}>
      <CardHead
        id={id}
        title="Save your recovery codes"
        lead="Each code signs you in once if you lose your authenticator. They are shown only now, so keep them somewhere safe."
      />
      <div class="content">
        <RecoveryCodes codes={props.codes} />
        <label class="check">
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

function reachability(docker: Docker) {
  if (docker.reachable === true) return <Badge tone="ok">Reachable</Badge>;
  if (docker.reachable === false) {
    return <Badge tone="ser">Not reachable</Badge>;
  }
  return <Badge tone="neu">Not checked yet</Badge>;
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
    <label class={props.checked ? "chosen" : undefined}>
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

function DockerHost(props: { resumed: boolean; onContinue: () => void }) {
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
    <section class="card" aria-labelledby={id}>
      <CardHead
        id={id}
        title="Confirm the Docker host"
        lead="Panoptes reads the Docker on the machine it runs on, with GET requests only."
      />
      <div class="content">
        {props.resumed && (
          <p class="notice">
            If you did not save your recovery codes, make new ones in{" "}
            <Link href="/settings/account">Account and security</Link>.
          </p>
        )}
        {docker === null && error === null && (
          <p role="status" class="muted">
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
            <div class="host">
              <span class="name">{docker.name}</span>
              {reachability(docker)}
              <div class="meta">
                <span>
                  <b>{String(docker.containers)}</b> containers
                </span>
                {docker.error !== null && (
                  <span class="problem">{docker.error}</span>
                )}
              </div>
            </div>
            <fieldset class="choice">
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
  const blocked =
    presets === null ||
    (preset !== undefined &&
      ((preset.key_required && keys[preset.id] !== true) ||
        (needsAddress(preset) && value.base_url === null)));

  function submit(event: Event) {
    event.preventDefault();
    if (blocked) return;
    setErrors({});
    // One choice serves both jobs, so the digest needs no step of its own.
    const job =
      value.base_url === null
        ? { preset: value.preset }
        : { preset: value.preset, base_url: value.base_url };
    void run(async () => {
      try {
        await api("PATCH", "/api/settings/model", { triage: job, digest: job });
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
    <form class="card" aria-labelledby={id} onSubmit={submit} noValidate>
      <CardHead
        id={id}
        title="Choose a model provider"
        lead="Panoptes sends what is left after its filters to this model to decide what matters. You can change it later in Settings."
      />
      <div class="content">
        {presets === null && loadError === null && (
          <p role="status" class="muted">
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
            {preset !== undefined && addressShown && (
              <div class="fields">
                <TextField
                  label="Address"
                  value={value.base_url ?? ""}
                  required={needsAddress(preset)}
                  placeholder={preset.base_url ?? undefined}
                  hint={needsAddress(preset) ? addressHint(preset) : undefined}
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
              ]}
            />
          </>
        )}
        <ErrorAlert message={loadError} />
        <ErrorAlert message={error} />
      </div>
      <footer>
        <span class="left">
          Without a model, hard rules still alert and every issue is listed.
        </span>
        <Button disabled={busy} onClick={props.onContinue}>
          Skip, run without a model
        </Button>
        <Button type="submit" primary disabled={busy || blocked}>
          Continue
        </Button>
      </footer>
    </form>
  );
}

function VolumeAndPrivacy(props: { onDone: () => void }) {
  const [volume, setVolume] = useState<Volume | null>(null);
  const [pipeline, setPipeline] = useState<Pipeline | null>(null);
  const [privacy, setPrivacy] = useState<Privacy | null>(null);
  const [preview, setPreview] = useState<PreviewBody | null>(null);
  const [previewError, setPreviewError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [chosen, setChosen] = useState<string | null>(null);
  const [privacySaved, setPrivacySaved] = useState<string | null>(null);
  const choosing = useAction();
  const protecting = useAction();
  const finishing = useAction();
  const id = useId();
  const volumeId = useId();
  const privacyId = useId();

  useEffect(() => {
    Promise.all([
      api<VolumeBody>("GET", "/api/settings/volume"),
      api<Pipeline>("GET", "/api/settings/pipeline"),
      api<ModelSettings>("GET", "/api/settings/model"),
    ]).then(
      ([v, p, m]) => {
        setVolume(v.preset);
        setPipeline(p);
        setPrivacy(m.privacy);
      },
      (failed: unknown) => {
        setLoadError(messageOf(failed));
      },
    );
    api<PreviewBody>("GET", "/api/settings/volume/preview").then(
      setPreview,
      (failed: unknown) => {
        setPreviewError(messageOf(failed));
      },
    );
  }, []);

  function choose(preset: VolumePreset) {
    if (choosing.busy || pipeline === null) return;
    const before = pipeline;
    setChosen(null);
    void choosing.run(async () => {
      const answer = await api<Pipeline & VolumeBody>(
        "PUT",
        "/api/settings/volume",
        { preset },
      );
      setPipeline(answer);
      setVolume(answer.preset);
      setChosen(`${TITLES[preset]} is set.${restartNote(before, answer)}`);
    });
  }

  function protect(level: Privacy) {
    if (protecting.busy) return;
    setPrivacySaved(null);
    void protecting.run(async () => {
      const answer = await api<ModelSettings>("PATCH", "/api/settings/model", {
        privacy: level,
      });
      setPrivacy(answer.privacy);
      setPrivacySaved(
        answer.privacy === "strict" ? "Strict is set." : "Standard is set.",
      );
    });
  }

  const loaded = volume !== null && pipeline !== null && privacy !== null;
  return (
    <section class="card" aria-labelledby={id}>
      <CardHead
        id={id}
        title="Choose volume and privacy"
        lead="How much is sent to the model, and what is hidden from it."
      />
      <div class="content">
        {!loaded && loadError === null && (
          <p role="status" class="muted">
            Loading the settings.
          </p>
        )}
        {loaded && (
          <>
            <section class="card-group" aria-labelledby={volumeId}>
              <h3 id={volumeId}>Volume</h3>
              <VolumeChoice
                value={volume}
                onChoose={choose}
                preview={preview}
                allowCustom={false}
              />
              {preview === null && previewError !== null && (
                <p class="muted">
                  The last 24 hours could not be estimated. {previewError}
                </p>
              )}
              <ErrorAlert message={choosing.error} />
              <p role="status" aria-live="polite" class="result notice ok">
                {chosen}
              </p>
            </section>
            <section class="card-group" aria-labelledby={privacyId}>
              <h3 id={privacyId}>Privacy</h3>
              <PrivacyChoice value={privacy} onChoose={protect} />
              <ErrorAlert message={protecting.error} />
              <p role="status" aria-live="polite" class="result notice ok">
                {privacySaved}
              </p>
            </section>
          </>
        )}
        <ErrorAlert message={loadError} />
        <ErrorAlert message={finishing.error} />
      </div>
      <footer>
        <Button
          primary
          disabled={finishing.busy}
          onClick={() => {
            void finishing.run(async () => {
              await api("POST", "/api/setup/finish");
              props.onDone();
            });
          }}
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
  | { kind: "docker" }
  | { kind: "model" }
  | { kind: "volume" };

const NOW: Record<Step["kind"], number> = {
  account: 1,
  "second-factor": 2,
  codes: 3,
  docker: 4,
  model: 5,
  volume: 6,
};

export function Wizard(props: { from: 1 | 4; onDone: () => void }) {
  const [step, setStep] = useState<Step>(
    props.from === 1 ? { kind: "account" } : { kind: "docker" },
  );
  let card;
  switch (step.kind) {
    case "account":
      card = (
        <Account
          onPending={(pending) => {
            setStep({ kind: "second-factor", pending });
          }}
        />
      );
      break;
    case "second-factor":
      card = (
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
      card = (
        <Codes
          codes={step.codes}
          onContinue={() => {
            setStep({ kind: "docker" });
          }}
        />
      );
      break;
    case "docker":
      // Opened from the start, the owner saw the codes a moment ago; opened
      // after a reload or a sign-in, they may never have saved them.
      card = (
        <DockerHost
          resumed={props.from === 4}
          onContinue={() => {
            setStep({ kind: "model" });
          }}
        />
      );
      break;
    case "model":
      card = (
        <ModelProvider
          onContinue={() => {
            setStep({ kind: "volume" });
          }}
        />
      );
      break;
    case "volume":
      card = <VolumeAndPrivacy onDone={props.onDone} />;
      break;
  }
  return <SetupLayout now={NOW[step.kind]}>{card}</SetupLayout>;
}
