import { useEffect, useId, useRef, useState } from "preact/hooks";

import { ApiError, type Problem, api } from "../api";
import { plural } from "../format";
import { Link } from "../router";
import {
  AddressForm,
  KIND_WORDS,
  type Kind,
  SecretField,
  take,
} from "../settings/channels";
import { KeyField, type Preset } from "../settings/model";
import { Button, ErrorAlert, messageOf, useAction } from "../ui";
import { StepHead } from "./step-head";

export type Summary = {
  hosts: number;
  streams: number;
  channels: number;
  rules: number;
  left_out: number;
  // Every address the file chooses, for the owner to check before restoring.
  addresses?: { what: string; address: string }[];
};

export type Need = {
  kind: "model_key" | "channel" | "home_assistant" | "heartbeat" | "host";
  id: number | null;
  name: string;
  preset: string | null;
  channel_kind: string | null;
  turns_on: boolean | null;
  // Where the secret goes, which the file chose.
  address?: string | null;
};

const LEFT_OUT =
  "1 host's streams and rules will be left out because this hub does not watch its own Docker.";
const WAITING =
  "Waiting for pairing. Pair it on the Hosts page once its agent runs the new snippet.";
const ON_AGAIN = "Saved. It is on again.";
const STAYS_OFF = "Saved. It stays off, as it was.";

export function summaryWords(summary: Summary): string {
  return (
    `${plural(summary.hosts, "host")}, ${plural(summary.streams, "stream")}, ` +
    `${plural(summary.channels, "channel")} and ${plural(summary.rules, "rule")}.`
  );
}

export function HowToSetUp(props: {
  resumed: boolean;
  onScratch: () => void;
  onRestore: () => void;
}) {
  const id = useId();
  return (
    <section class="setup-step surface" aria-labelledby={id}>
      <StepHead
        id={id}
        title="How to set up"
        lead="Set this hub up one step at a time, or bring back what another hub exported."
      />
      <div class="setup-body">
        {props.resumed && (
          <p class="notice">
            If you did not save your recovery codes, make new ones in{" "}
            <Link href="/settings/account">Account and security</Link>.
          </p>
        )}
        <div class="setup-ways">
          <div class="stack">
            <Button primary onClick={props.onScratch}>
              Start from scratch
            </Button>
            <p class="hint">
              Confirm the Docker host, then choose Home Assistant, a model, the
              volume and the channels.
            </p>
          </div>
          <div class="stack">
            <Button onClick={props.onRestore}>Restore from a file</Button>
            <p class="hint">
              Bring back the hosts, pins, rules, channels and settings from a
              file another hub exported. You type the secrets again afterwards.
            </p>
          </div>
        </div>
      </div>
    </section>
  );
}

type Checked = { summary: Summary } | { problems: Problem[] } | null;

// A 409 means the hub already holds something, most often this very restore
// written before a reload, so the way on is what still needs a secret.
function alreadyRestored(caught: unknown): string | null {
  return caught instanceof ApiError && caught.status === 409
    ? caught.detail
    : null;
}

export function RestoreFile(props: {
  onBack: () => void;
  onRestored: (needs: Need[]) => void;
  onAlreadyRestored: (sentence: string) => void;
}) {
  // The file holds no secret, so it may sit in state like any other text.
  const [text, setText] = useState("");
  const [checked, setChecked] = useState<Checked>(null);
  const { busy, error, setError, run } = useAction();
  const id = useId();
  const fileId = useId();
  const textId = useId();
  const problemsId = useId();

  function change(next: string) {
    setText(next);
    setChecked(null);
    setError(null);
  }

  function read(event: Event) {
    const file = (event.currentTarget as HTMLInputElement).files?.[0];
    if (file === undefined) return;
    file.text().then(change, () => {
      setError("The file could not be read. Paste what it holds instead.");
    });
  }

  function check() {
    if (busy) return;
    setChecked(null);
    void run(async () => {
      try {
        const answer = await api<{ summary: Summary }>(
          "POST",
          "/api/setup/restore/check",
          { text },
        );
        setChecked({ summary: answer.summary });
      } catch (caught) {
        const sentence = alreadyRestored(caught);
        if (sentence !== null) {
          props.onAlreadyRestored(sentence);
          return;
        }
        if (caught instanceof ApiError && caught.problems !== undefined) {
          setChecked({ problems: caught.problems });
          return;
        }
        throw caught;
      }
    });
  }

  function restore() {
    if (busy) return;
    void run(async () => {
      try {
        const answer = await api<{ summary: Summary; needs: Need[] }>(
          "POST",
          "/api/setup/restore",
          { text },
        );
        props.onRestored(answer.needs);
      } catch (caught) {
        const sentence = alreadyRestored(caught);
        if (sentence !== null) {
          props.onAlreadyRestored(sentence);
          return;
        }
        if (caught instanceof ApiError && caught.problems !== undefined) {
          setChecked({ problems: caught.problems });
          return;
        }
        throw caught;
      }
    });
  }

  const ready = checked !== null && "summary" in checked;
  return (
    <section class="setup-step surface" aria-labelledby={id}>
      <StepHead
        id={id}
        title="Restore from a file"
        lead="Choose the file another hub exported, or paste what it holds. Nothing is written until you choose Restore."
      />
      <div class="setup-body">
        <div class="field">
          <label for={fileId}>Choose the file</label>
          <input id={fileId} type="file" accept=".yaml,.yml" onChange={read} />
        </div>
        <div class="field">
          <label for={textId}>Or paste it here</label>
          <textarea
            id={textId}
            class="input mono"
            rows={8}
            spellcheck={false}
            autocapitalize="off"
            autocorrect="off"
            value={text}
            aria-describedby={
              checked !== null && "problems" in checked ? problemsId : undefined
            }
            onInput={(event) => {
              change(event.currentTarget.value);
            }}
          />
        </div>
        {checked !== null && "summary" in checked && (
          <div role="status" class="stack">
            <p>The file can be restored.</p>
            <p class="restore-summary">{summaryWords(checked.summary)}</p>
            {checked.summary.left_out > 0 && <p class="hint">{LEFT_OUT}</p>}
            {(checked.summary.addresses ?? []).length > 0 && (
              <>
                <p>
                  The file sets these addresses. Restore it only if each is one
                  of yours, since the secrets you type next go to them.
                </p>
                <ul
                  class="restore-addresses"
                  aria-label="Addresses in the file"
                >
                  {(checked.summary.addresses ?? []).map((item, index) => (
                    <li key={index}>
                      {item.what}: <span class="mono">{item.address}</span>
                    </li>
                  ))}
                </ul>
              </>
            )}
          </div>
        )}
        {checked !== null && "problems" in checked && (
          <div id={problemsId} class="stack">
            <p role="alert" class="error">
              The file cannot be restored as it is. Nothing was written.
            </p>
            <ul class="other-errors">
              {checked.problems.map((problem, index) => (
                <li key={index} class="field-error">
                  <span class="mono">{problem.place}</span>: {problem.sentence}
                </li>
              ))}
            </ul>
          </div>
        )}
        <ErrorAlert message={error} />
      </div>
      <footer>
        <Button disabled={busy} onClick={props.onBack}>
          Back
        </Button>
        {ready ? (
          <>
            <Button disabled={busy} onClick={check}>
              Check the file
            </Button>
            <Button primary disabled={busy} onClick={restore}>
              Restore
            </Button>
          </>
        ) : (
          <Button primary disabled={busy} onClick={check}>
            Check the file
          </Button>
        )}
      </footer>
    </section>
  );
}

function needKey(need: Need): string {
  return `${need.kind}:${String(need.id ?? need.preset ?? need.name)}`;
}

function channelKind(need: Need): Kind | null {
  const kind = need.channel_kind;
  return kind === "email" || kind === "pushover" || kind === "apprise"
    ? kind
    : null;
}

function kindWords(need: Need): string {
  switch (need.kind) {
    case "model_key":
      return "Model provider";
    case "channel":
      return KIND_WORDS[channelKind(need) ?? "apprise"];
    case "home_assistant":
      return "Home Assistant";
    case "heartbeat":
      return "Heartbeat";
    case "host":
      return "Docker host";
  }
}

// The heartbeat and the model key are listed only when the file had them in use.
function savedWords(need: Need): string {
  return need.turns_on === false ? STAYS_OFF : ON_AGAIN;
}

function SecretSave(props: {
  label: string;
  hint: string;
  send: (secret: string) => Promise<unknown>;
  onSaved: () => void;
}) {
  const field = useRef<HTMLInputElement>(null);
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    // Out of the field before the request goes, whatever comes back.
    const secret = take(field);
    void run(async () => {
      await props.send(secret);
      props.onSaved();
    });
  }

  return (
    <form class="stack" onSubmit={submit} noValidate>
      <SecretField label={props.label} hint={props.hint} inputRef={field} />
      <ErrorAlert message={error} />
      <div class="actions">
        <Button type="submit" primary disabled={busy}>
          Save
        </Button>
      </div>
    </form>
  );
}

function NeedField(props: {
  need: Need;
  presets: Preset[] | null;
  presetsError: string | null;
  onSaved: () => void;
}) {
  const { need, onSaved } = props;
  if (need.kind === "model_key") {
    const preset = props.presets?.find((p) => p.id === need.preset);
    if (preset !== undefined) {
      return (
        <KeyField
          preset={preset}
          keySet={false}
          usedBy={["triage", "digest"]}
          onChanged={(keySet) => {
            if (keySet) onSaved();
          }}
        />
      );
    }
    if (props.presetsError !== null) {
      return <ErrorAlert message={props.presetsError} />;
    }
    return (
      <p role="status" class="muted">
        Loading the provider.
      </p>
    );
  }
  const kind = channelKind(need);
  if (need.kind === "channel" && need.id !== null && kind !== null) {
    const id = need.id;
    return (
      <AddressForm
        kind={kind}
        label="Save"
        save={async (body) => {
          await api(
            "PUT",
            `/api/settings/notifications/channels/${String(id)}/address`,
            body,
          );
        }}
        onSaved={onSaved}
      />
    );
  }
  if (need.kind === "home_assistant" && need.id !== null) {
    const id = need.id;
    return (
      <SecretSave
        label="Token"
        hint="A long-lived access token of the Home Assistant user made for Panoptes."
        send={(token) =>
          api("PUT", `/api/sources/${String(id)}/token`, { token })
        }
        onSaved={onSaved}
      />
    );
  }
  if (need.kind === "heartbeat") {
    return (
      <SecretSave
        label="Heartbeat address"
        hint="The address your monitor gave you, starting with http:// or https://."
        send={(url) => api("PUT", "/api/settings/heartbeat", { url })}
        onSaved={onSaved}
      />
    );
  }
  if (need.kind === "host") return <p class="hint">{WAITING}</p>;
  return null;
}

function NeedRow(props: {
  need: Need;
  saved: boolean;
  presets: Preset[] | null;
  presetsError: string | null;
  onSaved: () => void;
}) {
  const { need } = props;
  const nameId = useId();
  return (
    <li class="channel need" aria-labelledby={nameId}>
      <div class="channel-head">
        <b id={nameId} class="channel-name">
          {need.name}
        </b>
        {kindWords(need) !== need.name && (
          <span class="tag">{kindWords(need)}</span>
        )}
      </div>
      {need.address != null && (
        <p class="hint">
          {need.kind === "host" ? "At " : "Sent to "}
          <span class="mono">{need.address}</span>
        </p>
      )}
      <p role="status" aria-live="polite" class="result notice ok">
        {props.saved ? savedWords(need) : null}
      </p>
      {!props.saved && (
        <NeedField
          need={need}
          presets={props.presets}
          presetsError={props.presetsError}
          onSaved={props.onSaved}
        />
      )}
    </li>
  );
}

export function StillNeedsSecret(props: {
  needs: Need[] | null;
  notice: string | null;
  onDone: () => void;
  // Offered when the step was reached because the hub was not fresh, which an
  // owner who began from scratch and then chose Restore also sees.
  onBack?: () => void;
}) {
  const [needs, setNeeds] = useState<Need[] | null>(props.needs);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [presets, setPresets] = useState<Preset[] | null>(null);
  const [presetsError, setPresetsError] = useState<string | null>(null);
  const [saved, setSaved] = useState<Set<string>>(new Set());
  const finishing = useAction();
  const id = useId();

  // Read when the step opens after a reload, where the restore's own answer is gone.
  useEffect(() => {
    if (props.needs !== null) return undefined;
    let live = true;
    api<{ needs: Need[] }>("GET", "/api/setup/restore/needs").then(
      (body) => {
        if (live) setNeeds(body.needs);
      },
      (failed: unknown) => {
        if (live) setLoadError(messageOf(failed));
      },
    );
    return () => {
      live = false;
    };
  }, []);

  const wantsKey = needs?.some((n) => n.kind === "model_key") ?? false;
  useEffect(() => {
    if (!wantsKey) return undefined;
    let live = true;
    api<{ presets: Preset[] }>("GET", "/api/settings/presets").then(
      (body) => {
        if (live) setPresets(body.presets);
      },
      (failed: unknown) => {
        if (live) setPresetsError(messageOf(failed));
      },
    );
    return () => {
      live = false;
    };
  }, [wantsKey]);

  function finish() {
    void finishing.run(async () => {
      await api("POST", "/api/setup/finish");
      props.onDone();
    });
  }

  const left =
    needs?.filter((n) => n.kind !== "host" && !saved.has(needKey(n))).length ??
    0;
  return (
    <section class="setup-step surface" aria-labelledby={id}>
      <StepHead
        id={id}
        title="What still needs a secret"
        lead="The file holds no password, key or token, but it does hold addresses. Check where each secret goes, then type it again here, or later on its page."
      />
      <div class="setup-body">
        {props.notice !== null && <p class="notice">{props.notice}</p>}
        {needs === null && loadError === null && (
          <p role="status" class="muted">
            Reading what still needs a secret.
          </p>
        )}
        <ErrorAlert message={loadError} />
        {needs !== null && needs.length === 0 && (
          <p class="muted">Nothing still needs a secret.</p>
        )}
        {needs !== null && needs.length > 0 && (
          <ul class="channels">
            {needs.map((need) => (
              <NeedRow
                key={needKey(need)}
                need={need}
                saved={saved.has(needKey(need))}
                presets={presets}
                presetsError={presetsError}
                onSaved={() => {
                  setSaved((was) => new Set(was).add(needKey(need)));
                }}
              />
            ))}
          </ul>
        )}
        <ErrorAlert message={finishing.error} />
      </div>
      <footer>
        {props.onBack !== undefined && (
          <Button disabled={finishing.busy} onClick={props.onBack}>
            Back
          </Button>
        )}
        {left > 0 && (
          <span class="left">
            Skip for now any you do not have to hand. Each stays off until its
            secret is typed on its page.
          </span>
        )}
        <Button primary disabled={finishing.busy} onClick={finish}>
          Finish setup
        </Button>
      </footer>
    </section>
  );
}
