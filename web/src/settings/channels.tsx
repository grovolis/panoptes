import type { ComponentChildren, RefObject } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { ApiError, api } from "../api";
import { kept, readKept } from "../kept";
import { readWithin } from "../limit";
import { SelectField, TextField } from "../fields";
import { Button, ErrorAlert, State, messageOf, useAction } from "../ui";
import { useReadAfterChanges } from "../unsaved";
import { change } from "./change";
import { Tag } from "./parts";
import { NOTIFICATIONS } from "./paths";

export type Kind = "email" | "pushover" | "apprise";
// A browser that subscribed, which only that browser can make or give an address.
export type ChannelKind = Kind | "webpush";

export type Assignment = { alerts: boolean; digest: boolean; notices: boolean };

export type Channel = Assignment & {
  id: number;
  name: string;
  kind: ChannelKind;
  enabled: boolean;
  address_set: boolean;
};

// What the row's editor changes: the assignment, and whether it is used.
export type ChannelChanges = Assignment & { enabled?: boolean };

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
  sender_name: string;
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

export type NotificationsBody = {
  settings: NotificationSettings;
  channels: Channel[];
  dry_run: boolean;
};

export const SETTINGS = NOTIFICATIONS;
const CHANNELS = `${SETTINGS}/channels`;

// The hub's own sentence, checked here too so that a form with no box ticked
// is not sent with its secrets.
export const NO_ASSIGNMENT =
  "Choose at least one of alerts, the digest and system notices.";

export const KIND_WORDS: Record<ChannelKind, string> = {
  email: "Email",
  pushover: "Pushover",
  apprise: "Apprise",
  webpush: "Browser",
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
  // What this session last read, drawn while the page reads again.
  const [had] = useState(() => kept<NotificationsBody>(SETTINGS));
  const [channels, setChannels] = useState<Channel[]>(had?.channels ?? []);
  const [settings, setSettings] = useState<NotificationSettings | null>(
    had?.settings ?? null,
  );
  const [dryRun, setDryRun] = useState(had?.dry_run ?? false);
  const [loading, setLoading] = useState(had === undefined);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);

  function show(found: NotificationsBody) {
    setChannels(found.channels);
    setSettings(found.settings);
    setDryRun(found.dry_run);
  }

  async function reload(signal?: AbortSignal): Promise<void> {
    try {
      const found = await readWithin<NotificationsBody>(SETTINGS, signal);
      if (!live.current) return;
      show(found);
      setError(null);
    } catch (failed) {
      // Of one given up, the stop says it.
      if (live.current && signal?.aborted !== true) {
        setError(messageOf(failed));
      }
      // For what is waiting on this read to know that it failed.
      if (signal !== undefined) throw failed;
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
  useReadAfterChanges(reload, () => settings !== null);

  async function add(body: NewChannel): Promise<Channel> {
    const created = await change<Channel>("POST", CHANNELS, body);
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
    const changed = await change<Channel>("PATCH", apiChannelPath(id), changes);
    setChannels((list) => sameChannels(list, changed));
    return changed;
  }

  async function replaceAddress(id: number, body: AddressBody): Promise<void> {
    await change("PUT", `${apiChannelPath(id)}/address`, body);
    // A restored channel is turned on by the hub as its address arrives, so the list is read
    // again rather than patched here.
    try {
      const found = await readKept<NotificationsBody>(SETTINGS);
      if (live.current) setChannels(found.channels);
    } catch {
      setChannels((list) =>
        list.map((c) => (c.id === id ? { ...c, address_set: true } : c)),
      );
    }
  }

  async function remove(id: number): Promise<void> {
    try {
      await change("DELETE", apiChannelPath(id));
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
export function SecretField(props: {
  label: string;
  inputRef: RefObject<HTMLInputElement | null>;
  hint?: string;
  error?: string;
  // Told that something was typed, never what.
  onEdit?: () => void;
  // A form that asks for a saved password says so, for the browser to offer it.
  autocomplete?: string;
  required?: boolean;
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
        onInput={props.onEdit}
        id={id}
        class="input"
        type="password"
        autocomplete={props.autocomplete ?? "off"}
        required={props.required ?? false}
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

// What can be shown of an address form: none of its secrets.
type Plain = {
  host: string;
  port: string;
  security: Security;
  username: string;
  sender: string;
  recipient: string;
  sender_name: string;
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
  sender_name: "",
  device: "",
  priority: "0",
};

// The default name for mail, offered on adding and on replacing an address, since the stored name
// is sealed with the address and cannot be shown.
const NEW_PLAIN: Plain = { ...EMPTY_PLAIN, sender_name: "Panoptes" };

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
export function take(ref: RefObject<HTMLInputElement | null>): string {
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

export function whole(text: string): number | string {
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
        sender_name: plain.sender_name.trim(),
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
      "email.sender_name",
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
      <div class="set-fields">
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
        <TextField
          label="Sender name"
          value={plain.sender_name}
          placeholder="Panoptes"
          hint="Shown as who the mail is from, with letters, digits, spaces and . , - _ ( ) & ! / only. Leave empty to send from the address alone."
          error={errors["email.sender_name"]}
          onInput={(sender_name) => {
            set({ sender_name });
          }}
        />
      </div>
    );
  }
  if (props.kind === "pushover") {
    return (
      <div class="set-fields">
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
export function Leftover(props: {
  errors: Record<string, string>;
  shown: string[];
}) {
  const rest = Object.entries(props.errors).filter(
    ([field]) => !props.shown.includes(field),
  );
  if (rest.length === 0) return null;
  return (
    <ul class="set-errors">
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
      class="set-boxes"
      aria-invalid={props.error === undefined ? undefined : true}
      aria-describedby={props.error === undefined ? undefined : `${id}-error`}
    >
      <legend>What it takes</legend>
      {boxes.map(([name, words]) => (
        <label key={name} class="set-check">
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

export function refusedFields(caught: unknown): Record<string, string> | null {
  return caught instanceof ApiError && caught.fields !== undefined
    ? caught.fields
    : null;
}

export function ChannelForm(props: {
  // The `add` of the page's useChannels, so that the channel it makes joins
  // that list and the request is sent from one place only.
  add: (body: NewChannel) => Promise<Channel>;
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
  const [plain, setPlain] = useState<Plain>(NEW_PLAIN);
  const [assignment, setAssignment] = useState<Assignment>(initial);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const secrets = useSecrets();
  const [added, setAdded] = useState<string | null>(null);
  const { busy, error, setError, run } = useAction();
  const radio = useId();

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    setError(null);
    setAdded(null);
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
        created = await props.add(body);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      setName("");
      setPlain(NEW_PLAIN);
      setAssignment(initial);
      setAdded(`${created.name} is added.`);
      props.onSaved(created);
    });
  }

  const shown = ["name", "assignment", ...addressFields(kind)];
  return (
    <form
      class="set-form"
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
      <fieldset class="set-choice">
        <legend class="set-sr">Kind</legend>
        {KIND_CHOICES.map((choice) => (
          <label
            key={choice.kind}
            class={kind === choice.kind ? "picked" : undefined}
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
      <p role="status" aria-live="polite" class="set-said">
        {added}
      </p>
      <div class="set-acts">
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
  let tone = "set-said";
  if (outcome?.outcome === "sent") {
    text = "The test was sent.";
  } else if (outcome?.outcome === "logged") {
    text =
      "Dry run is on, so the test was written to the hub's log instead of being sent.";
  } else if (outcome?.outcome === "failed") {
    tone = "set-said warn";
    text =
      outcome.sentence === null ? "Not sent." : `Not sent: ${outcome.sentence}`;
  }
  return (
    <p role="status" aria-live="polite" class={tone}>
      {text}
    </p>
  );
}

export function ConfirmBox(props: {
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
      class="set-confirm"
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

// A channel's address typed again in its kind's form, for a channel that
// exists: replacing a stored one, or giving a restored one its first.
export function AddressForm(props: {
  kind: Kind;
  label: string;
  save: (body: AddressBody) => Promise<void>;
  onSaved: () => void;
  onCancel?: () => void;
}) {
  const [plain, setPlain] = useState<Plain>(NEW_PLAIN);
  const [errors, setErrors] = useState<Record<string, string>>({});
  const secrets = useSecrets();
  const { busy, error, run } = useAction();

  function send() {
    if (busy) return;
    setErrors({});
    const body = takeAddress(props.kind, plain, secrets);
    void run(async () => {
      try {
        await props.save(body);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      props.onSaved();
    });
  }

  return (
    <>
      <div
        class="set-stack"
        onKeyDown={(event) => {
          if (
            event.key === "Enter" &&
            event.target instanceof HTMLInputElement
          ) {
            event.preventDefault();
            send();
          }
        }}
      >
        <AddressFields
          kind={props.kind}
          plain={plain}
          onPlain={setPlain}
          secrets={secrets}
          errors={errors}
        />
      </div>
      <ErrorAlert message={error} />
      <Leftover errors={errors} shown={addressFields(props.kind)} />
      <div class="set-acts">
        <Button primary disabled={busy} onClick={send}>
          {props.label}
        </Button>
        {props.onCancel !== undefined && (
          <Button quiet onClick={props.onCancel}>
            Cancel
          </Button>
        )}
      </div>
    </>
  );
}

type Open = "replace" | "remove" | "assign" | null;

export function RowButton(props: {
  label: string;
  children: string;
  expanded?: boolean;
  disabled?: boolean;
  // For the one action a row's state asks for.
  primary?: boolean;
  buttonRef?: RefObject<HTMLButtonElement | null>;
  onClick: () => void;
}) {
  return (
    <button
      ref={props.buttonRef}
      type="button"
      class={props.primary === true ? "btn primary" : "btn"}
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
  onAssign: (id: number, changes: ChannelChanges) => Promise<unknown>;
}) {
  const { channel } = props;
  const [open, setOpen] = useState<Open>(null);
  const [outcome, setOutcome] = useState<TestOutcome | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [assignment, setAssignment] = useState<Assignment>(
    assignmentOf(channel),
  );
  const [enabled, setEnabled] = useState(channel.enabled);
  const [errors, setErrors] = useState<Record<string, string>>({});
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
    setAssignment(assignmentOf(channel));
    setEnabled(channel.enabled);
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

  function assign() {
    if (acting.busy) return;
    if (!anyAssigned(assignment)) {
      setErrors({ assignment: NO_ASSIGNMENT });
      return;
    }
    setErrors({});
    void acting.run(async () => {
      try {
        await props.onAssign(channel.id, {
          ...assignment,
          ...(enabled === channel.enabled ? {} : { enabled }),
        });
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

  // Beside the stored address while there is one, else with the other actions.
  const replaceButton = (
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
  );
  const removeButton = (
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
  );

  return (
    <li class="set-row">
      <div class="set-row-head">
        <b class="set-row-name">{channel.name}</b>
        <Tag>{KIND_WORDS[channel.kind]}</Tag>
        {!channel.enabled && <State kind="aside">Turned off</State>}
      </div>
      <p class="set-row-meta">
        <span>{assignmentWords(channel)}</span>
        {!channel.address_set && <State kind="needs">No address</State>}
      </p>
      {!channel.enabled && channel.address_set && (
        <p class="set-note">
          It takes no new notifications. Turn it on again under Change
          assignment.
        </p>
      )}
      {!channel.address_set && (
        <p class="set-note">
          No address is stored. Type one under Replace address to use this
          channel.
        </p>
      )}
      <div class="set-acts">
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
        {!channel.address_set && replaceButton}
        {!channel.address_set && removeButton}
      </div>
      {channel.address_set && channel.kind === "webpush" && (
        <div class="set-secret">
          <p>
            <b>Notifications go to a browser.</b>
            <span>
              Turned on in that browser, in Settings, Notifications. Removing it
              here stops them.
            </span>
          </p>
          <div class="set-acts">{removeButton}</div>
        </div>
      )}
      {channel.address_set && channel.kind !== "webpush" && (
        <div class="set-secret">
          <p>
            <b>An address is stored.</b>
            <span>It is sealed on the hub and never shown again.</span>
          </p>
          <div class="set-acts">
            {replaceButton}
            {removeButton}
          </div>
        </div>
      )}
      <TestResult outcome={outcome} />
      <ErrorAlert message={testing.error} />
      <p role="status" aria-live="polite" class="set-said">
        {done}
      </p>
      {open === "assign" && (
        <ConfirmBox title={`What ${channel.name} takes`} onCancel={close}>
          <AssignmentFields
            value={assignment}
            onChange={setAssignment}
            error={errors.assignment}
          />
          <label class="set-check">
            <input
              type="checkbox"
              checked={enabled}
              onChange={(event) => {
                setEnabled(event.currentTarget.checked);
              }}
            />
            Use this channel
          </label>
          <ErrorAlert message={acting.error} />
          <Leftover errors={errors} shown={["assignment"]} />
          <div class="set-acts">
            <Button primary disabled={acting.busy} onClick={assign}>
              Save assignment
            </Button>
            <Button quiet onClick={close}>
              Cancel
            </Button>
          </div>
        </ConfirmBox>
      )}
      {open === "replace" && channel.kind !== "webpush" && (
        <ConfirmBox
          title={`Replace the address of ${channel.name}?`}
          onCancel={close}
        >
          <p>
            The new address takes the place of the stored one, which cannot be
            shown.
          </p>
          <AddressForm
            kind={channel.kind}
            label="Replace address"
            save={(body) => props.onReplace(channel.id, body)}
            onSaved={() => {
              setOpen(null);
              setDone("The address is replaced.");
              triggers.replace.current?.focus();
            }}
            onCancel={close}
          />
        </ConfirmBox>
      )}
      {open === "remove" && (
        <ConfirmBox title={`Remove ${channel.name}?`} onCancel={close}>
          <p>
            Its address is deleted, and what is still waiting to be sent to it
            is not sent.
          </p>
          <ErrorAlert message={acting.error} />
          <div class="set-acts">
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
  onAssign: (id: number, changes: ChannelChanges) => Promise<unknown>;
}) {
  const holder = useRef<HTMLDivElement>(null);
  // Where the removed row stood, so that the focus goes to the row now there
  // (or the one before it) rather than to the page.
  const removedAt = useRef<{ at: number; count: number } | null>(null);

  async function remove(id: number): Promise<void> {
    // Noted before the request, since the list can render without the row
    // before this function goes on.
    removedAt.current = {
      at: props.channels.findIndex((c) => c.id === id),
      count: props.channels.length,
    };
    try {
      await props.onRemove(id);
    } catch (caught) {
      removedAt.current = null;
      throw caught;
    }
  }

  useLayoutEffect(() => {
    const removed = removedAt.current;
    const root = holder.current;
    if (removed === null || root === null) return;
    if (props.channels.length >= removed.count) return;
    removedAt.current = null;
    const rows = root.querySelectorAll<HTMLElement>("li.set-row");
    const row = rows[Math.min(removed.at, rows.length - 1)];
    const target =
      row === undefined
        ? root.querySelector<HTMLElement>(".set-empty")
        : row.querySelector<HTMLElement>(".btn");
    target?.focus();
  });

  return (
    <div ref={holder}>
      {props.channels.length === 0 ? (
        <p class="set-empty" tabIndex={-1}>
          No channel yet. Add one below.
        </p>
      ) : (
        <ul class="set-rows" aria-label="Channels">
          {props.channels.map((channel) => (
            <ChannelRow
              key={channel.id}
              channel={channel}
              onTest={props.onTest}
              onRemove={remove}
              onReplace={props.onReplace}
              onAssign={props.onAssign}
            />
          ))}
        </ul>
      )}
    </div>
  );
}
