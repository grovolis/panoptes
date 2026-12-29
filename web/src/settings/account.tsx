import { useRef, useState } from "preact/hooks";

import { api } from "../api";
import { passkeysWork } from "../auth/webauthn";
import { RecoveryCodes } from "../recovery-codes";
import { TextField } from "../fields";
import { Button, ErrorAlert, PASSWORDS_DIFFER, useAction } from "../ui";
import { FactorField, takeFactor } from "./factor";
import { Section } from "./parts";
import { PasskeysPanel } from "./passkeys";

// The hub's own sentence, kept word for word.
export const PROXY_SIGN_OUT =
  "You're signed in through your proxy. Sign out there to sign out of Panoptes.";

// How the owner got in. A session the proxy opened may not know the password,
// so it confirms with a code or a passkey instead.
export type Via = "password" | "passkey" | "proxy" | null;

// Whether the browser can offer a passkey the hub says exists for this address.
type Session = { via: Via; passkey: boolean };

function ChangePassword(props: { session: Session }) {
  const proxy = props.session.via === "proxy";
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [again, setAgain] = useState("");
  const [done, setDone] = useState(false);
  const { busy, error, setError, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    setDone(false);
    if (again !== next) {
      setError(PASSWORDS_DIFFER);
      return;
    }
    void run(async () => {
      let confirmed: object;
      if (proxy) {
        const factor = await takeFactor(code, withPasskey);
        if (factor === null) return;
        confirmed = factor;
      } else {
        confirmed = { current_password: current };
      }
      await api("POST", "/api/account/password", {
        ...confirmed,
        new_password: next,
      });
      setCurrent("");
      setNext("");
      setAgain("");
      setDone(true);
    });
  }

  return (
    <Section title="Change password">
      <form class="set-form" onSubmit={submit}>
        {!proxy && (
          <TextField
            label="Current password"
            type="password"
            value={current}
            onInput={setCurrent}
            autocomplete="current-password"
            required
          />
        )}
        <TextField
          label="New password"
          type="password"
          value={next}
          onInput={setNext}
          autocomplete="new-password"
          hint="12 to 256 characters."
          required
        />
        <TextField
          label="Repeat the new password"
          type="password"
          value={again}
          onInput={setAgain}
          autocomplete="new-password"
          required
        />
        {proxy && (
          <FactorField
            inputRef={code}
            withPasskey={withPasskey}
            canPasskey={props.session.passkey && passkeysWork()}
            action="Change password"
            onSwitch={() => {
              setWithPasskey(!withPasskey);
            }}
          />
        )}
        <ErrorAlert message={error} />
        {done && (
          <p role="status" class="set-said">
            Your password has been changed. Every other session has been signed
            out.
          </p>
        )}
        <div class="set-acts">
          <Button type="submit" primary disabled={busy}>
            Change password
          </Button>
        </div>
      </form>
    </Section>
  );
}

function NewRecoveryCodes(props: { session: Session }) {
  const proxy = props.session.via === "proxy";
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);
  const [password, setPassword] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    setCodes(null);
    void run(async () => {
      let confirmed: object;
      if (proxy) {
        const factor = await takeFactor(code, withPasskey);
        if (factor === null) return;
        confirmed = factor;
      } else {
        confirmed = { password };
      }
      const made = await api<{ recovery_codes: string[] }>(
        "POST",
        "/api/account/recovery-codes",
        confirmed,
      );
      setPassword("");
      setCodes(made.recovery_codes);
    });
  }

  return (
    <Section title="New recovery codes">
      <form class="set-form" onSubmit={submit}>
        <p class="set-words">
          Makes ten new codes to replace the ones you have.
        </p>
        {proxy ? (
          <FactorField
            inputRef={code}
            withPasskey={withPasskey}
            canPasskey={props.session.passkey && passkeysWork()}
            action="Make new recovery codes"
            onSwitch={() => {
              setWithPasskey(!withPasskey);
            }}
          />
        ) : (
          <TextField
            label="Password"
            type="password"
            value={password}
            onInput={setPassword}
            autocomplete="current-password"
            required
          />
        )}
        <ErrorAlert message={error} />
        <div class="set-acts">
          <Button type="submit" disabled={busy}>
            Make new recovery codes
          </Button>
        </div>
        {codes !== null && (
          <>
            <p class="set-said warn">
              These are shown only now. Your earlier codes no longer work, so
              keep these somewhere safe.
            </p>
            <RecoveryCodes codes={codes} />
          </>
        )}
      </form>
    </Section>
  );
}

function SignOut(props: { via: Via; onLeave: () => void }) {
  const proxy = props.via === "proxy";
  const [others, setOthers] = useState(false);
  const { busy, error, run } = useAction();
  function leave(path: string) {
    setOthers(false);
    void run(async () => {
      await api("POST", path);
      props.onLeave();
    });
  }
  // The proxy would sign this session straight back in, so it is kept and the
  // hub's own refusal is never asked for.
  function leaveOthers() {
    setOthers(false);
    void run(async () => {
      await api("POST", "/api/auth/sign-out-everywhere");
      setOthers(true);
    });
  }
  return (
    <Section title="Sign out">
      <div class="set-stack">
        {proxy ? (
          <>
            <p class="set-words">{PROXY_SIGN_OUT}</p>
            <p class="set-words">
              Signing out everywhere ends the sessions in other browsers. This
              session stays, since your proxy signed you in.
            </p>
          </>
        ) : (
          <p class="set-words">
            Signing out everywhere also ends the sessions in other browsers.
          </p>
        )}
        <ErrorAlert message={error} />
        {others && (
          <p role="status" class="set-said">
            Every other session has been signed out.
          </p>
        )}
        <div class="set-acts">
          {!proxy && (
            <Button
              disabled={busy}
              onClick={() => {
                leave("/api/auth/sign-out");
              }}
            >
              Sign out
            </Button>
          )}
          <Button
            disabled={busy}
            onClick={() => {
              if (proxy) leaveOthers();
              else leave("/api/auth/sign-out-everywhere");
            }}
          >
            Sign out everywhere
          </Button>
        </div>
      </div>
    </Section>
  );
}

export function AccountSettings(props: {
  via: Via;
  // A passkey exists for the address the page was reached at.
  passkey: boolean;
  onLeave: () => void;
}) {
  const session = { via: props.via, passkey: props.passkey };
  return (
    <>
      <ChangePassword session={session} />
      <NewRecoveryCodes session={session} />
      <PasskeysPanel proxy={props.via === "proxy"} />
      <SignOut via={props.via} onLeave={props.onLeave} />
    </>
  );
}
