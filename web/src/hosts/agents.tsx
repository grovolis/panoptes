import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { passkeysWork } from "../auth/webauthn";
import {
  Leftover,
  SecretField,
  refusedFields,
  take,
  whole,
} from "../settings/channels";
import { FactorField, takeFactor } from "../settings/factor";
import { TextField } from "../fields";
import { Button, CopyButton, ErrorAlert, useAction } from "../ui";
import { ActButton, Box, NetworkBox, NetworkField } from "./frame";
import { type HostContext, HostPane } from "./host-pane";
import type { Source } from "./sources";

export const HOST_KIND = "docker_agent";
const AGENT_PORT = "7267";

// The hub's own sentence for a host whose agent shows another certificate.
export const AGENT_CERT_CHANGED =
  "The agent's certificate has changed. Check the fingerprint again on the Hosts page.";
export const AGENT_NOT_TOLD =
  "The agent did not answer. Stop its container on the host, or it keeps the old token.";

const HOSTS = "/api/sources/hosts";

function hostPath(id: number): string {
  return `${HOSTS}/${String(id)}`;
}

export type NewHost = {
  name: string;
  port: number | string;
  network?: string;
};

// What the page's list of sources lets this hook change, so that the hosts
// join and leave the one list.
type SourceList = {
  put: (source: Source) => void;
  drop: (id: number) => void;
  reload: () => Promise<void>;
};

export function useHosts(list: SourceList) {
  async function add(body: NewHost): Promise<{ id: number; snippet: string }> {
    const created = await api<{ id: number; snippet: string }>(
      "POST",
      HOSTS,
      body,
    );
    // Saved as waiting for pairing, which the list shows from then on.
    await list.reload();
    return created;
  }

  async function snippet(id: number): Promise<string> {
    const body = await api<{ snippet: string }>(
      "GET",
      `${hostPath(id)}/snippet`,
    );
    return body.snippet;
  }

  async function fingerprint(id: number, address: string): Promise<string> {
    const body = await api<{ fingerprint: string }>(
      "POST",
      `${hostPath(id)}/fingerprint`,
      { address },
    );
    return body.fingerprint;
  }

  async function pin(
    id: number,
    found: string,
    confirmed: object = {},
  ): Promise<Source> {
    const pinned = await api<Source>("POST", `${hostPath(id)}/pin`, {
      fingerprint: found,
      ...confirmed,
    });
    list.put(pinned);
    return pinned;
  }

  async function revoke(id: number): Promise<boolean> {
    const body = await api<{ agent_told: boolean }>(
      "POST",
      `${hostPath(id)}/revoke`,
    );
    list.drop(id);
    return body.agent_told;
  }

  return { add, snippet, fingerprint, pin, revoke };
}

export type Hosts = ReturnType<typeof useHosts>;

// The token is inside the text, so the text is held only while it is shown.
function Snippet(props: { text: string }) {
  return (
    <>
      <pre class="hs-snippet" tabIndex={0} aria-label="Compose snippet">
        {props.text}
      </pre>
      <div class="hs-acts">
        <CopyButton text={props.text} label="Copy the snippet" />
      </div>
    </>
  );
}

const ADDRESS_HINT =
  "The host's name or IP address as this machine reaches it, such as nas.example.org or 192.0.2.10, without a port.";

type Session = {
  via: "password" | "passkey" | "proxy" | null;
  passkey: boolean;
};

// Step 2, and the check of a changed certificate: the hub reads the agent's
// certificate without sending the token, and pins it only once the owner
// says that its fingerprint is the one the agent printed.
function PairSteps(props: {
  hosts: Hosts;
  id: number;
  name: string;
  port: number | null;
  address?: string;
  // The address a paired host is pinned at, which a move away from is
  // confirmed, since the pin sends the host's token to the new one.
  pairedAt?: string | null;
  confirmLabel: string;
  onPinned: (source: Source) => void;
  onCancel: () => void;
}) {
  const [address, setAddress] = useState(props.address ?? "");
  const [found, setFound] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { busy, error, run } = useAction();
  const password = useRef<HTMLInputElement>(null);
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);
  const [session, setSession] = useState<Session | null>(null);
  const moving =
    found !== null &&
    props.pairedAt != null &&
    address.trim().toLowerCase() !== props.pairedAt;

  // How this session confirms, asked only when a move needs it.
  useEffect(() => {
    if (!moving || session !== null) return;
    void api<Session>("GET", "/api/auth/state").then(setSession, () => {
      setSession({ via: null, passkey: false });
    });
  }, [moving, session]);

  function read(event?: Event) {
    event?.preventDefault();
    if (busy) return;
    setErrors({});
    setFound(null);
    const typed = address.trim();
    void run(async () => {
      try {
        setFound(await props.hosts.fingerprint(props.id, typed));
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
    });
  }

  function pin() {
    if (busy || found === null) return;
    void run(async () => {
      let confirmed: object = {};
      if (moving) {
        const typed =
          session?.via === "proxy" ? {} : { password: take(password) };
        const factor = await takeFactor(code, withPasskey);
        if (factor === null) return;
        confirmed = { ...typed, ...factor };
      }
      props.onPinned(await props.hosts.pin(props.id, found, confirmed));
    });
  }

  const where =
    props.port === null
      ? address.trim()
      : `${address.trim()}:${String(props.port)}`;
  return (
    <form
      class="hs-form"
      aria-label={`Pair ${props.name}`}
      noValidate
      onSubmit={read}
    >
      <TextField
        label="Host address"
        value={address}
        placeholder="nas.example.org"
        hint={ADDRESS_HINT}
        error={errors.address}
        onInput={(text) => {
          setFound(null);
          setAddress(text);
        }}
      />
      {found !== null && (
        <div class="hs-found">
          <p>The agent at {where} shows this fingerprint:</p>
          <code class="hs-print">{found}</code>
          <p class="hs-note">
            Compare it with the fingerprint the agent writes in its log when it
            starts, which <code>docker compose logs panoptes-agent</code> on the
            host shows. Go on only if the two are the same.
          </p>
        </div>
      )}
      {moving && (
        <div class="hs-form">
          <p class="hs-said warn">
            This host is paired at {props.pairedAt}. Moving it sends its token
            to the agent at {address.trim()}, so confirm that it is you.
          </p>
          {session?.via !== "proxy" && (
            <SecretField
              label="Password"
              inputRef={password}
              autocomplete="current-password"
              required
            />
          )}
          <FactorField
            inputRef={code}
            withPasskey={withPasskey}
            canPasskey={(session?.passkey ?? false) && passkeysWork()}
            action={props.confirmLabel}
            onSwitch={() => {
              setWithPasskey(!withPasskey);
            }}
          />
        </div>
      )}
      <ErrorAlert message={error} />
      <Leftover errors={errors} shown={["address"]} />
      <div class="hs-acts">
        {found === null ? (
          <Button type="submit" primary disabled={busy}>
            Read the fingerprint
          </Button>
        ) : (
          <Button primary disabled={busy} onClick={pin}>
            {props.confirmLabel}
          </Button>
        )}
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

type Step =
  | { at: "name" }
  | { at: "snippet"; id: number; name: string; port: number; text: string }
  | { at: "pair"; id: number; name: string; port: number };

export function AddHostForm(props: {
  hosts: Hosts;
  onAdded: (source: Source) => void;
  onLeftWaiting: (name: string) => void;
  // The Hosts page asks for a network; a caller that does not leaves it out.
  network?: boolean;
  networks?: string[];
  // Told the name of the host that would be left waiting were the form closed
  // now, and null while there is none.
  onWaiting?: (name: string | null) => void;
}) {
  const [step, setStep] = useState<Step>({ at: "name" });
  const waitingName = step.at === "name" ? null : step.name;
  useEffect(() => {
    props.onWaiting?.(waitingName);
  }, [waitingName]);
  const [name, setName] = useState("");
  const [port, setPort] = useState(AGENT_PORT);
  const [network, setNetwork] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { busy, error, run } = useAction();

  function restart() {
    setStep({ at: "name" });
    setName("");
    setPort(AGENT_PORT);
    setNetwork("");
    setErrors({});
  }

  function submit(event: Event) {
    event.preventDefault();
    if (busy || step.at !== "name") return;
    setErrors({});
    const label = props.network === true ? network.trim() : "";
    const body: NewHost = {
      name: name.trim(),
      port: whole(port),
      ...(label === "" ? {} : { network: label }),
    };
    void run(async () => {
      let created: { id: number; snippet: string };
      try {
        created = await props.hosts.add(body);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setStep({
        at: "snippet",
        id: created.id,
        name: body.name,
        port: typeof body.port === "number" ? body.port : Number(AGENT_PORT),
        text: created.snippet,
      });
    });
  }

  function leave(left: string) {
    restart();
    props.onLeftWaiting(left);
  }

  if (step.at === "pair") {
    return (
      <div class="hs-form">
        <p class="hs-step">Step 2 of 2</p>
        <p>
          Where the hub reaches {step.name}. It reads the agent's certificate
          without sending the token, and shows its fingerprint.
        </p>
        <PairSteps
          hosts={props.hosts}
          id={step.id}
          name={step.name}
          port={step.port}
          confirmLabel="It matches, add"
          onPinned={(source) => {
            restart();
            props.onAdded(source);
          }}
          onCancel={() => {
            leave(step.name);
          }}
        />
      </div>
    );
  }

  return (
    <form class="hs-form" aria-label="Add host" noValidate onSubmit={submit}>
      {step.at === "name" ? (
        <>
          <p>
            Watch the Docker of another machine through a small agent that runs
            on it. Panoptes only reads it.
          </p>
          <TextField
            label="Host name"
            value={name}
            placeholder="nas"
            hint="How the host is listed, as docker · name."
            error={errors.name}
            onInput={setName}
          />
          <TextField
            label="Port"
            value={port}
            inputmode="numeric"
            hint="The port the agent listens on, on the host. 7267 unless another service uses it."
            error={errors.port}
            onInput={setPort}
          />
          {props.network === true && (
            <NetworkField
              value={network}
              known={props.networks ?? []}
              error={errors.network}
              onInput={setNetwork}
            />
          )}
          <ErrorAlert message={error} />
          <Leftover errors={errors} shown={["name", "port", "network"]} />
          <div class="hs-acts">
            <Button type="submit" primary disabled={busy}>
              Add host
            </Button>
          </div>
        </>
      ) : (
        <>
          <p class="hs-step">Step 1 of 2</p>
          <p>
            Save this as <code>compose.yaml</code> on {step.name} and start it
            with <code>docker compose up -d</code>. It holds the host's token,
            so keep it to yourself. Until the host is paired, its pane can show
            it again.
          </p>
          <Snippet text={step.text} />
          <div class="hs-acts">
            <Button
              primary
              onClick={() => {
                // The snippet goes with this step.
                setStep({
                  at: "pair",
                  id: step.id,
                  name: step.name,
                  port: step.port,
                });
              }}
            >
              Next
            </Button>
            <Button
              quiet
              onClick={() => {
                leave(step.name);
              }}
            >
              Cancel
            </Button>
          </div>
        </>
      )}
    </form>
  );
}

type Open = "snippet" | "pair" | "network" | "remove" | "revoke" | null;

// A Docker host read through its agent, as the chosen host. One waiting for
// pairing offers its snippet and the next step, a paired one its fingerprint
// and revoking.
export function AgentHost(props: {
  source: Source;
  context: HostContext;
  hosts: Hosts;
  onChange: (
    id: number,
    changes: { enabled?: boolean; network?: string | null },
  ) => Promise<Source>;
  onNetwork: (name: string) => void;
  onRemove: (id: number) => Promise<void>;
  onRevoked: (name: string, told: boolean) => void;
}) {
  const { source, context } = props;
  const host = source.host ?? null;
  const isWaiting = host === null || host.state === "waiting";
  const [open, setOpen] = useState<Open>(null);
  // Held only while it is shown, since the token is inside it.
  const [snippet, setSnippet] = useState<string | null>(null);
  // Bumped whenever a box opens or closes, so that a snippet answering for a
  // view that has gone is dropped rather than kept out of sight.
  const shown = useRef(0);
  const acting = useAction();
  const triggers = {
    snippet: useRef<HTMLButtonElement>(null),
    pair: useRef<HTMLButtonElement>(null),
    network: useRef<HTMLButtonElement>(null),
    remove: useRef<HTMLButtonElement>(null),
    revoke: useRef<HTMLButtonElement>(null),
  };
  const changed = source.error === AGENT_CERT_CHANGED;

  // Choosing another host drops whatever this one showed, the snippet too.
  useEffect(
    () => () => {
      shown.current += 1;
    },
    [],
  );

  function toggle(which: Exclude<Open, null>) {
    if (open === which) {
      close();
      return;
    }
    shown.current += 1;
    setSnippet(null);
    acting.setError(null);
    setOpen(which);
    if (which === "snippet") {
      const asked = shown.current;
      void acting.run(async () => {
        const text = await props.hosts.snippet(source.id);
        if (shown.current === asked) setSnippet(text);
      });
    }
  }

  function close() {
    const was = open;
    shown.current += 1;
    setOpen(null);
    setSnippet(null);
    acting.setError(null);
    if (was !== null) triggers[was].current?.focus();
  }

  function turn(enabled: boolean) {
    if (acting.busy) return;
    void acting.run(async () => {
      await props.onChange(source.id, { enabled });
    });
  }

  // The host may move under another network, so the page says it is saved.
  async function saveNetwork(network: string | null) {
    await props.onChange(source.id, { network });
    close();
    props.onNetwork(source.name);
  }

  function remove() {
    if (acting.busy) return;
    void acting.run(async () => {
      await props.onRemove(source.id);
    });
  }

  function revoke() {
    if (acting.busy) return;
    void acting.run(async () => {
      const told = await props.hosts.revoke(source.id);
      props.onRevoked(source.name, told);
    });
  }

  let conn: ComponentChildren;
  if (isWaiting) {
    conn = (
      <p>
        {host?.port == null
          ? "Waiting for pairing. Start the agent on the host with its snippet, then continue with the host's address."
          : `Waiting for pairing, on port ${String(host.port)}. Start the agent on the host with its snippet, then continue with the host's address.`}
      </p>
    );
  } else {
    conn = (
      <>
        <dl class="hs-kv">
          <dt>Address</dt>
          <dd class="mono">{host.address ?? "Not known"}</dd>
          {host.port !== null && (
            <>
              <dt>Port</dt>
              <dd class="mono">{String(host.port)}</dd>
            </>
          )}
          {host.fingerprint !== null && (
            <>
              <dt>Fingerprint</dt>
              <dd>
                <code class="hs-print">{host.fingerprint}</code>
              </dd>
            </>
          )}
          {host.docker_api !== null && (
            <>
              <dt>Docker API</dt>
              <dd>{host.docker_api}</dd>
            </>
          )}
        </dl>
        <p class="hs-note">The agent can only relay logs and health.</p>
      </>
    );
  }

  return (
    <HostPane
      source={source}
      context={context}
      waiting={isWaiting}
      acts={
        <>
          {isWaiting && (
            <ActButton
              label={`Continue pairing ${source.name}`}
              primary
              expanded={open === "pair"}
              buttonRef={triggers.pair}
              onClick={() => {
                toggle("pair");
              }}
            >
              Continue pairing
            </ActButton>
          )}
          <ActButton
            label={`Move ${source.name} to another network`}
            expanded={open === "network"}
            buttonRef={triggers.network}
            onClick={() => {
              toggle("network");
            }}
          >
            Move to another network
          </ActButton>
          {!isWaiting && (
            <ActButton
              label={
                source.enabled
                  ? `Stop watching ${source.name}`
                  : `Watch ${source.name} again`
              }
              disabled={acting.busy}
              onClick={() => {
                turn(!source.enabled);
              }}
            >
              {source.enabled ? "Stop watching" : "Watch again"}
            </ActButton>
          )}
        </>
      }
      boxes={
        <>
          {(open === null || open === "snippet") && (
            <ErrorAlert message={acting.error} />
          )}
          {open === "pair" && (
            <Box
              title={
                isWaiting
                  ? `Pair ${source.name}`
                  : `Check the fingerprint of ${source.name}`
              }
              onCancel={close}
            >
              <PairSteps
                hosts={props.hosts}
                id={source.id}
                name={source.name}
                port={host?.port ?? null}
                address={host?.address ?? ""}
                pairedAt={isWaiting ? null : host.address}
                confirmLabel={
                  isWaiting ? "It matches, add" : "It matches, pin it"
                }
                onPinned={() => {
                  close();
                }}
                onCancel={close}
              />
            </Box>
          )}
          {open === "network" && (
            <NetworkBox
              name={source.name}
              network={source.network}
              known={context.networks}
              onSave={saveNetwork}
              onCancel={close}
            />
          )}
        </>
      }
      connTitle="Agent"
      conn={conn}
      connActs={
        isWaiting ? (
          <>
            <ActButton
              label={`Show the snippet again for ${source.name}`}
              expanded={open === "snippet"}
              buttonRef={triggers.snippet}
              onClick={() => {
                toggle("snippet");
              }}
            >
              Show the snippet again
            </ActButton>
            <ActButton
              label={`Remove ${source.name}`}
              expanded={open === "remove"}
              buttonRef={triggers.remove}
              onClick={() => {
                toggle("remove");
              }}
            >
              Remove
            </ActButton>
          </>
        ) : (
          <>
            <ActButton
              label={`Check the fingerprint again for ${source.name}`}
              primary={changed}
              expanded={open === "pair"}
              buttonRef={triggers.pair}
              onClick={() => {
                toggle("pair");
              }}
            >
              Check the fingerprint again
            </ActButton>
            <ActButton
              label={`Revoke ${source.name}`}
              expanded={open === "revoke"}
              buttonRef={triggers.revoke}
              onClick={() => {
                toggle("revoke");
              }}
            >
              Revoke
            </ActButton>
          </>
        )
      }
      connBoxes={
        <>
          {open === "snippet" && snippet !== null && (
            <Box title={`Snippet for ${source.name}`} onCancel={close}>
              <Snippet text={snippet} />
              <div class="hs-acts">
                <Button quiet onClick={close}>
                  Hide the snippet
                </Button>
              </div>
            </Box>
          )}
          {open === "remove" && (
            <Box title={`Remove ${source.name}?`} onCancel={close}>
              <p>
                Its token is deleted, so an agent started with its snippet can
                no longer be paired with this hub.
              </p>
              <ErrorAlert message={acting.error} />
              <div class="hs-acts">
                <Button primary disabled={acting.busy} onClick={remove}>
                  Remove the host
                </Button>
                <Button quiet onClick={close}>
                  Cancel
                </Button>
              </div>
            </Box>
          )}
          {open === "revoke" && (
            <Box title={`Revoke ${source.name}?`} onCancel={close}>
              <p>
                The hub forgets the host's token and tells its agent to refuse
                it from now on. The host is removed with its streams and every
                issue found in them. To watch it again, add it again.
              </p>
              <ErrorAlert message={acting.error} />
              <div class="hs-acts">
                <Button primary disabled={acting.busy} onClick={revoke}>
                  Revoke the host
                </Button>
                <Button quiet onClick={close}>
                  Cancel
                </Button>
              </div>
            </Box>
          )}
        </>
      }
    />
  );
}
