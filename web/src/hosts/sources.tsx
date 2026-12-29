import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { keep, kept, keptMark, readKept } from "../kept";
import { useToast } from "../toast";
import { TextField } from "../fields";
import { Button, ErrorAlert, messageOf, useAction } from "../ui";
import {
  Leftover,
  SecretField,
  refusedFields,
  take,
} from "../settings/channels";
import { ActButton, Box, NetworkBox, NetworkField } from "./frame";
import { type HostContext, HostPane } from "./host-pane";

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
  // When Panoptes first read the host, null until it has.
  first_read_ms: number | null;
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

export const SOURCES = "/api/sources";
const HOME_ASSISTANT = `${SOURCES}/home-assistant`;
export const HOME_ASSISTANT_KIND = "home_assistant";
// The hub's own word for a field left empty.
const NEEDED = "Needed.";
// The name the hub gives an instance added without one.
export const DEFAULT_HOME_NAME = "Home Assistant";

// As the hub compares host names: spaces around and case do not count. The
// hub lowers only ASCII letters, so this does too, and leaves it to the hub
// to refuse what differs only past them.
export function sameName(a: string, b: string): boolean {
  const lower = (text: string) =>
    text.trim().replace(/[A-Z]/g, (c) => c.toLowerCase());
  return lower(a) === lower(b);
}

function sourcePath(id: number): string {
  return `${SOURCES}/${String(id)}`;
}

// `refresh` changes when the list is to be read again behind what is shown.
export function useSourceList(refresh: unknown = 0) {
  // The list this session last had, until this visit's read lands.
  const [sources, setSources] = useState<Source[] | null>(
    () => kept<{ sources: Source[] }>(SOURCES)?.sources ?? null,
  );
  const [error, setError] = useState<string | null>(null);
  const [asked, setAsked] = useState(0);
  const read = useRef(refresh);
  const mark = useRef(keptMark());

  // What the owner changed here is what the next visit draws first.
  useEffect(() => {
    if (sources !== null) keep(SOURCES, { sources }, mark.current);
  }, [sources]);

  async function reload(): Promise<void> {
    try {
      const read = await readKept<{ sources: Source[] }>(SOURCES);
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
    setError(null);
    readKept<{ sources: Source[] }>(SOURCES).then(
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
  }, [asked]);

  useEffect(() => {
    if (read.current === refresh) return;
    read.current = refresh;
    if (sources !== null) void reload();
  }, [refresh]);

  // The first read again, after it failed.
  function retry() {
    setAsked((n) => n + 1);
  }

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
    retry,
  };
}

export function TestResult(props: { outcome: Outcome | null }) {
  const { outcome } = props;
  let text: string | null = null;
  let tone = "hs-said warn";
  if (outcome?.outcome === "passed") {
    text =
      "The connection works. Panoptes read Home Assistant's configuration and the newest entry of its core log.";
    tone = "hs-said";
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
  // Another host already has the name an empty field would give.
  nameNeeded?: boolean;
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
    if (props.nameNeeded === true && name.trim() === "") {
      // Refused here, so that the token typed is kept for the next try.
      setErrors({ name: NEEDED });
      return;
    }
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
      class="hs-form"
      aria-label="Add Home Assistant"
      noValidate
      onSubmit={submit}
    >
      <TextField
        label="Name"
        value={name}
        placeholder={props.nameNeeded === true ? undefined : DEFAULT_HOME_NAME}
        hint={
          props.nameNeeded === true
            ? "How the host is listed. Another host is called Home Assistant, so give this one a name of its own."
            : "How the host is listed. Leave it empty to call it Home Assistant."
        }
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
      <p class="hs-note">
        Panoptes only reads Home Assistant. Its logs come through the
        Supervisor, so this needs Home Assistant OS and a token of an
        administrator.
      </p>
      <div class="hs-acts">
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

// Home Assistant, or the hub's own Docker, as the chosen host.
export function HomeHost(props: {
  source: Source;
  context: HostContext;
  onChange: (id: number, changes: Changes) => Promise<Source>;
  onNetwork: (name: string) => void;
  onReplaceToken: (id: number, token: string) => Promise<void>;
  onRemove: (id: number) => Promise<void>;
  onTest: (id: number) => Promise<Outcome>;
}) {
  const { source, context } = props;
  const home = source.kind === HOME_ASSISTANT_KIND;
  const [open, setOpen] = useState<Open>(null);
  const [name, setName] = useState(source.name);
  const [url, setUrl] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const toast = useToast();
  const secret = useRef<HTMLInputElement>(null);
  const testing = useAction();
  const acting = useAction();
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

  function sendTest() {
    if (testing.busy) return;
    setOutcome(null);
    void testing.run(async () => {
      setOutcome(await props.onTest(source.id));
    });
  }

  function turn(enabled: boolean) {
    if (acting.busy) return;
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
      toast(words);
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

  const conn = home ? (
    source.token_set === true ? (
      <>
        {"Read at "}
        <span class="mono">{source.url ?? "no address"}</span>
        {
          " with a long-lived token, stored sealed. Panoptes makes read-only calls."
        }
      </>
    ) : (
      <>
        {"No token is stored for "}
        <span class="mono">{source.url ?? "no address"}</span>
        {". Type one under Replace token to read Home Assistant."}
      </>
    )
  ) : (
    "Read from the hub's own Docker, read-only. It is set by the hub's configuration: it can stop being watched, but not be renamed or removed."
  );

  return (
    <HostPane
      source={source}
      context={context}
      acts={
        <>
          {home && (
            <ActButton
              label={`Rename ${source.name}`}
              expanded={open === "name"}
              buttonRef={triggers.name}
              onClick={() => {
                toggle("name");
              }}
            >
              Rename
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
        </>
      }
      boxes={
        <>
          {open === null && <ErrorAlert message={acting.error} />}
          {open === "name" && (
            <Box title={`Name of ${source.name}`} onCancel={close}>
              <TextField
                label="Name"
                value={name}
                error={errors.name}
                onInput={setName}
              />
              <ErrorAlert message={acting.error} />
              <Leftover errors={errors} shown={["name"]} />
              <div class="hs-acts">
                <Button primary disabled={acting.busy} onClick={saveName}>
                  Save name
                </Button>
                <Button quiet onClick={close}>
                  Cancel
                </Button>
              </div>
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
      connTitle={home ? "How it is read" : "The hub's own Docker"}
      conn={<p>{conn}</p>}
      connActs={
        home ? (
          <>
            <ActButton
              label={`Test ${source.name}`}
              disabled={testing.busy}
              onClick={sendTest}
            >
              Test
            </ActButton>
            <ActButton
              label={`Replace address of ${source.name}`}
              expanded={open === "address"}
              buttonRef={triggers.address}
              onClick={() => {
                toggle("address");
              }}
            >
              Replace address
            </ActButton>
            <ActButton
              label={`Replace token of ${source.name}`}
              expanded={open === "token"}
              buttonRef={triggers.token}
              onClick={() => {
                toggle("token");
              }}
            >
              Replace token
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
        ) : undefined
      }
      connBoxes={
        <>
          <TestResult outcome={outcome} />
          <ErrorAlert message={testing.error} />
          {open === "address" && (
            <Box
              title={`Replace the address of ${source.name}?`}
              onCancel={close}
            >
              <p>
                Enter the token again with the new address. A token goes only to
                the address it was entered for, and the two are tested together
                before either is saved.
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
              <div class="hs-acts">
                <Button primary disabled={acting.busy} onClick={replaceAddress}>
                  Replace address
                </Button>
                <Button quiet onClick={close}>
                  Cancel
                </Button>
              </div>
            </Box>
          )}
          {open === "token" && (
            <Box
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
              <div class="hs-acts">
                <Button primary disabled={acting.busy} onClick={replaceToken}>
                  Replace token
                </Button>
                <Button quiet onClick={close}>
                  Cancel
                </Button>
              </div>
            </Box>
          )}
          {open === "remove" && (
            <Box title={`Remove ${source.name}?`} onCancel={close}>
              <p>
                Its token, its streams and every issue found in them are
                deleted. To keep them, stop watching it instead.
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
        </>
      }
    />
  );
}
