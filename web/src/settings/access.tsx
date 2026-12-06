import type { Ref, RefObject } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import { clock, dateOf } from "../format";
import {
  Button,
  CopyButton,
  ErrorAlert,
  messageOf,
  Panel,
  SelectField,
  TextField,
  useAction,
} from "../ui";
import type { Via } from "./account";
import { ConfirmBox, RowButton } from "./channels";
import { useConfirmation } from "./factor";

type Scope = "read" | "logs" | "act";
type Privacy = "standard" | "strict";

type Grant = {
  id: number;
  name: string;
  kind: "token" | "oauth";
  scopes: Scope[];
  privacy: Privacy;
  audience: "lan" | "public";
  created_ms: number;
  last_used_ms: number | null;
  last_address: string | null;
  expires_ms: number;
  // For a grant made through OAuth, the client it was made for.
  client_id: string | null;
};

// Revoked or expired, listed while the record still holds its calls.
type Ended = Grant & { ended: "revoked" | "expired"; ended_ms: number };

type Listed = {
  grants: Grant[];
  ended: Ended[];
  clients: Connector[];
  // Where each kind of connector is sent back to, as the hub keeps them.
  callbacks: { claude: string[] };
  // Whether clients may register themselves, and those that did.
  registration: boolean;
  registered: Connector[];
  privacy: Privacy;
  expiries: number[];
};

type Call = {
  tool: string;
  target: string | null;
  outcome: "ok" | "refused" | "invalid" | "unknown" | "failed";
  error_code: string | null;
  result_bytes: number | null;
  at_ms: number;
};

// A client a cloud assistant signs in through; public, so its id is shown.
type Connector = {
  client_id: string;
  name: string;
  redirect_uris: string[];
  created_ms: number;
  last_used_ms: number | null;
};

type Session = { via: Via; passkey: boolean };

const PRIVACY_WORDS: Record<Privacy, string> = {
  standard: "Standard",
  strict: "Strict",
};

export function scopeWords(scopes: Scope[]): string {
  const logs = scopes.includes("logs");
  const acts = scopes.includes("act");
  return `Reads summaries${logs ? " and logs" : ""}${acts ? ", and acts" : ""}`;
}

// The authorisation server's steps, in place of the hub's tool names.
const SIGN_IN_STEPS: Record<string, string> = {
  "oauth/token": "Signed in",
  "oauth/refresh": "Access renewed",
  revoke: "Access ended by the program",
};

const ENDED_BY: Record<string, string> = {
  replayed: "Refused: a sign-in code was used again, so access ended",
  reused: "Refused: a refresh token was used again, so access ended",
};

function outcomeWords(call: Call): string {
  if (call.outcome === "refused" && call.error_code !== null) {
    const ended = ENDED_BY[call.error_code];
    if (ended !== undefined) return ended;
  }
  switch (call.outcome) {
    case "ok":
      return SIGN_IN_STEPS[call.tool] ?? "Answered";
    case "refused":
      return call.error_code === null
        ? "Refused"
        : `Refused: ${call.error_code}`;
    case "invalid":
      return "Arguments refused";
    case "unknown":
      return "No such tool";
    case "failed":
      return "Failed";
  }
}

function MakeToken(props: {
  session: Session;
  privacy: Privacy;
  expiries: number[];
  onMade: (grant: Grant, token: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [logs, setLogs] = useState(false);
  const [act, setAct] = useState(false);
  const [privacy, setPrivacy] = useState<Privacy>(props.privacy);
  const [days, setDays] = useState("90");
  const confirmation = useConfirmation(props.session);
  const hint = useId();
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      const confirmed = await confirmation.confirmed();
      // A cancelled passkey is the owner's own choice, so nothing is said.
      if (confirmed === null) return;
      const made = await api<{ grant: Grant; token: string }>(
        "POST",
        "/api/access/tokens",
        {
          name,
          scopes: [...(logs ? ["logs"] : []), ...(act ? ["act"] : [])],
          privacy,
          expires_days: Number(days),
          ...confirmed,
        },
      );
      props.onMade(made.grant, made.token);
    });
  }

  return (
    <ConfirmBox title="Make a token" onCancel={props.onCancel}>
      <form class="stack" onSubmit={submit}>
        <TextField
          label="Name"
          value={name}
          onInput={setName}
          hint="The program or machine it is for, so that you can tell tokens apart."
          required
        />
        <fieldset class="scopes">
          <legend>What it may do</legend>
          <label class="check">
            <input
              type="checkbox"
              checked
              disabled
              aria-describedby={`${hint}-read`}
            />
            Read
          </label>
          <p id={`${hint}-read`} class="hint">
            What needs attention, issues, stories, digests and the doctor's
            checks. Every token may.
          </p>
          <label class="check">
            <input
              type="checkbox"
              checked={logs}
              aria-describedby={`${hint}-logs`}
              onChange={(event) => {
                setLogs(event.currentTarget.checked);
              }}
            />
            Logs
          </label>
          <p id={`${hint}-logs`} class="hint">
            Recent log lines and an issue's stored samples, redacted. Text in
            logs can try to steer an assistant, so give this only to one you
            watch.
          </p>
          <label class="check">
            <input
              type="checkbox"
              checked={act}
              aria-describedby={`${hint}-act`}
              onChange={(event) => {
                setAct(event.currentTarget.checked);
              }}
            />
            Act
          </label>
          <p id={`${hint}-act`} class="hint">
            Notes and acknowledgements in an issue's history, a pass asked for
            now and, with Logs, an assessment previewed at the model's cost and
            never saved, none of which can keep an alert from being sent. A pass
            asked for never counts a check as clear, and reads only what a pass
            reads.
          </p>
        </fieldset>
        <SelectField
          label="Privacy"
          value={privacy}
          options={[
            ["standard", "Standard"],
            ["strict", "Strict"],
          ]}
          onChange={(value) => {
            setPrivacy(value === "strict" ? "strict" : "standard");
          }}
          hint={`The stricter of this and the hub's own level applies. The hub's is ${PRIVACY_WORDS[props.privacy]}.`}
        />
        <SelectField
          label="Expires after"
          value={days}
          options={props.expiries.map((n) => [String(n), `${String(n)} days`])}
          onChange={setDays}
        />
        {confirmation.fields("Make token")}
        <ErrorAlert message={error} />
        <div class="actions">
          <Button type="submit" primary disabled={busy}>
            Make token
          </Button>
          <Button onClick={props.onCancel}>Cancel</Button>
        </div>
      </form>
    </ConfirmBox>
  );
}

// The token is put into the field once and kept nowhere else: not in state,
// and not in the DOM's text, so that it goes when the field is emptied.
function NewToken(props: {
  token: RefObject<string | null>;
  // The page's, so that revoking every token can empty it too.
  field: RefObject<HTMLInputElement | null>;
  onDone: () => void;
}) {
  const { field } = props;
  const id = useId();
  useLayoutEffect(() => {
    const input = field.current;
    if (input === null || props.token.current === null) return;
    input.value = props.token.current;
    props.token.current = null;
    input.focus();
    input.select();
  }, []);

  return (
    <div class="confirm" role="group" aria-label="The new token">
      <div class="field">
        <label for={id}>New token</label>
        <input
          id={id}
          aria-describedby={`${id}-hint`}
          ref={field}
          class="input token-once"
          type="text"
          readOnly
          spellcheck={false}
          autocomplete="off"
        />
        <p id={`${id}-hint`} class="hint">
          It is shown only now. Copy it into your assistant's settings; Panoptes
          keeps only a hash of it.
        </p>
      </div>
      <div class="actions">
        <CopyButton
          text={() => field.current?.value ?? ""}
          label="Copy token"
        />
        <Button
          primary
          onClick={() => {
            if (field.current !== null) field.current.value = "";
            props.onDone();
          }}
        >
          Done
        </Button>
      </div>
    </div>
  );
}

function Activity(props: { grant: Grant }) {
  const [calls, setCalls] = useState<Call[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    api<{ calls: Call[] }>(
      "GET",
      `/api/access/${String(props.grant.id)}/activity`,
    ).then(
      (body) => {
        setCalls(body.calls);
      },
      (failed: unknown) => {
        setError(messageOf(failed));
      },
    );
  }, [props.grant.id]);

  if (error !== null) return <ErrorAlert message={error} />;
  if (calls === null) {
    return (
      <p role="status" class="muted">
        Reading its calls.
      </p>
    );
  }
  if (calls.length === 0) return <p class="muted">No calls yet.</p>;
  return (
    <ol class="activity" aria-label={`Recent calls of ${props.grant.name}`}>
      {calls.map((call, at) => (
        <li key={at}>
          <span class="muted">{clock(call.at_ms)}</span>
          <span class="mono">{call.tool}</span>
          {call.target !== null && <span class="mono">{call.target}</span>}
          <span>{outcomeWords(call)}</span>
        </li>
      ))}
    </ol>
  );
}

// A client names itself, so its id goes beside the name it chose.
function GrantName(props: { grant: Grant }) {
  return (
    <div class="channel-head">
      <span class="channel-name">{props.grant.name}</span>
      {props.grant.client_id !== null && (
        <span class="client-id mono muted">{props.grant.client_id}</span>
      )}
    </div>
  );
}

function GrantRow(props: { grant: Grant; onRevoked: () => Promise<void> }) {
  const { grant } = props;
  const [open, setOpen] = useState<"activity" | "revoke" | null>(null);
  const triggers = {
    activity: useRef<HTMLButtonElement>(null),
    revoke: useRef<HTMLButtonElement>(null),
  };
  const { busy, error, run } = useAction();

  function close() {
    const was = open;
    setOpen(null);
    if (was !== null) triggers[was].current?.focus();
  }

  function toggle(which: "activity" | "revoke") {
    if (open === which) close();
    else setOpen(which);
  }

  function revoke() {
    if (busy) return;
    void run(async () => {
      await api("DELETE", `/api/access/${String(grant.id)}`);
      await props.onRevoked();
    });
  }

  return (
    <li class="channel">
      <GrantName grant={grant} />
      <p class="channel-meta muted">
        <span>{scopeWords(grant.scopes)}</span>
        <span>{PRIVACY_WORDS[grant.privacy]}</span>
        <span>Made {dateOf(grant.created_ms)}</span>
        <span>
          {grant.last_used_ms === null
            ? "Never used"
            : `Last used ${clock(grant.last_used_ms)}${grant.last_address === null ? "" : ` from ${grant.last_address}`}`}
        </span>
        <span>Expires {dateOf(grant.expires_ms)}</span>
      </p>
      <div class="actions">
        <RowButton
          label={`Activity of ${grant.name}`}
          expanded={open === "activity"}
          buttonRef={triggers.activity}
          onClick={() => {
            toggle("activity");
          }}
        >
          Activity
        </RowButton>
        <RowButton
          label={`Revoke ${grant.name}`}
          expanded={open === "revoke"}
          buttonRef={triggers.revoke}
          onClick={() => {
            toggle("revoke");
          }}
        >
          Revoke
        </RowButton>
      </div>
      {open === "activity" && <Activity grant={grant} />}
      {open === "revoke" && (
        <ConfirmBox title={`Revoke ${grant.name}?`} onCancel={close}>
          <p>
            A program using it is refused from its next call. This cannot be
            undone; make a new token to let it in again. Its activity stays
            readable under Ended.
          </p>
          <ErrorAlert message={error} />
          <div class="actions">
            <Button primary disabled={busy} onClick={revoke}>
              Revoke token
            </Button>
            <Button onClick={close}>Cancel</Button>
          </div>
        </ConfirmBox>
      )}
    </li>
  );
}

// An ended token can do nothing more, so its row offers only what it did.
function EndedRow(props: { grant: Ended }) {
  const { grant } = props;
  const [open, setOpen] = useState(false);
  return (
    <li class="channel">
      <GrantName grant={grant} />
      <p class="channel-meta muted">
        <span>
          {grant.ended === "revoked" ? "Revoked" : "Expired"}{" "}
          {dateOf(grant.ended_ms)}
        </span>
        <span>{scopeWords(grant.scopes)}</span>
        <span>{PRIVACY_WORDS[grant.privacy]}</span>
      </p>
      <div class="actions">
        <RowButton
          label={`Activity of ${grant.name}`}
          expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          Activity
        </RowButton>
      </div>
      {open && <Activity grant={grant} />}
    </li>
  );
}

function MakeConnector(props: {
  session: Session;
  claudeCallbacks: string[];
  onMade: (client: Connector) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState("");
  const [callback, setCallback] = useState<"claude" | "other">("claude");
  const [address, setAddress] = useState("");
  const confirmation = useConfirmation(props.session);
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      const confirmed = await confirmation.confirmed();
      if (confirmed === null) return;
      const made = await api<{ client: Connector }>(
        "POST",
        "/api/access/clients",
        {
          name,
          callback,
          ...(callback === "other" ? { redirect_uri: address } : {}),
          ...confirmed,
        },
      );
      props.onMade(made.client);
    });
  }

  return (
    <ConfirmBox title="Add a connector" onCancel={props.onCancel}>
      <form class="stack" onSubmit={submit}>
        <TextField
          label="Name"
          value={name}
          onInput={setName}
          hint="Shown when you allow it, and with each grant made through it."
          required
        />
        <SelectField
          label="Signs in from"
          value={callback}
          options={[
            ["claude", "Claude: claude.ai and Claude Desktop"],
            ["other", "Another client, by its callback"],
          ]}
          onChange={(value) => {
            setCallback(value === "other" ? "other" : "claude");
          }}
          hint={
            callback === "claude"
              ? `Panoptes sends the browser back only to ${props.claudeCallbacks.join(" or ")}.`
              : "The https:// address the client's own documentation gives for its callback."
          }
        />
        {callback === "other" && (
          <TextField
            label="Callback"
            value={address}
            onInput={setAddress}
            placeholder="https://"
            required
          />
        )}
        {confirmation.fields("Add connector")}
        <ErrorAlert message={error} />
        <div class="actions">
          <Button type="submit" primary disabled={busy}>
            Add connector
          </Button>
          <Button onClick={props.onCancel}>Cancel</Button>
        </div>
      </form>
    </ConfirmBox>
  );
}

function ConnectorRow(props: {
  client: Connector;
  onRemoved: () => Promise<void>;
  // A client that registered itself chose its own name, and has nothing to paste anywhere.
  registered?: boolean;
}) {
  const { client } = props;
  const registered = props.registered === true;
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const { busy, error, run } = useAction();

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function remove() {
    if (busy) return;
    void run(async () => {
      await api("DELETE", `/api/access/clients/${client.client_id}`);
      await props.onRemoved();
    });
  }

  return (
    <li class="channel">
      <div class="channel-head">
        <span class="channel-name">{client.name}</span>
      </div>
      <p class="channel-meta muted">
        {registered && <span>It named itself</span>}
        <span>
          Client ID <span class="mono client-id">{client.client_id}</span>
        </span>
        {client.redirect_uris.map((uri) => (
          <span key={uri}>
            Sends you back to <span class="mono client-id">{uri}</span>
          </span>
        ))}
        <span>Made {dateOf(client.created_ms)}</span>
        <span>
          {client.last_used_ms === null
            ? "Never used"
            : `Last used ${clock(client.last_used_ms)}`}
        </span>
      </p>
      <div class="actions">
        {!registered && (
          <CopyButton text={client.client_id} label="Copy client ID" />
        )}
        <RowButton
          label={`Remove ${client.name}`}
          expanded={open}
          buttonRef={trigger}
          onClick={() => {
            if (open) close();
            else setOpen(true);
          }}
        >
          Remove
        </RowButton>
      </div>
      {open && (
        <ConfirmBox title={`Remove ${client.name}?`} onCancel={close}>
          <p>
            Every assistant signed in through it is refused from its next call,
            and its client ID stops working.{" "}
            {registered
              ? "To connect again, it registers once more."
              : "Add a new connector to connect again."}
          </p>
          <ErrorAlert message={error} />
          <div class="actions">
            <Button primary disabled={busy} onClick={remove}>
              {registered ? "Remove client" : "Remove connector"}
            </Button>
            <Button onClick={close}>Cancel</Button>
          </div>
        </ConfirmBox>
      )}
    </li>
  );
}

function Connectors(props: {
  session: Session;
  clients: Connector[];
  claudeCallbacks: string[];
  onMade: (client: Connector) => void;
  onRemoved: () => Promise<void>;
  listPlace: RefObject<HTMLElement | null>;
}) {
  const [making, setMaking] = useState(false);
  const [made, setMade] = useState(false);
  const addButton = useRef<HTMLButtonElement>(null);

  return (
    <Panel title="Connectors">
      <div class="body stack">
        <p class="muted">
          A connector client lets claude.ai, Claude Desktop or another cloud
          assistant sign in through the public port. Paste its client ID into
          the connector's settings, as your own OAuth client, with no secret.
        </p>
        {props.clients.length === 0 ? (
          <p
            class="muted"
            tabIndex={-1}
            ref={props.listPlace as Ref<HTMLParagraphElement>}
          >
            No connector clients yet.
          </p>
        ) : (
          <ul
            class="channels"
            aria-label="Your connector clients"
            tabIndex={-1}
            ref={props.listPlace as Ref<HTMLUListElement>}
          >
            {props.clients.map((client) => (
              <ConnectorRow
                key={client.client_id}
                client={client}
                onRemoved={props.onRemoved}
              />
            ))}
          </ul>
        )}
        <div class="actions">
          <RowButton
            label="Add a connector"
            expanded={making}
            buttonRef={addButton}
            onClick={() => {
              setMade(false);
              setMaking(!making);
            }}
          >
            Add a connector
          </RowButton>
        </div>
        {making && (
          <MakeConnector
            session={props.session}
            claudeCallbacks={props.claudeCallbacks}
            onMade={(client) => {
              props.onMade(client);
              setMaking(false);
              setMade(true);
              addButton.current?.focus();
            }}
            onCancel={() => {
              setMaking(false);
              addButton.current?.focus();
            }}
          />
        )}
        <p role="status" aria-live="polite" class="result notice ok">
          {made
            ? "Added. Copy its client ID into the connector's settings, then connect."
            : null}
        </p>
      </div>
    </Panel>
  );
}

function Registration(props: {
  session: Session;
  on: boolean;
  clients: Connector[];
  onSwitched: (on: boolean) => void;
  onRemoved: () => Promise<void>;
  listPlace: RefObject<HTMLElement | null>;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const confirmation = useConfirmation(props.session);
  const { busy, error, run } = useAction();
  const next = !props.on;

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      const confirmed = await confirmation.confirmed();
      if (confirmed === null) return;
      const answer = await api<{ registration: boolean }>(
        "POST",
        "/api/access/registration",
        { on: next, ...confirmed },
      );
      props.onSwitched(answer.registration);
      close();
    });
  }

  return (
    <Panel title="Registration">
      <div class="body stack">
        <p class="muted">
          Lets a program Panoptes does not know register itself as a client, for
          an assistant that cannot use a connector or a token. While it is on,
          any program that reaches the public port can register, up to 20 at a
          time; none can reach the hub until you allow it on the page it sends
          you to. Turn it on to connect such an assistant, then off again.
        </p>
        <p>{props.on ? "Registration is on." : "Registration is off."}</p>
        {props.clients.length === 0 ? (
          <p
            class="muted"
            tabIndex={-1}
            ref={props.listPlace as Ref<HTMLParagraphElement>}
          >
            No client has registered itself.
          </p>
        ) : (
          <ul
            class="channels"
            aria-label="Registered clients"
            tabIndex={-1}
            ref={props.listPlace as Ref<HTMLUListElement>}
          >
            {props.clients.map((client) => (
              <ConnectorRow
                key={client.client_id}
                client={client}
                registered
                onRemoved={props.onRemoved}
              />
            ))}
          </ul>
        )}
        <div class="actions">
          <RowButton
            label={next ? "Turn registration on" : "Turn registration off"}
            expanded={open}
            buttonRef={trigger}
            onClick={() => {
              if (open) close();
              else setOpen(true);
            }}
          >
            {next ? "Turn registration on" : "Turn registration off"}
          </RowButton>
        </div>
        {open && (
          <ConfirmBox
            title={next ? "Turn registration on?" : "Turn registration off?"}
            onCancel={close}
          >
            <form class="stack" onSubmit={submit}>
              <p>
                {next
                  ? "Programs may then register themselves until you turn it off. Unused registrations go after a day."
                  : "This ends nothing you allowed. No program can register, and no registered client can be allowed again, until you turn it back on."}
              </p>
              {confirmation.fields(next ? "Turn on" : "Turn off")}
              <ErrorAlert message={error} />
              <div class="actions">
                <Button type="submit" primary disabled={busy}>
                  {next ? "Turn on" : "Turn off"}
                </Button>
                <Button onClick={close}>Cancel</Button>
              </div>
            </form>
          </ConfirmBox>
        )}
      </div>
    </Panel>
  );
}

function RevokeAll(props: {
  session: Session;
  onRevoked: () => Promise<void>;
}) {
  const [open, setOpen] = useState(false);
  const [ended, setEnded] = useState<number | null>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const confirmation = useConfirmation(props.session);
  const { busy, error, run } = useAction();

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      const confirmed = await confirmation.confirmed();
      if (confirmed === null) return;
      const answer = await api<{ ended: number }>(
        "POST",
        "/api/access/revoke-all",
        confirmed,
      );
      await props.onRevoked();
      setEnded(answer.ended);
      close();
    });
  }

  return (
    <Panel title="Revoke all">
      <div class="body stack">
        <p class="muted">
          Ends every token and connected assistant at once, as after restoring a
          copy of the whole data volume.
        </p>
        <div class="actions">
          <RowButton
            label="Revoke all"
            expanded={open}
            buttonRef={trigger}
            onClick={() => {
              if (open) close();
              else {
                setEnded(null);
                setOpen(true);
              }
            }}
          >
            Revoke all
          </RowButton>
        </div>
        {open && (
          <ConfirmBox title="Revoke every token?" onCancel={close}>
            <form class="stack" onSubmit={submit}>
              <p>
                Every program using one is refused from its next call. Panoptes
                checks it is you first.
              </p>
              {confirmation.fields("Revoke every token")}
              <ErrorAlert message={error} />
              <div class="actions">
                <Button type="submit" primary disabled={busy}>
                  Revoke every token
                </Button>
                <Button onClick={close}>Cancel</Button>
              </div>
            </form>
          </ConfirmBox>
        )}
        {/* Mounted empty, so that a screen reader announces what fills it. */}
        <p role="status" aria-live="polite" class="result notice ok">
          {ended === null
            ? null
            : ended === 1
              ? "1 token was revoked."
              : `${String(ended)} tokens were revoked.`}
        </p>
      </div>
    </Panel>
  );
}

export function AccessPage(props: { via: Via; passkey: boolean }) {
  const session = { via: props.via, passkey: props.passkey };
  const [listed, setListed] = useState<Listed | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [making, setMaking] = useState(false);
  const [shown, setShown] = useState(false);
  // Handed from the answer to the field, and emptied there.
  const fresh = useRef<string | null>(null);
  const tokenField = useRef<HTMLInputElement>(null);
  const makeButton = useRef<HTMLButtonElement>(null);
  const listPlace = useRef<HTMLElement>(null);
  const connectorPlace = useRef<HTMLElement>(null);
  const registeredPlace = useRef<HTMLElement>(null);
  // Where focus goes once the page has drawn what replaced the control that
  // held it: a row gone with its token, or the token's field gone on Done.
  const [focus, setFocus] = useState<{
    to: "make" | "list" | "connectors" | "registered";
    n: number;
  }>({
    to: "list",
    n: 0,
  });

  useEffect(() => {
    if (focus.n === 0) return;
    if (focus.to === "make") makeButton.current?.focus();
    else if (focus.to === "connectors") connectorPlace.current?.focus();
    else if (focus.to === "registered") registeredPlace.current?.focus();
    else listPlace.current?.focus();
  }, [focus]);

  useEffect(() => {
    api<Listed>("GET", "/api/access").then(setListed, (failed: unknown) => {
      setLoadError(messageOf(failed));
    });
  }, []);

  function change(next: (grants: Grant[]) => Grant[]) {
    setListed((was) =>
      was === null ? was : { ...was, grants: next(was.grants) },
    );
  }

  function moveFocus(to: "make" | "list" | "connectors" | "registered") {
    setFocus((was) => ({ to, n: was.n + 1 }));
  }

  // Read again after a revocation, since only the hub knows whether an ended
  // token has calls on record to list; if it cannot be read, the ended one at
  // least leaves the live list.
  async function reload(otherwise: (grants: Grant[]) => Grant[]) {
    try {
      setListed(await api<Listed>("GET", "/api/access"));
    } catch {
      change(otherwise);
    }
    moveFocus("list");
  }

  const grants = listed?.grants ?? [];

  return (
    <>
      <Panel title="Tokens">
        <div class="body stack">
          <p class="muted">
            A token lets an assistant or a script on your network read what
            Panoptes knows through its MCP server at <code>/mcp</code>.
          </p>
          {listed === null ? (
            loadError === null ? (
              <p role="status" class="muted">
                Reading your tokens.
              </p>
            ) : (
              <ErrorAlert message={loadError} />
            )
          ) : (
            <>
              {grants.length === 0 ? (
                <p
                  class="muted"
                  tabIndex={-1}
                  ref={listPlace as Ref<HTMLParagraphElement>}
                >
                  No tokens yet. Make one for each assistant or script you
                  connect.
                </p>
              ) : (
                <ul
                  class="channels"
                  aria-label="Your tokens"
                  tabIndex={-1}
                  ref={listPlace as Ref<HTMLUListElement>}
                >
                  {grants.map((grant) => (
                    <GrantRow
                      key={grant.id}
                      grant={grant}
                      onRevoked={() =>
                        reload((all) => all.filter((g) => g.id !== grant.id))
                      }
                    />
                  ))}
                </ul>
              )}
              {listed.ended.length > 0 && (
                <details class="ended">
                  <summary>{`Ended tokens (${String(listed.ended.length)})`}</summary>
                  <ul class="channels" aria-label="Ended tokens">
                    {listed.ended.map((grant) => (
                      <EndedRow key={grant.id} grant={grant} />
                    ))}
                  </ul>
                </details>
              )}
              {shown && (
                <NewToken
                  token={fresh}
                  field={tokenField}
                  onDone={() => {
                    setShown(false);
                    moveFocus("make");
                  }}
                />
              )}
              {!shown && (
                <div class="actions">
                  <RowButton
                    label="Make a token"
                    expanded={making}
                    buttonRef={makeButton}
                    onClick={() => {
                      setMaking(!making);
                    }}
                  >
                    Make a token
                  </RowButton>
                </div>
              )}
              {making && (
                <MakeToken
                  session={session}
                  privacy={listed.privacy}
                  expiries={listed.expiries}
                  onMade={(grant, token) => {
                    fresh.current = token;
                    change((all) => [...all, grant]);
                    setMaking(false);
                    setShown(true);
                  }}
                  onCancel={() => {
                    setMaking(false);
                    makeButton.current?.focus();
                  }}
                />
              )}
            </>
          )}
        </div>
      </Panel>
      {listed !== null && (
        <Connectors
          session={session}
          clients={listed.clients}
          claudeCallbacks={listed.callbacks.claude}
          listPlace={connectorPlace}
          onMade={(client) => {
            setListed((was) =>
              was === null
                ? was
                : { ...was, clients: [...was.clients, client] },
            );
          }}
          onRemoved={async () => {
            // Its grants ended with it, so the tokens' list is read again too.
            try {
              setListed(await api<Listed>("GET", "/api/access"));
            } catch {
              // Left as it was; the next visit reads it again.
            }
            moveFocus("connectors");
          }}
        />
      )}
      {listed !== null && (
        <Registration
          session={session}
          on={listed.registration}
          clients={listed.registered}
          listPlace={registeredPlace}
          onSwitched={(on) => {
            setListed((was) =>
              was === null ? was : { ...was, registration: on },
            );
          }}
          onRemoved={async () => {
            // Its grants ended with it, so the tokens' list is read again too.
            try {
              setListed(await api<Listed>("GET", "/api/access"));
            } catch {
              // Left as it was; the next visit reads it again.
            }
            moveFocus("registered");
          }}
        />
      )}
      <RevokeAll
        session={session}
        onRevoked={async () => {
          // A token still shown is one of those just ended.
          if (tokenField.current !== null) tokenField.current.value = "";
          setShown(false);
          await reload(() => []);
        }}
      />
    </>
  );
}
