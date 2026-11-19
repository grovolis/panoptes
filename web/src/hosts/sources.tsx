import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { hostGroups, lanesById, useLanes } from "../dashboard/hosts";
import { LaneKey, Ticks } from "../dashboard/lanes";
import { count, midnight, plural } from "../format";
import {
  Button,
  ErrorAlert,
  PageHead,
  Panel,
  TextField,
  messageOf,
  State,
  useAction,
} from "../ui";
import {
  ConfirmBox,
  Leftover,
  RowButton,
  SecretField,
  refusedFields,
  take,
} from "../settings/channels";
import {
  AGENT_NOT_TOLD,
  AddHostForm,
  HOST_KIND,
  HostRow,
  useHosts,
} from "./agents";
import {
  HostFrame,
  knownNetworks,
  NetworkBox,
  NetworkField,
  type RowContext,
} from "./frame";

export type Source = {
  id: number;
  kind: string;
  name: string;
  network: string | null;
  enabled: boolean;
  // Home Assistant only: the address, and whether a token is stored. The
  // token itself is never sent.
  url: string | null;
  token_set: boolean | null;
  state: string;
  error: string | null;
  learning_until_ms: number;
  // A Docker host only: where its agent is and who it is, never its token.
  host?: HostDetails | null;
};

export type HostDetails = {
  state: "waiting" | "paired";
  address: string | null;
  port: number | null;
  fingerprint: string | null;
  docker_api: string | null;
};

export type NewHomeAssistant = {
  name?: string;
  url: string;
  token: string;
  network?: string;
};

export type Outcome = {
  outcome: "passed" | "failed";
  part: string | null;
  sentence: string | null;
};

type Changes = {
  name?: string;
  enabled?: boolean;
  url?: string;
  token?: string;
  network?: string | null;
};

const SOURCES = "/api/sources";
const HOME_ASSISTANT = `${SOURCES}/home-assistant`;
const HOME_ASSISTANT_KIND = "home_assistant";
// Every lane on the page is read for the most hours a lane shows; the
// stylesheet hides the oldest cells on narrower screens.
const LANE_HOURS = 72;

function sourcePath(id: number): string {
  return `${SOURCES}/${String(id)}`;
}

export function useSourceList() {
  const [sources, setSources] = useState<Source[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  async function reload(): Promise<void> {
    try {
      const read = await api<{ sources: Source[] }>("GET", SOURCES);
      setSources(read.sources);
    } catch {
      // What changed stands; the list is read again on the next visit.
    }
  }

  function put(source: Source) {
    setSources((list) => {
      const found = list ?? [];
      return found.some((s) => s.id === source.id)
        ? found.map((s) => (s.id === source.id ? source : s))
        : [...found, source];
    });
  }

  function drop(id: number) {
    setSources((list) => (list ?? []).filter((s) => s.id !== id));
  }

  useEffect(() => {
    let live = true;
    api<{ sources: Source[] }>("GET", SOURCES).then(
      (body) => {
        if (live) setSources(body.sources);
      },
      (failed: unknown) => {
        if (live) setError(messageOf(failed));
      },
    );
    return () => {
      live = false;
    };
  }, []);

  async function add(body: NewHomeAssistant): Promise<Source> {
    const created = await api<Source>("POST", HOME_ASSISTANT, body);
    setSources((list) => [
      ...(list ?? []).filter((s) => s.id !== created.id),
      created,
    ]);
    return created;
  }

  async function change(id: number, changes: Changes): Promise<Source> {
    const changed = await api<Source>("PATCH", sourcePath(id), changes);
    setSources((list) =>
      (list ?? []).map((s) => (s.id === changed.id ? changed : s)),
    );
    return changed;
  }

  async function replaceToken(id: number, token: string): Promise<void> {
    await api("PUT", `${sourcePath(id)}/token`, { token });
    setSources((list) =>
      (list ?? []).map((s) => (s.id === id ? { ...s, token_set: true } : s)),
    );
    // The state and error were about the token just replaced.
    await reload();
  }

  async function remove(id: number): Promise<void> {
    await api("DELETE", sourcePath(id));
    drop(id);
  }

  function test(id: number): Promise<Outcome> {
    return api<Outcome>("POST", `${sourcePath(id)}/test`);
  }

  return {
    sources,
    error,
    add,
    change,
    replaceToken,
    remove,
    test,
    put,
    drop,
    reload,
  };
}

export function TestResult(props: { outcome: Outcome | null }) {
  const { outcome } = props;
  let text: string | null = null;
  let tone = "result notice";
  if (outcome?.outcome === "passed") {
    text =
      "The connection works. Panoptes read Home Assistant's configuration and the newest entry of its core log.";
    tone = "result notice ok";
  } else if (outcome?.outcome === "failed") {
    text =
      outcome.sentence === null
        ? "The test did not pass."
        : `The test did not pass. ${outcome.sentence}`;
  }
  return (
    <p role="status" aria-live="polite" class={tone}>
      {text}
    </p>
  );
}

const ADDRESS_HINT =
  "The address of Home Assistant as this machine reaches it, such as http://homeassistant.local:8123.";
const TOKEN_HINT =
  "A long-lived access token from an administrator's profile in Home Assistant. It is kept sealed and never shown again.";
const FORM_FIELDS = ["name", "url", "token", "network"];

// The token is typed into an uncontrolled field. A test reads it and leaves
// it, so that Add need not be typed again; sending it for good empties it.
export function HomeAssistantForm(props: {
  // The caller's own add, so that the wizard and this page each reach the
  // route that is theirs.
  add: (body: NewHomeAssistant) => Promise<Source>;
  onAdded: (source: Source) => void;
  // The Hosts page asks for a network; the setup wizard does not.
  network?: boolean;
  networks?: string[];
}) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [network, setNetwork] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const token = useRef<HTMLInputElement>(null);
  const testing = useAction();
  const adding = useAction();

  function typed(secret: string): NewHomeAssistant {
    const given = name.trim();
    const label = props.network === true ? network.trim() : "";
    return {
      ...(given === "" ? {} : { name: given }),
      url: url.trim(),
      token: secret,
      ...(label === "" ? {} : { network: label }),
    };
  }

  function test() {
    if (testing.busy || adding.busy) return;
    setErrors({});
    setOutcome(null);
    const { url: address, token: secret } = typed(token.current?.value ?? "");
    void testing.run(async () => {
      try {
        setOutcome(
          await api<Outcome>("POST", `${HOME_ASSISTANT}/test`, {
            url: address,
            token: secret,
          }),
        );
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
    });
  }

  function submit(event: Event) {
    event.preventDefault();
    if (testing.busy || adding.busy) return;
    setErrors({});
    setOutcome(null);
    testing.setError(null);
    const body = typed(take(token));
    void adding.run(async () => {
      let created: Source;
      try {
        created = await props.add(body);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setName("");
      setUrl("");
      setNetwork("");
      props.onAdded(created);
    });
  }

  return (
    <form
      class="body stack narrow-form"
      aria-label="Add Home Assistant"
      noValidate
      onSubmit={submit}
    >
      <TextField
        label="Name"
        value={name}
        placeholder="Home Assistant"
        hint="How the source is listed. Leave it empty to call it Home Assistant."
        error={errors.name}
        onInput={setName}
      />
      <TextField
        label="Address"
        value={url}
        placeholder="http://homeassistant.local:8123"
        hint={ADDRESS_HINT}
        error={errors.url}
        onInput={(text) => {
          setOutcome(null);
          setUrl(text);
        }}
      />
      <SecretField
        label="Access token"
        inputRef={token}
        hint={TOKEN_HINT}
        error={errors.token}
        onEdit={() => {
          setOutcome(null);
        }}
      />
      {props.network === true && (
        <NetworkField
          value={network}
          known={props.networks ?? []}
          error={errors.network}
          onInput={setNetwork}
        />
      )}
      <TestResult outcome={outcome} />
      <ErrorAlert message={testing.error} />
      <ErrorAlert message={adding.error} />
      <Leftover errors={errors} shown={FORM_FIELDS} />
      <p class="hint">
        Panoptes only reads Home Assistant. Its logs come through the
        Supervisor, so this needs Home Assistant OS and a token of an
        administrator.
      </p>
      <div class="actions">
        <Button disabled={testing.busy || adding.busy} onClick={test}>
          Test
        </Button>
        <Button type="submit" primary disabled={testing.busy || adding.busy}>
          Add Home Assistant
        </Button>
      </div>
    </form>
  );
}

type Open = "name" | "address" | "token" | "network" | "remove" | null;

function SourceRow(props: {
  source: Source;
  context: RowContext;
  onChange: (id: number, changes: Changes) => Promise<Source>;
  onNetwork: (name: string) => void;
  onReplaceToken: (id: number, token: string) => Promise<void>;
  onRemove: (id: number) => Promise<void>;
  onTest: (id: number) => Promise<Outcome>;
}) {
  const { source } = props;
  const home = source.kind === HOME_ASSISTANT_KIND;
  const [expanded, setExpanded] = useState(false);
  const [open, setOpen] = useState<Open>(null);
  const [name, setName] = useState(source.name);
  const [url, setUrl] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const secret = useRef<HTMLInputElement>(null);
  const testing = useAction();
  const acting = useAction();
  const toggleRef = useRef<HTMLButtonElement>(null);
  const triggers = {
    name: useRef<HTMLButtonElement>(null),
    address: useRef<HTMLButtonElement>(null),
    token: useRef<HTMLButtonElement>(null),
    network: useRef<HTMLButtonElement>(null),
    remove: useRef<HTMLButtonElement>(null),
  };

  function toggle(which: Exclude<Open, null>) {
    if (open === which) {
      close();
      return;
    }
    if (secret.current !== null) secret.current.value = "";
    setOpen(which);
    setDone(null);
    setErrors({});
    acting.setError(null);
    setName(source.name);
    setUrl("");
  }

  function close() {
    const was = open;
    setOpen(null);
    setErrors({});
    acting.setError(null);
    if (was !== null) triggers[was].current?.focus();
  }

  // Closing the row closes its box too, and with it any token typed there.
  function expand() {
    if (expanded) {
      if (secret.current !== null) secret.current.value = "";
      setOpen(null);
      setErrors({});
      setOutcome(null);
      setDone(null);
      acting.setError(null);
      testing.setError(null);
    }
    setExpanded(!expanded);
  }

  function sendTest() {
    if (testing.busy) return;
    setOutcome(null);
    void testing.run(async () => {
      setOutcome(await props.onTest(source.id));
    });
  }

  function turn(enabled: boolean) {
    if (acting.busy) return;
    setDone(null);
    void acting.run(async () => {
      await props.onChange(source.id, { enabled });
    });
  }

  // Each of these runs a request and, once it is accepted, closes its box.
  function save(
    request: () => Promise<unknown>,
    words: string,
    back: Exclude<Open, null>,
  ) {
    if (acting.busy) return;
    setErrors({});
    void acting.run(async () => {
      try {
        await request();
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setOpen(null);
      setDone(words);
      triggers[back].current?.focus();
    });
  }

  function saveName() {
    const given = name.trim();
    if (given === source.name) {
      close();
      return;
    }
    save(
      () => props.onChange(source.id, { name: given }),
      "The name is saved.",
      "name",
    );
  }

  function replaceAddress() {
    const address = url.trim();
    const typed = take(secret);
    save(
      () => props.onChange(source.id, { url: address, token: typed }),
      "The address is replaced.",
      "address",
    );
  }

  function replaceToken() {
    const typed = take(secret);
    save(
      () => props.onReplaceToken(source.id, typed),
      "The token is replaced.",
      "token",
    );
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

  const details: [string, ComponentChildren][] = home
    ? [
        [
          "Address",
          source.url === null ? "None" : <span class="mono">{source.url}</span>,
        ],
        [
          "Token",
          source.token_set === true ? (
            "Set"
          ) : (
            <State mark="new">No token</State>
          ),
        ],
      ]
    : [];

  return (
    <HostFrame
      source={source}
      context={props.context}
      open={expanded}
      toggleRef={toggleRef}
      onToggle={expand}
      details={details}
      actions={
        <>
          {home && (
            <RowButton
              label={`Test ${source.name}`}
              disabled={testing.busy}
              onClick={sendTest}
            >
              Test
            </RowButton>
          )}
          {home && (
            <RowButton
              label={`Change name of ${source.name}`}
              expanded={open === "name"}
              buttonRef={triggers.name}
              onClick={() => {
                toggle("name");
              }}
            >
              Change name
            </RowButton>
          )}
          {home && (
            <RowButton
              label={`Replace address of ${source.name}`}
              expanded={open === "address"}
              buttonRef={triggers.address}
              onClick={() => {
                toggle("address");
              }}
            >
              Replace address
            </RowButton>
          )}
          {home && (
            <RowButton
              label={`Replace token of ${source.name}`}
              expanded={open === "token"}
              buttonRef={triggers.token}
              onClick={() => {
                toggle("token");
              }}
            >
              Replace token
            </RowButton>
          )}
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
          <RowButton
            label={`${source.enabled ? "Turn off" : "Turn on"} ${source.name}`}
            disabled={acting.busy}
            onClick={() => {
              turn(!source.enabled);
            }}
          >
            {source.enabled ? "Turn off" : "Turn on"}
          </RowButton>
          {home && (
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
          )}
          {home && source.token_set !== true && (
            <p>
              The token cannot be opened any more. Replace it to read Home
              Assistant again.
            </p>
          )}
          {!home && (
            <p>
              It is set by the hub's configuration. It can be turned off, but
              not renamed or removed.
            </p>
          )}
        </>
      }
    >
      <TestResult outcome={outcome} />
      <ErrorAlert message={testing.error} />
      <p role="status" aria-live="polite" class="result notice ok">
        {done}
      </p>
      {open === null && <ErrorAlert message={acting.error} />}
      {open === "name" && (
        <ConfirmBox title={`Name of ${source.name}`} onCancel={close}>
          <TextField
            label="Name"
            value={name}
            error={errors.name}
            onInput={setName}
          />
          <ErrorAlert message={acting.error} />
          <Leftover errors={errors} shown={["name"]} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={saveName}>
              Save name
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "address" && (
        <ConfirmBox
          title={`Replace the address of ${source.name}?`}
          onCancel={close}
        >
          <p>
            Enter the token again with the new address. A token goes only to the
            address it was entered for, and the two are tested together before
            either is saved.
          </p>
          <TextField
            label="New address"
            value={url}
            placeholder="http://homeassistant.local:8123"
            error={errors.url}
            onInput={setUrl}
          />
          <SecretField
            label="Access token"
            inputRef={secret}
            error={errors.token}
          />
          <ErrorAlert message={acting.error} />
          <Leftover errors={errors} shown={["url", "token"]} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={replaceAddress}>
              Replace address
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "token" && (
        <ConfirmBox
          title={`Replace the token of ${source.name}?`}
          onCancel={close}
        >
          <p>
            The new token takes the place of the stored one, which cannot be
            shown. It goes to the address already stored.
          </p>
          <SecretField
            label="New access token"
            inputRef={secret}
            error={errors.token}
          />
          <ErrorAlert message={acting.error} />
          <Leftover errors={errors} shown={["token"]} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={replaceToken}>
              Replace token
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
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
            Its token, its streams and every issue found in them are deleted. To
            keep them, turn the source off instead.
          </p>
          <ErrorAlert message={acting.error} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={remove}>
              Remove the source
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

// When each host was last read, which only the dashboard's answer says. The
// page stands without it: the details then leave the line out.
function useLastReads(): Map<number, number | null> | null {
  const [reads, setReads] = useState<Map<number, number | null> | null>(null);
  useEffect(() => {
    const controller = new AbortController();
    api<{ sources: { id: number; last_read_ms: number | null }[] }>(
      "GET",
      `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setReads(new Map(body.sources.map((s) => [s.id, s.last_read_ms])));
      },
      () => {
        // Left out, as above.
      },
    );
    return () => {
      controller.abort();
    };
  }, []);
  return reads;
}

function isWaiting(source: Source): boolean {
  return (
    source.kind === HOST_KIND &&
    (source.host === undefined ||
      source.host === null ||
      source.host.state === "waiting")
  );
}

function summary(sources: Source[], networks: number): string {
  const waiting = sources.filter(isWaiting).length;
  const hosts =
    networks > 0
      ? `${plural(sources.length, "host")} on ${plural(networks, "network")}.`
      : `${plural(sources.length, "host")}.`;
  if (waiting === 0) return hosts;
  return waiting === 1
    ? `${hosts} One is waiting for pairing.`
    : `${hosts} ${count(waiting)} are waiting for pairing.`;
}

type Adding = "host" | "home" | null;

export function HostsPage() {
  const found = useSourceList();
  const hosts = useHosts(found);
  const { lanes, failed } = useLanes(LANE_HOURS);
  const reads = useLastReads();
  const [adding, setAdding] = useState<Adding>(null);
  const [notice, setNotice] = useState<string | null>(null);
  // A notice the owner must act on reads as attention, not as done.
  const [warns, setWarns] = useState(false);
  const status = useRef<HTMLParagraphElement>(null);
  const { sources } = found;
  const now = Date.now();

  function tell(text: string, warning = false) {
    setNotice(text);
    setWarns(warning);
    status.current?.focus();
  }
  const hasHome = sources?.some((s) => s.kind === HOME_ASSISTANT_KIND) ?? false;
  const networks = knownNetworks(sources ?? []);

  function choose(which: Exclude<Adding, null>) {
    setAdding(adding === which ? null : which);
  }

  async function remove(id: number): Promise<void> {
    const gone = sources?.find((s) => s.id === id);
    await found.remove(id);
    tell(`${gone?.name ?? "The source"} is removed.`);
  }

  function told(name: string) {
    tell(`The network of ${name} is saved.`);
  }

  const byId = lanesById(lanes);
  const { words, groups, named } = hostGroups(sources ?? [], byId);

  return (
    <div class="hosts-page stack">
      <div class="hosts-head">
        <PageHead
          title="Hosts"
          meta={
            sources === null ? undefined : summary(sources, networks.length)
          }
        />
        {sources !== null && (
          <div class="hosts-acts">
            <button
              type="button"
              class="btn"
              aria-expanded={adding === "host" ? "true" : "false"}
              onClick={() => {
                choose("host");
              }}
            >
              Add a Docker host
            </button>
            {!hasHome && (
              <button
                type="button"
                class="btn"
                aria-expanded={adding === "home" ? "true" : "false"}
                onClick={() => {
                  choose("home");
                }}
              >
                Add Home Assistant
              </button>
            )}
          </div>
        )}
      </div>
      <p
        ref={status}
        tabIndex={-1}
        role="status"
        aria-live="polite"
        class={warns ? "result notice" : "result notice ok"}
      >
        {notice}
      </p>
      {adding === "host" && (
        <Panel title="Add a Docker host">
          <AddHostForm
            hosts={hosts}
            network
            networks={networks}
            onAdded={(created) => {
              setAdding(null);
              tell(`${created.name} is added.`);
            }}
            onLeftWaiting={(name) => {
              setAdding(null);
              tell(
                `${name} waits for pairing. Continue from its row when its agent runs.`,
              );
            }}
          />
        </Panel>
      )}
      {adding === "home" && !hasHome && (
        <Panel title="Add Home Assistant">
          <HomeAssistantForm
            add={found.add}
            network
            networks={networks}
            onAdded={(created) => {
              setAdding(null);
              tell(`${created.name} is added.`);
            }}
          />
        </Panel>
      )}
      {sources === null ? (
        <div>
          {found.error === null && (
            <p role="status" class="muted">
              Loading the hosts.
            </p>
          )}
          <ErrorAlert message={found.error} />
        </div>
      ) : sources.length === 0 ? (
        <p class="muted">No hosts yet.</p>
      ) : (
        <>
          {failed && (
            <p class="muted">The hosts' activity could not be read.</p>
          )}
          <div class="host-table window">
            <div class="hrow hrow-h" aria-hidden="true">
              <span>Host</span>
              <Ticks lanes={lanes} now={now} />
              <span>State</span>
              <span />
            </div>
            {groups.map((group) => {
              const label = group.network ?? (named ? "No network" : "Hosts");
              return (
                <div key={group.network ?? ""} class="net-group">
                  {named && (
                    <div class="net">
                      <h2>{label}</h2>
                      <span>{plural(group.hosts.length, "host")}</span>
                    </div>
                  )}
                  <ul class="rows" aria-label={label}>
                    {group.hosts.map((source) => {
                      const waiting = isWaiting(source);
                      const context: RowContext = {
                        lane: byId.get(source.id),
                        words: waiting
                          ? ["quiet", "Waiting for pairing"]
                          : (words.get(source.id) ?? ["quiet", ""]),
                        lastRead: reads?.has(source.id)
                          ? reads.get(source.id)
                          : undefined,
                        networks,
                        now,
                      };
                      return source.kind === HOST_KIND ? (
                        <HostRow
                          key={source.id}
                          source={source}
                          context={context}
                          hosts={hosts}
                          onChange={found.change}
                          onNetwork={told}
                          onRemove={remove}
                          onRevoked={(name, heard) => {
                            tell(
                              heard
                                ? `${name} is revoked.`
                                : `${name} is revoked. ${AGENT_NOT_TOLD}`,
                              !heard,
                            );
                          }}
                        />
                      ) : (
                        <SourceRow
                          key={source.id}
                          source={source}
                          context={context}
                          onChange={found.change}
                          onNetwork={told}
                          onReplaceToken={found.replaceToken}
                          onRemove={remove}
                          onTest={found.test}
                        />
                      );
                    })}
                  </ul>
                </div>
              );
            })}
            <LaneKey />
          </div>
        </>
      )}
    </div>
  );
}
