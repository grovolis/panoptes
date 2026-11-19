import type { ComponentChildren } from "preact";
import { useRef, useState } from "preact/hooks";

import { api } from "../api";
import {
  ConfirmBox,
  Leftover,
  RowButton,
  refusedFields,
  whole,
} from "../settings/channels";
import { Button, CopyButton, ErrorAlert, TextField, useAction } from "../ui";
import { HostFrame, NetworkBox, NetworkField, type RowContext } from "./frame";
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

  async function pin(id: number, found: string): Promise<Source> {
    const pinned = await api<Source>("POST", `${hostPath(id)}/pin`, {
      fingerprint: found,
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
      <pre class="snippet" tabIndex={0} aria-label="Compose snippet">
        {props.text}
      </pre>
      <div class="actions">
        <CopyButton text={props.text} label="Copy the snippet" />
      </div>
    </>
  );
}

const ADDRESS_HINT =
  "The host's name or IP address as this machine reaches it, such as nas.example.org or 192.0.2.10, without a port.";

// Step 2, and the check of a changed certificate: the hub reads the agent's
// certificate without sending the token, and pins it only once the owner
// says that its fingerprint is the one the agent printed.
function PairSteps(props: {
  hosts: Hosts;
  id: number;
  name: string;
  port: number | null;
  address?: string;
  confirmLabel: string;
  onPinned: (source: Source) => void;
  onCancel: () => void;
}) {
  const [address, setAddress] = useState(props.address ?? "");
  const [found, setFound] = useState<string | null>(null);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { busy, error, run } = useAction();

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
      props.onPinned(await props.hosts.pin(props.id, found));
    });
  }

  const where =
    props.port === null
      ? address.trim()
      : `${address.trim()}:${String(props.port)}`;
  return (
    <form
      class="pair"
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
        <div class="pair-found">
          <p>The agent at {where} shows this fingerprint:</p>
          <code class="fingerprint">{found}</code>
          <p class="hint">
            Compare it with the fingerprint the agent writes in its log when it
            starts, which <code>docker compose logs panoptes-agent</code> on the
            host shows. Go on only if the two are the same.
          </p>
        </div>
      )}
      <ErrorAlert message={error} />
      <Leftover errors={errors} shown={["address"]} />
      <div class="actions">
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
}) {
  const [step, setStep] = useState<Step>({ at: "name" });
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
      <div class="body stack narrow-form">
        <p class="hint">Step 2 of 2</p>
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
    <form
      // The snippet's lines are long, so its step takes the panel's width.
      class={step.at === "name" ? "body stack narrow-form" : "body stack"}
      aria-label="Add host"
      noValidate
      onSubmit={submit}
    >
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
          <div class="actions">
            <Button type="submit" primary disabled={busy}>
              Add host
            </Button>
          </div>
        </>
      ) : (
        <>
          <p class="hint">Step 1 of 2</p>
          <p>
            Save this as <code>compose.yaml</code> on {step.name} and start it
            with <code>docker compose up -d</code>. It holds the host's token,
            so keep it to yourself. Until the host is paired, its row can show
            it again.
          </p>
          <Snippet text={step.text} />
          <div class="actions">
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

export function HostRow(props: {
  source: Source;
  context: RowContext;
  hosts: Hosts;
  onChange: (
    id: number,
    changes: { enabled?: boolean; network?: string | null },
  ) => Promise<Source>;
  onNetwork: (name: string) => void;
  onRemove: (id: number) => Promise<void>;
  onRevoked: (name: string, told: boolean) => void;
}) {
  const { source } = props;
  const host = source.host ?? null;
  const isWaiting = host === null || host.state === "waiting";
  const [expanded, setExpanded] = useState(false);
  const [open, setOpen] = useState<Open>(null);
  // Held only while it is shown, since the token is inside it.
  const [snippet, setSnippet] = useState<string | null>(null);
  // Bumped whenever the row opens or closes, so that a snippet answering for
  // a view that has gone is dropped rather than kept out of sight.
  const shown = useRef(0);
  const acting = useAction();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const triggers = {
    snippet: useRef<HTMLButtonElement>(null),
    pair: useRef<HTMLButtonElement>(null),
    network: useRef<HTMLButtonElement>(null),
    remove: useRef<HTMLButtonElement>(null),
    revoke: useRef<HTMLButtonElement>(null),
  };
  const changed = source.error === AGENT_CERT_CHANGED;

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

  // A waiting host opens at its next step, pairing; closing the row drops
  // whatever it showed, the snippet included.
  function expand() {
    if (expanded) {
      shown.current += 1;
      setOpen(null);
      setSnippet(null);
      acting.setError(null);
      setExpanded(false);
      return;
    }
    setExpanded(true);
    if (isWaiting) toggle("pair");
  }

  function turn(enabled: boolean) {
    if (acting.busy) return;
    void acting.run(async () => {
      await props.onChange(source.id, { enabled });
    });
  }

  // The row may move under another network, so the page says it is saved.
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

  const details: [string, ComponentChildren][] = [];
  if (isWaiting) {
    if (host !== null && host.port !== null) {
      details.push(["Port", String(host.port)]);
    }
  } else {
    if (host.address !== null) {
      details.push([
        "Address",
        host.port === null
          ? host.address
          : `${host.address}, port ${String(host.port)}`,
      ]);
    }
    if (host.fingerprint !== null) {
      details.push([
        "Fingerprint",
        <code class="fingerprint">{host.fingerprint}</code>,
      ]);
    }
    if (host.docker_api !== null) {
      details.push(["Docker", `API ${host.docker_api}`]);
    }
  }

  const networkButton = (
    <RowButton
      label={`Change network of ${source.name}`}
      expanded={open === "network"}
      buttonRef={triggers.network}
      onClick={() => {
        toggle("network");
      }}
    >
      Change network
    </RowButton>
  );

  return (
    <HostFrame
      source={source}
      context={props.context}
      open={expanded}
      waiting={isWaiting}
      toggleRef={toggleRef}
      onToggle={expand}
      details={details}
      actions={
        isWaiting ? (
          <>
            <RowButton
              label={`Show the snippet again for ${source.name}`}
              expanded={open === "snippet"}
              buttonRef={triggers.snippet}
              onClick={() => {
                toggle("snippet");
              }}
            >
              Show the snippet again
            </RowButton>
            <RowButton
              label={`Continue ${source.name}`}
              expanded={open === "pair"}
              buttonRef={triggers.pair}
              onClick={() => {
                toggle("pair");
              }}
            >
              Continue
            </RowButton>
            {networkButton}
            <RowButton
              label={`Remove ${source.name}`}
              expanded={open === "remove"}
              buttonRef={triggers.remove}
              onClick={() => {
                toggle("remove");
              }}
            >
              Remove
            </RowButton>
            <p>
              Start the agent on the host with its snippet, then continue with
              the host's address.
            </p>
          </>
        ) : (
          <>
            <RowButton
              label={`Check the fingerprint again for ${source.name}`}
              primary={changed}
              expanded={open === "pair"}
              buttonRef={triggers.pair}
              onClick={() => {
                toggle("pair");
              }}
            >
              Check the fingerprint again
            </RowButton>
            {networkButton}
            <RowButton
              label={`${source.enabled ? "Turn off" : "Turn on"} ${source.name}`}
              disabled={acting.busy}
              onClick={() => {
                turn(!source.enabled);
              }}
            >
              {source.enabled ? "Turn off" : "Turn on"}
            </RowButton>
            <RowButton
              label={`Revoke ${source.name}`}
              expanded={open === "revoke"}
              buttonRef={triggers.revoke}
              onClick={() => {
                toggle("revoke");
              }}
            >
              Revoke
            </RowButton>
            <p>
              Revoking removes the host with its streams and issues, and tells
              its agent to refuse this hub.
            </p>
          </>
        )
      }
    >
      {(open === null || open === "snippet") && (
        <ErrorAlert message={acting.error} />
      )}
      {open === "snippet" && snippet !== null && (
        <ConfirmBox title={`Snippet for ${source.name}`} onCancel={close}>
          <Snippet text={snippet} />
          <div class="actions">
            <Button quiet onClick={close}>
              Hide the snippet
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "pair" && (
        <ConfirmBox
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
            confirmLabel={isWaiting ? "It matches, add" : "It matches, pin it"}
            onPinned={() => {
              close();
            }}
            onCancel={close}
          />
        </ConfirmBox>
      )}
      {open === "network" && (
        <NetworkBox
          name={source.name}
          network={source.network}
          known={props.context.networks}
          onSave={saveNetwork}
          onCancel={close}
        />
      )}
      {open === "remove" && (
        <ConfirmBox title={`Remove ${source.name}?`} onCancel={close}>
          <p>
            Its token is deleted, so an agent started with its snippet can no
            longer be paired with this hub.
          </p>
          <ErrorAlert message={acting.error} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={remove}>
              Remove the host
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "revoke" && (
        <ConfirmBox title={`Revoke ${source.name}?`} onCancel={close}>
          <p>
            The hub forgets the host's token and tells its agent to refuse it
            from now on. The host is removed with its streams and every issue
            found in them. To watch it again, add it again.
          </p>
          <ErrorAlert message={acting.error} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={revoke}>
              Revoke the host
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
    </HostFrame>
  );
}
