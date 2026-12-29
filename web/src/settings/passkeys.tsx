import type { Ref } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { kept } from "../kept";
import { readWithin } from "../limit";
import { create, get, passkeysWork } from "../auth/webauthn";
import { clock } from "../format";
import { TextField } from "../fields";
import { Button, ErrorAlert, useAction } from "../ui";
import { ConfirmBox, RowButton, SecretField, take } from "./channels";
import { CODE_LABEL, FactorField, takeFactor } from "./factor";
import { Section, Waiting, useRead } from "./parts";
import { PASSKEYS } from "./paths";

// The hub's own sentence for a hostname that cannot hold passkeys. The list
// does not carry it, so it is kept here word for word.
export const PASSKEYS_UNAVAILABLE =
  "Passkeys need the hub served over HTTPS at a hostname, such as through a reverse proxy.";
// The one refusal at Save that leaves the ceremony's challenge unspent, kept
// word for word as the hub says it.
const NAME_RULE = "A passkey's name is 1 to 60 characters.";
const NO_BROWSER = "This browser cannot make passkeys.";
const LAST_ONE =
  "That was your last passkey. You sign in with your password and code, as before.";

type Passkey = {
  id: number;
  name: string;
  created_ms: number;
  last_used_ms: number | null;
  here: boolean;
};

type Listed = { passkeys: Passkey[]; possible: boolean };
type Started = { challenge_id: string; options: unknown };

// What the browser says it is, for a name the owner can accept as it stands.
// An iPad asks for the desktop site and calls itself a Mac, with a screen to
// touch, so a Mac with touch points is not offered as a Mac.
export function suggestedName(userAgent: string, touchPoints: number): string {
  if (/iPhone/.test(userAgent)) return "iPhone";
  if (/Macintosh/.test(userAgent) && touchPoints <= 1) return "Mac";
  return "Passkey";
}

function AddPasskey(props: {
  // The session was opened by the proxy, so a code or another passkey stands
  // in for the password.
  proxy: boolean;
  // Another passkey made at this address, which may be that proof.
  canPasskey: boolean;
  onAdded: (passkey: Passkey) => void;
  onCancel: () => void;
}) {
  const password = useRef<HTMLInputElement>(null);
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);
  // Held between the ceremony and the name; neither is secret once made.
  const [made, setMade] = useState<{
    challenge: string;
    credential: unknown;
  } | null>(null);
  const [name, setName] = useState(() =>
    suggestedName(navigator.userAgent, navigator.maxTouchPoints),
  );
  const { busy, error, run } = useAction();

  function begin(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      let confirmed: object;
      if (props.proxy) {
        const factor = await takeFactor(code, withPasskey);
        // Cancelled: the owner's choice, so nothing is said.
        if (factor === null) return;
        confirmed = factor;
      } else {
        confirmed = { password: take(password) };
      }
      const started = await api<Started>(
        "POST",
        "/api/account/passkeys/options",
        confirmed,
      );
      const credential = await create(started.options);
      // Cancelled: the owner's choice, so nothing is said.
      if (credential === null) return;
      setMade({ challenge: started.challenge_id, credential });
    });
  }

  function save(event: Event) {
    event.preventDefault();
    if (busy || made === null) return;
    void run(async () => {
      let added: Passkey;
      try {
        added = await api<Passkey>("POST", "/api/account/passkeys", {
          challenge_id: made.challenge,
          credential: made.credential,
          name,
        });
      } catch (refused) {
        // Any other refusal has spent the challenge, so a second Save could
        // only be refused again: the owner starts over, told why.
        if (!(refused instanceof ApiError && refused.detail === NAME_RULE)) {
          setMade(null);
        }
        throw refused;
      }
      props.onAdded(added);
    });
  }

  if (made !== null) {
    return (
      <ConfirmBox
        key="name"
        title="Name your passkey"
        onCancel={props.onCancel}
      >
        <form class="set-stack" onSubmit={save}>
          <TextField
            label="Name"
            value={name}
            onInput={setName}
            hint="So that you can tell your passkeys apart."
          />
          <ErrorAlert message={error} />
          <div class="set-acts">
            <Button type="submit" primary disabled={busy}>
              Save passkey
            </Button>
            <Button onClick={props.onCancel}>Cancel</Button>
          </div>
        </form>
      </ConfirmBox>
    );
  }
  return (
    <ConfirmBox key="password" title="Add a passkey" onCancel={props.onCancel}>
      <form class="set-stack" onSubmit={begin}>
        {props.proxy ? (
          <>
            <FactorField
              inputRef={code}
              withPasskey={withPasskey}
              canPasskey={props.canPasskey}
              action="Continue"
              onSwitch={() => {
                setWithPasskey(!withPasskey);
              }}
            />
            <p class="set-note">
              Your device then asks for the passkey it will keep.
            </p>
          </>
        ) : (
          <SecretField
            label="Password"
            inputRef={password}
            hint="Your device then asks for the passkey it will keep."
          />
        )}
        <ErrorAlert message={error} />
        <div class="set-acts">
          <Button type="submit" primary disabled={busy}>
            Continue
          </Button>
          <Button onClick={props.onCancel}>Cancel</Button>
        </div>
      </form>
    </ConfirmBox>
  );
}

function RenameForm(props: {
  passkey: Passkey;
  onRenamed: (passkey: Passkey) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(props.passkey.name);
  const { busy, error, run } = useAction();

  function save(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      props.onRenamed(
        await api<Passkey>(
          "PATCH",
          `/api/account/passkeys/${String(props.passkey.id)}`,
          {
            name,
          },
        ),
      );
    });
  }

  return (
    <form class="set-stack" onSubmit={save}>
      <TextField label="Name" value={name} onInput={setName} />
      <ErrorAlert message={error} />
      <div class="set-acts">
        <Button type="submit" primary disabled={busy}>
          Save name
        </Button>
        <Button onClick={props.onCancel}>Cancel</Button>
      </div>
    </form>
  );
}

function RemoveForm(props: {
  passkey: Passkey;
  // Another passkey made at this address, which may stand in for the code.
  usePasskey: boolean;
  // A session the proxy opened gives a code or a passkey and no password.
  proxy: boolean;
  onRemoved: (left: number) => void;
  onCancel: () => void;
}) {
  const password = useRef<HTMLInputElement>(null);
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);
  const { busy, error, run } = useAction();

  function remove(event: Event) {
    event.preventDefault();
    if (busy) return;
    const path = `/api/account/passkeys/${String(props.passkey.id)}/remove`;
    void run(async () => {
      if (withPasskey) {
        const started = await api<Started>(
          "POST",
          "/api/auth/passkey/options",
          { purpose: "confirm", except: props.passkey.id },
        );
        const credential = await get(started.options);
        // Cancelled: what was typed stays for the next try.
        if (credential === null) return;
        const answer = await api<{ left: number }>("POST", path, {
          ...(props.proxy ? {} : { password: take(password) }),
          passkey: { challenge_id: started.challenge_id, credential },
        });
        props.onRemoved(answer.left);
        return;
      }
      const answer = await api<{ left: number }>("POST", path, {
        ...(props.proxy ? {} : { password: take(password) }),
        code: take(code),
      });
      props.onRemoved(answer.left);
    });
  }

  return (
    <ConfirmBox
      title={`Remove ${props.passkey.name}?`}
      onCancel={props.onCancel}
    >
      <form class="set-stack" onSubmit={remove}>
        <p>
          Panoptes checks it is you first. A passkey cannot prove that for
          itself, since it may be the one you have lost.
        </p>
        {!props.proxy && <SecretField label="Password" inputRef={password} />}
        {withPasskey ? (
          <p class="set-note">
            Your device asks for another passkey when you press Remove passkey.
          </p>
        ) : (
          <SecretField label={CODE_LABEL} inputRef={code} />
        )}
        <ErrorAlert message={error} />
        <div class="set-acts">
          <Button type="submit" primary disabled={busy}>
            Remove passkey
          </Button>
          <Button onClick={props.onCancel}>Cancel</Button>
          {props.usePasskey && (
            <Button
              onClick={() => {
                setWithPasskey(!withPasskey);
              }}
            >
              {withPasskey ? "Use a code instead" : "Use a passkey instead"}
            </Button>
          )}
        </div>
      </form>
    </ConfirmBox>
  );
}

function PasskeyRow(props: {
  passkey: Passkey;
  usePasskey: boolean;
  proxy: boolean;
  onRenamed: (passkey: Passkey) => void;
  onRemoved: (left: number) => void;
}) {
  const { passkey } = props;
  const [open, setOpen] = useState<"rename" | "remove" | null>(null);
  // The buttons stay while a form is open, so that closing it can put focus
  // back on the one that opened it.
  const triggers = {
    rename: useRef<HTMLButtonElement>(null),
    remove: useRef<HTMLButtonElement>(null),
  };

  function close() {
    const was = open;
    setOpen(null);
    if (was !== null) triggers[was].current?.focus();
  }

  function toggle(which: "rename" | "remove") {
    if (open === which) close();
    else setOpen(which);
  }

  return (
    <li class="set-row">
      <div class="set-row-head">
        <span class="set-row-name">{passkey.name}</span>
      </div>
      <p class="set-row-meta">
        <span>Added {clock(passkey.created_ms)}</span>
        <span>
          {passkey.last_used_ms === null
            ? "Never used"
            : `Last used ${clock(passkey.last_used_ms)}`}
        </span>
        {!passkey.here && <span>Made at another address; it works there.</span>}
      </p>
      <div class="set-acts">
        <RowButton
          label={`Rename ${passkey.name}`}
          expanded={open === "rename"}
          disabled={open === "remove"}
          buttonRef={triggers.rename}
          onClick={() => {
            toggle("rename");
          }}
        >
          Rename
        </RowButton>
        <RowButton
          label={`Remove ${passkey.name}`}
          expanded={open === "remove"}
          disabled={open === "rename"}
          buttonRef={triggers.remove}
          onClick={() => {
            toggle("remove");
          }}
        >
          Remove
        </RowButton>
      </div>
      {open === "rename" && (
        <RenameForm
          passkey={passkey}
          onRenamed={(renamed) => {
            props.onRenamed(renamed);
            close();
          }}
          onCancel={close}
        />
      )}
      {open === "remove" && (
        <RemoveForm
          passkey={passkey}
          usePasskey={props.usePasskey}
          proxy={props.proxy}
          onRemoved={props.onRemoved}
          onCancel={close}
        />
      )}
    </li>
  );
}

export function PasskeysPanel(props: { proxy: boolean }) {
  const [listed, setListed] = useState<Listed | null>(null);
  const [adding, setAdding] = useState(false);
  const [lastGone, setLastGone] = useState(false);
  // Where focus goes once the row it was in has gone, or a form has closed.
  const addButton = useRef<HTMLButtonElement>(null);
  const listPlace = useRef<HTMLElement>(null);
  const [removals, setRemovals] = useState(0);

  useEffect(() => {
    if (removals === 0) return;
    (addButton.current ?? listPlace.current)?.focus();
  }, [removals]);

  const first = useRead(
    (signal) => readWithin<Listed>(PASSKEYS, signal),
    setListed,
    () => kept<Listed>(PASSKEYS),
  );

  function change(next: (passkeys: Passkey[]) => Passkey[]) {
    setListed((was) =>
      was === null ? was : { ...was, passkeys: next(was.passkeys) },
    );
  }

  const works = passkeysWork();
  const passkeys = listed?.passkeys ?? [];

  return (
    <Section title="Passkeys">
      <div class="set-stack">
        <p class="set-words">
          A passkey signs you in with your device's own unlock, in place of a
          code from your authenticator.
        </p>
        {listed === null ? (
          <Waiting
            words="Reading your passkeys."
            error={first.error}
            onRetry={first.again}
          />
        ) : (
          <>
            {!listed.possible && (
              <p class="set-words">{PASSKEYS_UNAVAILABLE}</p>
            )}
            {listed.possible && !works && <p class="set-words">{NO_BROWSER}</p>}
            {passkeys.length === 0 ? (
              <p
                class="set-words"
                tabIndex={-1}
                ref={listPlace as Ref<HTMLParagraphElement>}
              >
                No passkeys yet. You sign in with your password and a code.
              </p>
            ) : (
              <ul
                class="set-rows"
                aria-label="Your passkeys"
                tabIndex={-1}
                ref={listPlace as Ref<HTMLUListElement>}
              >
                {passkeys.map((passkey) => (
                  <PasskeyRow
                    key={passkey.id}
                    passkey={passkey}
                    proxy={props.proxy}
                    usePasskey={
                      works &&
                      passkeys.some(
                        (other) => other.here && other.id !== passkey.id,
                      )
                    }
                    onRenamed={(renamed) => {
                      change((all) =>
                        all.map((one) =>
                          one.id === renamed.id ? renamed : one,
                        ),
                      );
                    }}
                    onRemoved={(left) => {
                      change((all) =>
                        all.filter((one) => one.id !== passkey.id),
                      );
                      setLastGone(left === 0);
                      setRemovals((count) => count + 1);
                    }}
                  />
                ))}
              </ul>
            )}
            {/* Mounted empty, so that a screen reader announces what fills it. */}
            <p role="status" aria-live="polite" class="set-said">
              {lastGone && passkeys.length === 0 ? LAST_ONE : null}
            </p>
            {listed.possible && works && (
              <div class="set-acts">
                <RowButton
                  label="Add a passkey"
                  expanded={adding}
                  buttonRef={addButton}
                  onClick={() => {
                    if (adding) {
                      setAdding(false);
                      return;
                    }
                    setLastGone(false);
                    setAdding(true);
                  }}
                >
                  Add a passkey
                </RowButton>
              </div>
            )}
            {adding && (
              <AddPasskey
                proxy={props.proxy}
                canPasskey={works && passkeys.some((one) => one.here)}
                onAdded={(added) => {
                  change((all) => [...all, added]);
                  setAdding(false);
                  addButton.current?.focus();
                }}
                onCancel={() => {
                  setAdding(false);
                  addButton.current?.focus();
                }}
              />
            )}
          </>
        )}
      </div>
    </Section>
  );
}
