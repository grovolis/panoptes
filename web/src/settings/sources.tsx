import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { SOURCE_BADGES } from "../dashboard/dashboard";
import { kindName } from "../format";
import {
  Badge,
  Button,
  ErrorAlert,
  Panel,
  TextField,
  messageOf,
  useAction,
} from "../ui";
import {
  ConfirmBox,
  Leftover,
  RowButton,
  SecretField,
  refusedFields,
  take,
} from "./channels";
import {
  AGENT_NOT_TOLD,
  AddHostForm,
  HOST_KIND,
  HostRow,
  useHosts,
} from "./hosts";

export type Source = {
  id: number;
  kind: string;
  name: string;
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

export type NewHomeAssistant = { name?: string; url: string; token: string };

export type Outcome = {
  outcome: "passed" | "failed";
  part: string | null;
  sentence: string | null;
};

const SOURCES = "/api/sources";
const HOME_ASSISTANT = `${SOURCES}/home-assistant`;
const HOME_ASSISTANT_KIND = "home_assistant";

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

  async function change(
    id: number,
    changes: { name?: string; enabled?: boolean; url?: string; token?: string },
  ): Promise<Source> {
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
const FORM_FIELDS = ["name", "url", "token"];

// The token is typed into an uncontrolled field. A test reads it and leaves
// it, so that Add need not be typed again; sending it for good empties it.
export function HomeAssistantForm(props: {
  // The caller's own add, so that the wizard and this page each reach the
  // route that is theirs.
  add: (body: NewHomeAssistant) => Promise<Source>;
  onAdded: (source: Source) => void;
}) {
  const [name, setName] = useState("");
  const [url, setUrl] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const token = useRef<HTMLInputElement>(null);
  const testing = useAction();
  const adding = useAction();

  function typed(secret: string): NewHomeAssistant {
    const given = name.trim();
    return {
      ...(given === "" ? {} : { name: given }),
      url: url.trim(),
      token: secret,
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

type Open = "name" | "address" | "token" | "remove" | null;

function SourceRow(props: {
  source: Source;
  onChange: (
    id: number,
    changes: { name?: string; enabled?: boolean; url?: string; token?: string },
  ) => Promise<Source>;
  onReplaceToken: (id: number, token: string) => Promise<void>;
  onRemove: (id: number) => Promise<void>;
  onTest: (id: number) => Promise<Outcome>;
}) {
  const { source } = props;
  const home = source.kind === HOME_ASSISTANT_KIND;
  const [open, setOpen] = useState<Open>(null);
  const [name, setName] = useState(source.name);
  const [url, setUrl] = useState("");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const secret = useRef<HTMLInputElement>(null);
  const testing = useAction();
  const acting = useAction();
  const triggers = {
    name: useRef<HTMLButtonElement>(null),
    address: useRef<HTMLButtonElement>(null),
    token: useRef<HTMLButtonElement>(null),
    remove: useRef<HTMLButtonElement>(null),
  };
  const [tone, word] = SOURCE_BADGES[source.state] ?? ["neu", source.state];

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

  function remove() {
    if (acting.busy) return;
    void acting.run(async () => {
      await props.onRemove(source.id);
    });
  }

  return (
    <li class="channel">
      <div class="channel-head">
        <b class="channel-name">{source.name}</b>
        <span class="tag">{kindName(source.kind)}</span>
        <Badge tone={tone}>{word}</Badge>
      </div>
      {source.error !== null && <p class="hint">{source.error}</p>}
      {home && (
        <p class="channel-meta">
          {source.url !== null && <span class="mono">{source.url}</span>}
          {source.token_set === true ? (
            <span class="muted">Token set</span>
          ) : (
            <Badge tone="att">No token</Badge>
          )}
        </p>
      )}
      {home && source.token_set !== true && (
        <p class="hint">
          The token cannot be opened any more. Replace it to read Home Assistant
          again.
        </p>
      )}
      {!home && (
        <p class="hint">
          It is set by the hub's configuration. It can be turned off, but not
          renamed or removed.
        </p>
      )}
      <div class="actions">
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
      </div>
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
    </li>
  );
}

export function SourcesPage() {
  const found = useSourceList();
  const hosts = useHosts(found);
  const [notice, setNotice] = useState<string | null>(null);
  // A notice the owner must act on reads as attention, not as done.
  const [warns, setWarns] = useState(false);
  const status = useRef<HTMLParagraphElement>(null);
  const { sources } = found;

  function tell(text: string, warning = false) {
    setNotice(text);
    setWarns(warning);
    status.current?.focus();
  }
  const hasHome = sources?.some((s) => s.kind === HOME_ASSISTANT_KIND) ?? false;

  async function remove(id: number): Promise<void> {
    const gone = sources?.find((s) => s.id === id);
    await found.remove(id);
    tell(`${gone?.name ?? "The source"} is removed.`);
  }

  return (
    <div class="stack">
      <p
        ref={status}
        tabIndex={-1}
        role="status"
        aria-live="polite"
        class={warns ? "result notice" : "result notice ok"}
      >
        {notice}
      </p>
      <Panel title="Sources">
        {sources === null ? (
          <div class="body">
            {found.error === null && (
              <p role="status" class="muted">
                Loading the sources.
              </p>
            )}
            <ErrorAlert message={found.error} />
          </div>
        ) : sources.length === 0 ? (
          <p class="body muted">No sources yet.</p>
        ) : (
          <ul class="channels" aria-label="Sources">
            {sources.map((source) =>
              source.kind === HOST_KIND ? (
                <HostRow
                  key={source.id}
                  source={source}
                  hosts={hosts}
                  onChange={found.change}
                  onRemove={remove}
                  onRevoked={(name, told) => {
                    tell(
                      told
                        ? `${name} is revoked.`
                        : `${name} is revoked. ${AGENT_NOT_TOLD}`,
                      !told,
                    );
                  }}
                />
              ) : (
                <SourceRow
                  key={source.id}
                  source={source}
                  onChange={found.change}
                  onReplaceToken={found.replaceToken}
                  onRemove={remove}
                  onTest={found.test}
                />
              ),
            )}
          </ul>
        )}
      </Panel>
      {sources !== null && (
        <Panel title="Home Assistant">
          {hasHome ? (
            <p class="body muted">
              Home Assistant is already added. Change it above.
            </p>
          ) : (
            <HomeAssistantForm
              add={found.add}
              onAdded={(created) => {
                setNotice(`${created.name} is added.`);
                setWarns(false);
              }}
            />
          )}
        </Panel>
      )}
      {sources !== null && (
        <Panel title="Docker hosts">
          <AddHostForm
            hosts={hosts}
            onAdded={(created) => {
              tell(`${created.name} is added.`);
            }}
            onLeftWaiting={(name) => {
              tell(
                `${name} waits for pairing. Continue from its row when its agent runs.`,
              );
            }}
          />
        </Panel>
      )}
    </div>
  );
}
