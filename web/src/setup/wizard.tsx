import { useEffect, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { RecoveryCodes } from "../recovery-codes";
import {
  Button,
  CopyButton,
  ErrorAlert,
  PASSWORDS_DIFFER,
  TextField,
  messageOf,
  useAction,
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

const LATER_STEPS = [
  "Home Assistant",
  "Model provider",
  "Volume and privacy",
  "Notifications",
];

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

  return (
    <section>
      <h2>1. Your account</h2>
      <form onSubmit={submit}>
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
        <div class="actions">
          <Button type="submit" primary disabled={busy}>
            Continue
          </Button>
        </div>
      </form>
    </section>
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

  return (
    <section>
      <h2>2. Second factor</h2>
      <p>
        Scan this code with an authenticator app, or type in the secret below
        it.
      </p>
      <div class="qr">
        <img
          src={props.pending.qr}
          alt="QR code for your authenticator app"
          width="224"
          height="224"
        />
      </div>
      <p>The secret, if you cannot scan the code:</p>
      <p>
        <code class="block">{props.pending.secret}</code>
      </p>
      <div class="actions">
        <CopyButton text={props.pending.secret} label="Copy secret" />
      </div>
      {/* A link opens whatever its scheme names, so only an authenticator's is ever one. */}
      {props.pending.uri.startsWith("otpauth://") && (
        <p>
          <a href={props.pending.uri}>
            Open in an authenticator app on this device
          </a>
        </p>
      )}
      <form onSubmit={submit}>
        <TextField
          label="Code from your authenticator"
          value={code}
          onInput={setCode}
          autocomplete="one-time-code"
          inputmode="numeric"
          required
        />
        <ErrorAlert message={error} />
        <div class="actions">
          {lapsed ? (
            <Button primary onClick={props.onRestart}>
              Start again
            </Button>
          ) : (
            <Button type="submit" primary disabled={busy}>
              Confirm
            </Button>
          )}
        </div>
      </form>
    </section>
  );
}

function Codes(props: { codes: string[]; onContinue: () => void }) {
  const [saved, setSaved] = useState(false);
  return (
    <section>
      <h2>3. Recovery codes</h2>
      <p>
        Each code signs you in once, if you lose your authenticator. They are
        shown only now, so keep them somewhere safe.
      </p>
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
      <div class="actions">
        <Button primary disabled={!saved} onClick={props.onContinue}>
          Continue
        </Button>
      </div>
    </section>
  );
}

function reachability(docker: Docker): string {
  if (docker.reachable === true) return "Reachable";
  if (docker.reachable === false) return "Not reachable";
  return "Not checked yet";
}

function DockerHost() {
  const [docker, setDocker] = useState<Docker | null>(null);
  const { busy, error, run } = useAction();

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
    <section>
      <h2>4. Docker host</h2>
      {docker === null && error === null && <p>Checking the Docker host.</p>}
      {docker?.configured === false && (
        <p>
          There is no local Docker host to watch. To watch one, set{" "}
          <code>PANOPTES_DOCKER_HOST</code> and restart the hub. You can finish
          the setup without it.
        </p>
      )}
      {docker?.configured === true && (
        <>
          <dl>
            <dt>Name</dt>
            <dd>{docker.name}</dd>
            <dt>Status</dt>
            <dd>{reachability(docker)}</dd>
            {docker.error !== null && (
              <>
                <dt>Problem</dt>
                <dd>{docker.error}</dd>
              </>
            )}
            <dt>Containers</dt>
            <dd>{String(docker.containers)}</dd>
            <dt>Watched</dt>
            <dd>{docker.watching ? "Yes" : "No"}</dd>
          </dl>
          <div class="actions">
            <Button
              primary={!docker.watching}
              disabled={busy}
              onClick={() => {
                watch(true);
              }}
            >
              Watch this Docker host
            </Button>
            <Button
              disabled={busy}
              onClick={() => {
                watch(false);
              }}
            >
              Don't watch it
            </Button>
            <Button
              disabled={busy}
              onClick={() => {
                void load();
              }}
            >
              Check again
            </Button>
          </div>
        </>
      )}
      <ErrorAlert message={error} />
      {docker === null && error !== null && (
        <div class="actions">
          <Button
            onClick={() => {
              void load();
            }}
          >
            Check again
          </Button>
        </div>
      )}
    </section>
  );
}

function Finish(props: { onDone: () => void }) {
  const { busy, error, run } = useAction();
  return (
    <>
      <section>
        <h2>Later steps</h2>
        <p>These arrive with later versions. Nothing here needs doing now.</p>
        <ul class="later">
          {LATER_STEPS.map((step) => (
            <li key={step}>
              <span>{step}</span>
              <span class="tag">Coming in a later version</span>
            </li>
          ))}
        </ul>
      </section>
      <ErrorAlert message={error} />
      <div class="actions">
        <Button
          primary
          disabled={busy}
          onClick={() => {
            void run(async () => {
              await api("POST", "/api/setup/finish");
              props.onDone();
            });
          }}
        >
          Finish
        </Button>
      </div>
    </>
  );
}

type Step =
  | { kind: "account" }
  | { kind: "second-factor"; pending: Pending }
  | { kind: "codes"; codes: string[] }
  | { kind: "docker" };

export function Wizard(props: { from: 1 | 4; onDone: () => void }) {
  const [step, setStep] = useState<Step>(
    props.from === 1 ? { kind: "account" } : { kind: "docker" },
  );
  switch (step.kind) {
    case "account":
      return (
        <Account
          onPending={(pending) => {
            setStep({ kind: "second-factor", pending });
          }}
        />
      );
    case "second-factor":
      return (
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
    case "codes":
      return (
        <Codes
          codes={step.codes}
          onContinue={() => {
            setStep({ kind: "docker" });
          }}
        />
      );
    case "docker":
      return (
        <>
          <DockerHost />
          <Finish onDone={props.onDone} />
        </>
      );
  }
}
