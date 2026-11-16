import type { ComponentChildren, RefObject } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { clock, count } from "../format";
import {
  Badge,
  Button,
  ErrorAlert,
  Panel,
  TextField,
  messageOf,
  useAction,
} from "../ui";

export type Kind = "email" | "pushover" | "apprise";

export type Assignment = { alerts: boolean; digest: boolean; notices: boolean };

export type Channel = Assignment & {
  id: number;
  name: string;
  kind: Kind;
  enabled: boolean;
  address_set: boolean;
};

export type TestOutcome = {
  outcome: "sent" | "failed" | "logged";
  sentence: string | null;
};

export type NotificationSettings = {
  base_url: string | null;
  alerts_per_hour: number;
  cool_down_minutes: number;
  digest_time: string;
  digest_timezone: string;
  all_clear: boolean;
};

type Security = "starttls" | "ssl" | "none";

export type EmailAddress = {
  host: string;
  port: number | string;
  security: Security;
  username: string;
  password: string;
  sender: string;
  recipient: string;
};

export type PushoverAddress = {
  user_key: string;
  app_token: string;
  device: string | null;
  priority: number;
};

// The body that carries a channel's address, under the field its kind takes.
export type AddressBody =
  { email: EmailAddress } | { pushover: PushoverAddress } | { url: string };

export type NewChannel = Assignment & { name: string; kind: Kind } & (
    { email: EmailAddress } | { pushover: PushoverAddress } | { url: string }
  );

type NotificationsBody = {
  settings: NotificationSettings;
  channels: Channel[];
  dry_run: boolean;
};

type Delivery = {
  id: number;
  created_ms: number;
  kind: "alert" | "digest" | "notice" | "test";
  title: string;
  channel: string | null;
  status: "pending" | "sending" | "sent" | "failed" | "logged";
  attempts: number;
  sent_ms: number | null;
  error: string | null;
};

const SETTINGS = "/api/settings/notifications";
const CHANNELS = `${SETTINGS}/channels`;
const DELIVERIES = `${SETTINGS}/deliveries`;

// The hub's own sentence, checked here too so that a form with no box ticked
// is not sent with its secrets.
export const NO_ASSIGNMENT =
  "Choose at least one of alerts, the digest and system notices.";

const KIND_WORDS: Record<Kind, string> = {
  email: "Email",
  pushover: "Pushover",
  apprise: "Apprise",
};

const KIND_CHOICES: { kind: Kind; title: string; detail: string }[] = [
  {
    kind: "email",
    title: "Email",
    detail: "Sent through an SMTP server you already use.",
  },
  {
    kind: "pushover",
    title: "Pushover",
    detail: "A push to the Pushover app on a phone.",
  },
  {
    kind: "apprise",
    title: "Other",
    detail: "An Apprise URL, for any other service Apprise supports.",
  },
];

const PORTS: Record<Security, string> = {
  starttls: "587",
  ssl: "465",
  none: "25",
};

const PRIORITIES: [number, string][] = [
  [-2, "Lowest"],
  [-1, "Low"],
  [0, "Normal"],
  [1, "High"],
  [2, "Emergency"],
];

function apiChannelPath(id: number): string {
  return `${CHANNELS}/${String(id)}`;
}

function sameChannels(list: Channel[], changed: Channel): Channel[] {
  return list.map((c) => (c.id === changed.id ? changed : c));
}

export function assignmentWords(a: Assignment): string {
  const parts = [
    a.alerts ? "alerts" : null,
    a.digest ? "the digest" : null,
    a.notices ? "system notices" : null,
  ].filter((part): part is string => part !== null);
  if (parts.length === 0) return "Nothing";
  const last = parts.pop() ?? "";
  const text = parts.length === 0 ? last : `${parts.join(", ")} and ${last}`;
  return text.charAt(0).toUpperCase() + text.slice(1);
}

function assignmentOf(a: Assignment): Assignment {
  return { alerts: a.alerts, digest: a.digest, notices: a.notices };
}

function anyAssigned(a: Assignment): boolean {
  return a.alerts || a.digest || a.notices;
}

export function useChannels() {
  const [channels, setChannels] = useState<Channel[]>([]);
  const [settings, setSettings] = useState<NotificationSettings | null>(null);
  const [dryRun, setDryRun] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);

  function show(found: NotificationsBody) {
    setChannels(found.channels);
    setSettings(found.settings);
    setDryRun(found.dry_run);
  }

  async function reload(): Promise<void> {
    try {
      const found = await api<NotificationsBody>("GET", SETTINGS);
      if (!live.current) return;
      show(found);
      setError(null);
    } catch (failed) {
      if (live.current) setError(messageOf(failed));
    } finally {
      if (live.current) setLoading(false);
    }
  }

  useEffect(() => {
    live.current = true;
    void reload();
    return () => {
      live.current = false;
    };
  }, []);

  async function add(body: NewChannel): Promise<Channel> {
    const created = await api<Channel>("POST", CHANNELS, body);
    setChannels((list) => [
      ...list.filter((c) => c.id !== created.id),
      created,
    ]);
    return created;
  }

  async function update(
    id: number,
    changes: Partial<Assignment> & { name?: string; enabled?: boolean },
  ): Promise<Channel> {
    const changed = await api<Channel>("PATCH", apiChannelPath(id), changes);
    setChannels((list) => sameChannels(list, changed));
    return changed;
  }

  async function replaceAddress(id: number, body: AddressBody): Promise<void> {
    await api("PUT", `${apiChannelPath(id)}/address`, body);
    setChannels((list) =>
      list.map((c) => (c.id === id ? { ...c, address_set: true } : c)),
    );
  }

  async function remove(id: number): Promise<void> {
    try {
      await api("DELETE", apiChannelPath(id));
    } catch (caught) {
      // Removed elsewhere meanwhile: it goes from the list all the same.
      if (!(caught instanceof ApiError && caught.status === 404)) throw caught;
    }
    setChannels((list) => list.filter((c) => c.id !== id));
  }

  async function test(id: number): Promise<TestOutcome> {
    return api<TestOutcome>("POST", `${apiChannelPath(id)}/test`);
  }

  return {
    channels,
    settings,
    setSettings,
    dryRun,
    loading,
    error,
    add,
    update,
    replaceAddress,
    remove,
    test,
    reload,
  };
}

// Uncontrolled, so that what is typed is never held in a component's state:
// it is read once when the form is sent and emptied at that moment.
function SecretField(props: {
  label: string;
  inputRef: RefObject<HTMLInputElement | null>;
  hint?: string;
  error?: string;
}) {
  const id = useId();
  const described = [
    props.hint === undefined ? "" : `${id}-hint`,
    props.error === undefined ? "" : `${id}-error`,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <div class="field">
      <label for={id}>{props.label}</label>
      <input
        ref={props.inputRef}
        id={id}
        class="input"
        type="password"
        autocomplete="off"
        spellcheck={false}
        autocapitalize="off"
        autocorrect="off"
        aria-invalid={props.error === undefined ? undefined : true}
        aria-describedby={described === "" ? undefined : described}
      />
      {props.hint !== undefined && (
        <p id={`${id}-hint`} class="hint">
          {props.hint}
        </p>
      )}
      {props.error !== undefined && (
        <p id={`${id}-error`} class="field-error">
          {props.error}
        </p>
      )}
    </div>
  );
}

function SelectField(props: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
  hint?: string;
  error?: string;
}) {
  const id = useId();
  const described = [
    props.hint === undefined ? "" : `${id}-hint`,
    props.error === undefined ? "" : `${id}-error`,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <div class="field">
      <label for={id}>{props.label}</label>
      <select
        id={id}
        class="input"
        value={props.value}
        aria-invalid={props.error === undefined ? undefined : true}
        aria-describedby={described === "" ? undefined : described}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        {props.options.map(([value, words]) => (
          <option key={value} value={value}>
            {words}
          </option>
        ))}
      </select>
      {props.hint !== undefined && (
        <p id={`${id}-hint`} class="hint">
          {props.hint}
        </p>
      )}
      {props.error !== undefined && (
        <p id={`${id}-error`} class="field-error">
          {props.error}
        </p>
      )}
    </div>
  );
}

// What can be shown of an address form: none of its secrets.
type Plain = {
  host: string;
  port: string;
  security: Security;
  username: string;
  sender: string;
  recipient: string;
  device: string;
  priority: string;
};

const EMPTY_PLAIN: Plain = {
  host: "",
  port: PORTS.starttls,
  security: "starttls",
  username: "",
  sender: "",
  recipient: "",
  device: "",
  priority: "0",
};

type Secrets = {
  password: RefObject<HTMLInputElement | null>;
  user_key: RefObject<HTMLInputElement | null>;
  app_token: RefObject<HTMLInputElement | null>;
  url: RefObject<HTMLInputElement | null>;
};

function useSecrets(): Secrets {
  return {
    password: useRef<HTMLInputElement>(null),
    user_key: useRef<HTMLInputElement>(null),
    app_token: useRef<HTMLInputElement>(null),
    url: useRef<HTMLInputElement>(null),
  };
}

// Read and empty in one step, before the request goes.
function take(ref: RefObject<HTMLInputElement | null>): string {
  const input = ref.current;
  if (input === null) return "";
  const value = input.value;
  input.value = "";
  return value;
}

function emptySecrets(secrets: Secrets) {
  for (const ref of Object.values(secrets)) {
    if (ref.current !== null) ref.current.value = "";
  }
}

function whole(text: string): number | string {
  const typed = text.trim();
  // Anything else goes as typed, for the hub to refuse in its own words.
  return /^-?\d+$/.test(typed) ? Number(typed) : typed;
}

function takeAddress(kind: Kind, plain: Plain, secrets: Secrets): AddressBody {
  if (kind === "email") {
    return {
      email: {
        host: plain.host.trim(),
        port: whole(plain.port),
        security: plain.security,
        username: plain.username,
        password: take(secrets.password),
        sender: plain.sender.trim(),
        recipient: plain.recipient.trim(),
      },
    };
  }
  if (kind === "pushover") {
    const device = plain.device.trim();
    return {
      pushover: {
        user_key: take(secrets.user_key),
        app_token: take(secrets.app_token),
        device: device === "" ? null : device,
        priority: Number(plain.priority),
      },
    };
  }
  return { url: take(secrets.url) };
}

// The refusal's keys that sit under a field of this kind's form.
function addressFields(kind: Kind): string[] {
  if (kind === "email") {
    return [
      "email.host",
      "email.port",
      "email.security",
      "email.username",
      "email.password",
      "email.sender",
      "email.recipient",
    ];
  }
  if (kind === "pushover") {
    return [
      "pushover.user_key",
      "pushover.app_token",
      "pushover.device",
      "pushover.priority",
    ];
  }
  return ["url"];
}

function AddressFields(props: {
  kind: Kind;
  plain: Plain;
  onPlain: (plain: Plain) => void;
  secrets: Secrets;
  errors: Record<string, string>;
}) {
  const { plain, errors } = props;
  function set(changes: Partial<Plain>) {
    props.onPlain({ ...plain, ...changes });
  }
  if (props.kind === "email") {
    return (
      <div class="fields">
        <TextField
          label="Server"
          value={plain.host}
          placeholder="smtp.example.org"
          error={errors["email.host"]}
          onInput={(host) => {
            set({ host });
          }}
        />
        <SelectField
          label="Security"
          value={plain.security}
          options={[
            ["starttls", "STARTTLS"],
            ["ssl", "SSL/TLS"],
            ["none", "None"],
          ]}
          error={errors["email.security"]}
          onChange={(value) => {
            const security = value as Security;
            // A port still at the old security's usual one follows the new.
            const port =
              plain.port === PORTS[plain.security]
                ? PORTS[security]
                : plain.port;
            set({ security, port });
          }}
        />
        <TextField
          label="Port"
          inputmode="numeric"
          value={plain.port}
          error={errors["email.port"]}
          onInput={(port) => {
            set({ port });
          }}
        />
        <TextField
          label="User name"
          autocomplete="off"
          value={plain.username}
          hint="Leave this and the password empty for a server that takes mail without signing in."
          error={errors["email.username"]}
          onInput={(username) => {
            set({ username });
          }}
        />
        <SecretField
          label="Password"
          inputRef={props.secrets.password}
          error={errors["email.password"]}
        />
        <TextField
          label="Sender"
          value={plain.sender}
          placeholder="panoptes@example.org"
          error={errors["email.sender"]}
          onInput={(sender) => {
            set({ sender });
          }}
        />
        <TextField
          label="Recipient"
          value={plain.recipient}
          placeholder="you@example.org"
          error={errors["email.recipient"]}
          onInput={(recipient) => {
            set({ recipient });
          }}
        />
      </div>
    );
  }
  if (props.kind === "pushover") {
    return (
      <div class="fields">
        <SecretField
          label="User key"
          inputRef={props.secrets.user_key}
          error={errors["pushover.user_key"]}
        />
        <SecretField
          label="App token"
          inputRef={props.secrets.app_token}
          hint="The token of an application you created in Pushover for Panoptes."
          error={errors["pushover.app_token"]}
        />
        <TextField
          label="Device (optional)"
          value={plain.device}
          hint="Leave empty to reach every device."
          error={errors["pushover.device"]}
          onInput={(device) => {
            set({ device });
          }}
        />
        <SelectField
          label="Priority"
          value={plain.priority}
          options={PRIORITIES.map(([n, words]) => [String(n), words])}
          error={errors["pushover.priority"]}
          onChange={(priority) => {
            set({ priority });
          }}
        />
      </div>
    );
  }
  return (
    <SecretField
      label="Apprise URL"
      inputRef={props.secrets.url}
      hint="Any address Apprise accepts. It is kept sealed and never shown again."
      error={errors.url}
    />
  );
}

// Sentences for fields the form does not show, such as a refusal of the whole
// address, listed without the hub's name for them.
function Leftover(props: { errors: Record<string, string>; shown: string[] }) {
  const rest = Object.entries(props.errors).filter(
    ([field]) => !props.shown.includes(field),
  );
  if (rest.length === 0) return null;
  return (
    <ul class="other-errors">
      {rest.map(([field, sentence]) => (
        <li key={field} class="field-error">
          {sentence}
        </li>
      ))}
    </ul>
  );
}

function AssignmentFields(props: {
  value: Assignment;
  onChange: (value: Assignment) => void;
  error?: string;
}) {
  const id = useId();
  const boxes: [keyof Assignment, string][] = [
    ["alerts", "Alerts"],
    ["digest", "The digest"],
    ["notices", "System notices"],
  ];
  return (
    <fieldset
      class="assignment"
      aria-invalid={props.error === undefined ? undefined : true}
      aria-describedby={props.error === undefined ? undefined : `${id}-error`}
    >
      <legend>What it takes</legend>
      {boxes.map(([name, words]) => (
        <label key={name} class="check">
          <input
            type="checkbox"
            checked={props.value[name]}
            onChange={(event) => {
              props.onChange({
                ...props.value,
                [name]: event.currentTarget.checked,
              });
            }}
          />
          {words}
        </label>
      ))}
      {props.error !== undefined && (
        <p id={`${id}-error`} class="field-error">
          {props.error}
        </p>
      )}
    </fieldset>
  );
}

function refusedFields(caught: unknown): Record<string, string> | null {
  return caught instanceof ApiError && caught.fields !== undefined
    ? caught.fields
    : null;
}

export function ChannelForm(props: {
  onSaved: (c: Channel) => void;
  defaults?: Partial<Assignment>;
  submitLabel?: string;
}) {
  const initial: Assignment = {
    alerts: true,
    digest: true,
    notices: true,
    ...props.defaults,
  };
  const [name, setName] = useState("");
  const [kind, setKind] = useState<Kind>("email");
  const [plain, setPlain] = useState<Plain>(EMPTY_PLAIN);
  const [assignment, setAssignment] = useState<Assignment>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const secrets = useSecrets();
  const { busy, error, setError, run } = useAction();
  const radio = useId();

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    setError(null);
    if (!anyAssigned(assignment)) {
      setErrors({ assignment: NO_ASSIGNMENT });
      return;
    }
    setErrors({});
    const body: NewChannel = {
      name: name.trim(),
      kind,
      ...assignment,
      ...takeAddress(kind, plain, secrets),
    };
    void run(async () => {
      let created: Channel;
      try {
        created = await api<Channel>("POST", CHANNELS, body);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setName("");
      setPlain(EMPTY_PLAIN);
      setAssignment(initial);
      props.onSaved(created);
    });
  }

  const shown = ["name", "assignment", ...addressFields(kind)];
  return (
    <form
      class="body stack narrow-form"
      aria-label="Add a channel"
      noValidate
      onSubmit={submit}
    >
      <TextField
        label="Name"
        value={name}
        hint="How the channel is listed here and in the deliveries, such as Phone or Mail."
        error={errors.name}
        onInput={setName}
      />
      <fieldset class="choice">
        <legend class="sr">Kind</legend>
        {KIND_CHOICES.map((choice) => (
          <label
            key={choice.kind}
            class={kind === choice.kind ? "chosen" : undefined}
          >
            <input
              type="radio"
              name={radio}
              checked={kind === choice.kind}
              aria-labelledby={`${radio}-${choice.kind}`}
              aria-describedby={`${radio}-${choice.kind}-detail`}
              onChange={() => {
                // Nothing typed for one kind goes with another.
                emptySecrets(secrets);
                setErrors({});
                setKind(choice.kind);
              }}
            />
            <span>
              <b id={`${radio}-${choice.kind}`}>{choice.title}</b>
              <small id={`${radio}-${choice.kind}-detail`}>
                {choice.detail}
              </small>
            </span>
          </label>
        ))}
      </fieldset>
      <AddressFields
        kind={kind}
        plain={plain}
        onPlain={setPlain}
        secrets={secrets}
        errors={errors}
      />
      <AssignmentFields
        value={assignment}
        onChange={setAssignment}
        error={errors.assignment}
      />
      <ErrorAlert message={error} />
      <Leftover errors={errors} shown={shown} />
      <div class="actions">
        <Button type="submit" primary disabled={busy}>
          {props.submitLabel ?? "Add channel"}
        </Button>
      </div>
    </form>
  );
}

export function TestResult(props: { outcome: TestOutcome | null }) {
  const { outcome } = props;
  let text: string | null = null;
  let tone = "result notice";
  if (outcome?.outcome === "sent") {
    text = "The test was sent.";
    tone = "result notice ok";
  } else if (outcome?.outcome === "logged") {
    text =
      "Dry run is on, so the test was written to the hub's log instead of being sent.";
    tone = "result notice neutral";
  } else if (outcome?.outcome === "failed") {
    text =
      outcome.sentence === null ? "Not sent." : `Not sent: ${outcome.sentence}`;
  }
  return (
    <p role="status" aria-live="polite" class={tone}>
      {text}
    </p>
  );
}

function ConfirmBox(props: {
  title: string;
  children?: ComponentChildren;
  onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      class="confirm"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <h3 id={id} ref={heading} tabIndex={-1}>
        {props.title}
      </h3>
      {props.children}
    </div>
  );
}

type Open = "replace" | "remove" | "assign" | null;

function RowButton(props: {
  label: string;
  children: string;
  expanded?: boolean;
  disabled?: boolean;
  buttonRef?: RefObject<HTMLButtonElement | null>;
  onClick: () => void;
}) {
  return (
    <button
      ref={props.buttonRef}
      type="button"
      class="btn"
      aria-label={props.label}
      aria-expanded={
        props.expanded === undefined
          ? undefined
          : props.expanded
            ? "true"
            : "false"
      }
      aria-disabled={props.disabled === true ? "true" : undefined}
      onClick={() => {
        if (props.disabled !== true) props.onClick();
      }}
    >
      {props.children}
    </button>
  );
}

function ChannelRow(props: {
  channel: Channel;
  onTest: (id: number) => Promise<TestOutcome>;
  onRemove: (id: number) => Promise<void>;
  onReplace: (id: number, body: AddressBody) => Promise<void>;
  onAssign: (id: number, assignment: Assignment) => Promise<unknown>;
}) {
  const { channel } = props;
  const [open, setOpen] = useState<Open>(null);
  const [outcome, setOutcome] = useState<TestOutcome | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [plain, setPlain] = useState<Plain>(EMPTY_PLAIN);
  const [assignment, setAssignment] = useState<Assignment>(
    assignmentOf(channel),
  );
  const [errors, setErrors] = useState<Record<string, string>>({});
  const secrets = useSecrets();
  const testing = useAction();
  const acting = useAction();
  const triggers = {
    replace: useRef<HTMLButtonElement>(null),
    remove: useRef<HTMLButtonElement>(null),
    assign: useRef<HTMLButtonElement>(null),
  };

  function toggle(which: Exclude<Open, null>) {
    if (open === which) {
      close();
      return;
    }
    setOpen(which);
    setDone(null);
    setErrors({});
    acting.setError(null);
    setPlain(EMPTY_PLAIN);
    setAssignment(assignmentOf(channel));
  }

  function close() {
    const was = open;
    setOpen(null);
    setErrors({});
    acting.setError(null);
    if (was !== null) triggers[was].current?.focus();
  }

  function sendTest() {
    setOutcome(null);
    void testing.run(async () => {
      setOutcome(await props.onTest(channel.id));
    });
  }

  function replace() {
    if (acting.busy) return;
    setErrors({});
    const body = takeAddress(channel.kind, plain, secrets);
    void acting.run(async () => {
      try {
        await props.onReplace(channel.id, body);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setOpen(null);
      setDone("The address is replaced.");
      triggers.replace.current?.focus();
    });
  }

  function assign() {
    if (acting.busy) return;
    if (!anyAssigned(assignment)) {
      setErrors({ assignment: NO_ASSIGNMENT });
      return;
    }
    setErrors({});
    void acting.run(async () => {
      try {
        await props.onAssign(channel.id, assignment);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setOpen(null);
      setDone("The assignment is saved.");
      triggers.assign.current?.focus();
    });
  }

  function remove() {
    if (acting.busy) return;
    void acting.run(async () => {
      await props.onRemove(channel.id);
    });
  }

  return (
    <li class="channel">
      <div class="channel-head">
        <b class="channel-name">{channel.name}</b>
        <span class="tag">{KIND_WORDS[channel.kind]}</span>
        {!channel.enabled && <Badge tone="neu">Turned off</Badge>}
      </div>
      <p class="channel-meta">
        <span>{assignmentWords(channel)}</span>
        {channel.address_set ? (
          <span class="muted">Address set</span>
        ) : (
          <Badge tone="att">No address</Badge>
        )}
      </p>
      {!channel.address_set && (
        <p class="hint">
          The address cannot be opened any more. Replace it to use this channel
          again.
        </p>
      )}
      <div class="actions">
        <RowButton
          label={`Send test to ${channel.name}`}
          disabled={testing.busy}
          onClick={sendTest}
        >
          Send test
        </RowButton>
        <RowButton
          label={`Change assignment of ${channel.name}`}
          expanded={open === "assign"}
          buttonRef={triggers.assign}
          onClick={() => {
            toggle("assign");
          }}
        >
          Change assignment
        </RowButton>
        <RowButton
          label={`Replace address of ${channel.name}`}
          expanded={open === "replace"}
          buttonRef={triggers.replace}
          onClick={() => {
            toggle("replace");
          }}
        >
          Replace address
        </RowButton>
        <RowButton
          label={`Remove ${channel.name}`}
          expanded={open === "remove"}
          buttonRef={triggers.remove}
          onClick={() => {
            toggle("remove");
          }}
        >
          Remove
        </RowButton>
      </div>
      <TestResult outcome={outcome} />
      <ErrorAlert message={testing.error} />
      <p role="status" aria-live="polite" class="result notice ok">
        {done}
      </p>
      {open === "assign" && (
        <ConfirmBox title={`What ${channel.name} takes`} onCancel={close}>
          <AssignmentFields
            value={assignment}
            onChange={setAssignment}
            error={errors.assignment}
          />
          <ErrorAlert message={acting.error} />
          <Leftover errors={errors} shown={["assignment"]} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={assign}>
              Save assignment
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "replace" && (
        <ConfirmBox
          title={`Replace the address of ${channel.name}?`}
          onCancel={close}
        >
          <p>
            The new address takes the place of the stored one, which cannot be
            shown.
          </p>
          <div
            class="stack"
            onKeyDown={(event) => {
              if (
                event.key === "Enter" &&
                event.target instanceof HTMLInputElement
              ) {
                event.preventDefault();
                replace();
              }
            }}
          >
            <AddressFields
              kind={channel.kind}
              plain={plain}
              onPlain={setPlain}
              secrets={secrets}
              errors={errors}
            />
          </div>
          <ErrorAlert message={acting.error} />
          <Leftover errors={errors} shown={addressFields(channel.kind)} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={replace}>
              Replace address
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "remove" && (
        <ConfirmBox title={`Remove ${channel.name}?`} onCancel={close}>
          <p>
            Its address is deleted, and what is still waiting to be sent to it
            is not sent.
          </p>
          <ErrorAlert message={acting.error} />
          <div class="actions">
            <Button primary disabled={acting.busy} onClick={remove}>
              Remove the channel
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

export function ChannelList(props: {
  channels: Channel[];
  onTest: (id: number) => Promise<TestOutcome>;
  onRemove: (id: number) => Promise<void>;
  onReplace: (id: number, body: AddressBody) => Promise<void>;
  onAssign: (id: number, assignment: Assignment) => Promise<unknown>;
}) {
  if (props.channels.length === 0) {
    return <p class="empty">No channel yet. Add one below.</p>;
  }
  return (
    <ul class="channels" aria-label="Channels">
      {props.channels.map((channel) => (
        <ChannelRow
          key={channel.id}
          channel={channel}
          onTest={props.onTest}
          onRemove={props.onRemove}
          onReplace={props.onReplace}
          onAssign={props.onAssign}
        />
      ))}
    </ul>
  );
}

function timezones(): string[] | null {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return null;
  }
}

function changedOnly(
  form: Record<string, unknown>,
  stored: NotificationSettings,
): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(form).filter(
      ([name, value]) => stored[name as keyof NotificationSettings] !== value,
    ),
  );
}

// One panel's Save: it sends only the fields that differ from what the hub
// last said, and shows the hub's sentence under each field it refused.
function useSettingsSave(
  stored: NotificationSettings,
  onSaved: (settings: NotificationSettings) => void,
  savedWords: string,
) {
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [result, setResult] = useState<string | null>(null);
  const action = useAction();

  function save(form: Record<string, unknown>) {
    if (action.busy) return;
    setResult(null);
    setErrors({});
    const changes = changedOnly(form, stored);
    if (Object.keys(changes).length === 0) {
      action.setError(null);
      setResult("Nothing has changed.");
      return;
    }
    void action.run(async () => {
      let answer: NotificationsBody;
      try {
        answer = await api<NotificationsBody>("PATCH", SETTINGS, changes);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      onSaved(answer.settings);
      setResult(savedWords);
    });
  }
  return { errors, result, save, ...action };
}

// Under a panel's fields: the hub's refusal, and whether the Save took.
function SaveStatus(props: {
  error: string | null;
  result: string | null;
  errors: Record<string, string>;
  shown: string[];
}) {
  return (
    <>
      <ErrorAlert message={props.error} />
      <Leftover errors={props.errors} shown={props.shown} />
      <p role="status" aria-live="polite" class="result notice ok">
        {props.result}
      </p>
    </>
  );
}

function AlertSettings(props: {
  stored: NotificationSettings;
  onSaved: (settings: NotificationSettings) => void;
}) {
  const { stored } = props;
  const [perHour, setPerHour] = useState(String(stored.alerts_per_hour));
  const [coolDown, setCoolDown] = useState(String(stored.cool_down_minutes));
  const [baseUrl, setBaseUrl] = useState(stored.base_url ?? "");
  const saving = useSettingsSave(
    stored,
    (settings) => {
      setPerHour(String(settings.alerts_per_hour));
      setCoolDown(String(settings.cool_down_minutes));
      setBaseUrl(settings.base_url ?? "");
      props.onSaved(settings);
    },
    "Alert settings saved.",
  );
  const { errors } = saving;

  return (
    <Panel title="Alerts">
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          const typed = baseUrl.trim();
          saving.save({
            alerts_per_hour: whole(perHour),
            cool_down_minutes: whole(coolDown),
            base_url: typed === "" ? null : typed,
          });
        }}
      >
        <div class="body stack">
          <div class="fields">
            <TextField
              label="Alerts an hour"
              inputmode="numeric"
              value={perHour}
              hint="From 1 to 60. Past it, the streams that would alert wait and go out together in one message."
              error={errors.alerts_per_hour}
              onInput={setPerHour}
            />
            <TextField
              label="Cool-down in minutes"
              inputmode="numeric"
              value={coolDown}
              hint="From 0 to 1440. After an alert, a stream does not alert again for this long."
              error={errors.cool_down_minutes}
              onInput={setCoolDown}
            />
          </div>
          <TextField
            label="Base URL"
            value={baseUrl}
            placeholder="https://panoptes.example.org"
            hint="Used for the link to an issue. Leave empty for no link."
            error={errors.base_url}
            onInput={setBaseUrl}
          />
          <SaveStatus
            error={saving.error}
            result={saving.result}
            errors={errors}
            shown={["alerts_per_hour", "cool_down_minutes", "base_url"]}
          />
        </div>
        <div class="panel-actions">
          <Button type="submit" primary disabled={saving.busy}>
            Save alert settings
          </Button>
        </div>
      </form>
    </Panel>
  );
}

function DigestSettings(props: {
  stored: NotificationSettings;
  onSaved: (settings: NotificationSettings) => void;
}) {
  const { stored } = props;
  const [time, setTime] = useState(stored.digest_time);
  const [zone, setZone] = useState(stored.digest_timezone);
  const [allClear, setAllClear] = useState(stored.all_clear);
  const zones = timezones();
  const saving = useSettingsSave(
    stored,
    (settings) => {
      setTime(settings.digest_time);
      setZone(settings.digest_timezone);
      setAllClear(settings.all_clear);
      props.onSaved(settings);
    },
    "Digest settings saved.",
  );
  const { errors } = saving;
  const zoneHint = "The digest's time is read in this timezone.";

  // A zone the hub knows and the browser does not list is still offered.
  const listed =
    zones === null || zone === "" || zones.includes(zone)
      ? zones
      : [zone, ...zones];

  return (
    <Panel title="Digest">
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          saving.save({
            digest_time: time.trim(),
            digest_timezone: zone.trim(),
            all_clear: allClear,
          });
        }}
      >
        <div class="body stack">
          <div class="fields">
            <TextField
              label="Digest time"
              inputmode="numeric"
              value={time}
              placeholder="08:00"
              hint="24-hour, as HH:MM."
              error={errors.digest_time}
              onInput={setTime}
            />
            {listed === null ? (
              <TextField
                label="Timezone"
                value={zone}
                placeholder="Europe/London"
                hint="A name such as Europe/London. Leave empty for the hub's own timezone."
                error={errors.digest_timezone}
                onInput={setZone}
              />
            ) : (
              <SelectField
                label="Timezone"
                value={zone}
                options={[
                  ["", "The hub's own timezone"],
                  ...listed.map((name): [string, string] => [name, name]),
                ]}
                hint={zoneHint}
                error={errors.digest_timezone}
                onChange={setZone}
              />
            )}
          </div>
          <label class="check">
            <input
              type="checkbox"
              checked={allClear}
              onChange={(event) => {
                setAllClear(event.currentTarget.checked);
              }}
            />
            Send a digest on a day with nothing to report
          </label>
          {errors.all_clear !== undefined && (
            <p class="field-error">{errors.all_clear}</p>
          )}
          <SaveStatus
            error={saving.error}
            result={saving.result}
            errors={errors}
            shown={["digest_time", "digest_timezone", "all_clear"]}
          />
        </div>
        <div class="panel-actions">
          <Button type="submit" primary disabled={saving.busy}>
            Save digest settings
          </Button>
        </div>
      </form>
    </Panel>
  );
}

const DELIVERY_KINDS: Record<Delivery["kind"], string> = {
  alert: "Alert",
  digest: "Digest",
  notice: "Notice",
  test: "Test",
};

function StatusWord(props: { delivery: Delivery }) {
  const { status, attempts } = props.delivery;
  if (status === "sent") return <Badge tone="ok">Sent</Badge>;
  if (status === "failed") return <Badge tone="att">Failed</Badge>;
  if (status === "logged") return <Badge tone="neu">Logged (dry run)</Badge>;
  if (status === "sending") return <Badge tone="neu">Sending</Badge>;
  return attempts > 0 ? (
    <Badge tone="att">Waiting to retry</Badge>
  ) : (
    <Badge tone="neu">Waiting</Badge>
  );
}

function Deliveries(props: {
  deliveries: Delivery[] | null;
  error: string | null;
}) {
  const heading = useId();
  const { deliveries } = props;
  return (
    <section class="panel" aria-labelledby={heading}>
      <header>
        <h2 id={heading}>Recent deliveries</h2>
      </header>
      {deliveries === null ? (
        <div class="body">
          {props.error === null && (
            <p role="status" class="muted">
              Loading the deliveries.
            </p>
          )}
          <ErrorAlert message={props.error} />
        </div>
      ) : deliveries.length === 0 ? (
        <p class="empty">Nothing has been sent yet.</p>
      ) : (
        <table class="runs deliveries stack-sm" aria-labelledby={heading}>
          <thead>
            <tr>
              <th scope="col">When</th>
              <th scope="col">What</th>
              <th scope="col">Channel</th>
              <th scope="col">Status</th>
              <th scope="col" class="num">
                Attempts
              </th>
            </tr>
          </thead>
          {deliveries.map((d) => (
            <tbody key={d.id}>
              <tr class={d.error === null ? undefined : "has-errors"}>
                <td class="kind">
                  <time dateTime={new Date(d.created_ms).toISOString()}>
                    {clock(d.created_ms)}
                  </time>
                </td>
                <td class="what">
                  {d.title}
                  <span class="sub">{DELIVERY_KINDS[d.kind]}</span>
                </td>
                <td data-label="Channel">{d.channel ?? "A removed channel"}</td>
                <td>
                  <StatusWord delivery={d} />
                </td>
                <td class="num" data-label="Attempts">
                  {count(d.attempts)}
                </td>
              </tr>
              {d.error !== null && (
                <tr class="run-errors">
                  <td colSpan={5}>
                    <p class="muted">{d.error}</p>
                  </td>
                </tr>
              )}
            </tbody>
          ))}
        </table>
      )}
    </section>
  );
}

function useDeliveries() {
  const [deliveries, setDeliveries] = useState<Delivery[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);

  async function reload() {
    try {
      const found = await api<{ deliveries: Delivery[] }>("GET", DELIVERIES);
      if (!live.current) return;
      setDeliveries(found.deliveries);
      setError(null);
    } catch (failed) {
      if (live.current) setError(messageOf(failed));
    }
  }

  useEffect(() => {
    live.current = true;
    void reload();
    return () => {
      live.current = false;
    };
  }, []);

  return { deliveries, error, reload };
}

export function Notifications() {
  const channels = useChannels();
  const deliveries = useDeliveries();
  const { settings } = channels;

  if (settings === null) {
    return (
      <Panel title="Channels">
        <div class="body">
          {channels.error === null && (
            <p role="status" class="muted">
              Loading the notification settings.
            </p>
          )}
          <ErrorAlert message={channels.error} />
        </div>
      </Panel>
    );
  }

  async function onTest(id: number): Promise<TestOutcome> {
    const outcome = await channels.test(id);
    void deliveries.reload();
    return outcome;
  }

  async function onRemove(id: number): Promise<void> {
    await channels.remove(id);
    void deliveries.reload();
  }

  return (
    <div class="stack">
      {channels.dryRun && (
        <p class="notice">
          Dry run is on: notifications are written to the hub's log instead of
          being sent.
        </p>
      )}
      <Panel title="Channels">
        <ChannelList
          channels={channels.channels}
          onTest={onTest}
          onRemove={onRemove}
          onReplace={channels.replaceAddress}
          onAssign={(id, assignment) => channels.update(id, assignment)}
        />
      </Panel>
      <Panel title="Add a channel">
        <ChannelForm
          onSaved={() => {
            void channels.reload();
          }}
        />
      </Panel>
      <AlertSettings stored={settings} onSaved={channels.setSettings} />
      <DigestSettings stored={settings} onSaved={channels.setSettings} />
      <Deliveries deliveries={deliveries.deliveries} error={deliveries.error} />
    </div>
  );
}
