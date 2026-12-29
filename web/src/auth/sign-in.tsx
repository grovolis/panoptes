import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { Gate, GateNote } from "../brand";
import { SecretField, take } from "../settings/channels";
import { TextField } from "../fields";
import { Button, useAction } from "../ui";
import { get, passkeysWork } from "./webauthn";

type SignedIn = { csrf: string; recovery_codes_left: number };

// A code from an authenticator is six digits, perhaps with a space in the
// middle. Anything else is a recovery code.
function isRecoveryCode(code: string): boolean {
  return !/^\d{6}$/.test(code.replaceAll(/\s/g, ""));
}

type Started = { challenge_id: string; options: unknown };

export function SignIn(props: {
  notice?: string | undefined;
  // Why the name the proxy vouched for was not accepted, in the hub's words.
  mismatch?: string | null | undefined;
  // The hub says a passkey exists for this address; the browser must also be
  // able to use it.
  passkey?: boolean | undefined;
  onSignedIn: (recoveryCodesLeft: number | null) => void;
}) {
  const [username, setUsername] = useState("");
  // Never in state: read from its field as the request goes, and emptied.
  const password = useRef<HTMLInputElement>(null);
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const [withPasskey, setWithPasskey] = useState(false);
  const offered = props.passkey === true && passkeysWork();
  // A switch unmounts the button that was pressed, so focus is placed by hand
  // once the other half is shown.
  const refocus = useRef<"code" | "back" | null>(null);
  const backButton = useRef<HTMLButtonElement>(null);
  const codePart = useRef<HTMLDivElement>(null);
  const { busy, error, run } = useAction();
  const heading = useId();

  useEffect(() => {
    // Only for the half that was asked for, so that the effect of an earlier
    // render, which may run late, does not spend it.
    if (withPasskey && refocus.current === "back") {
      refocus.current = null;
      backButton.current?.focus();
    } else if (!withPasskey && refocus.current === "code") {
      refocus.current = null;
      codePart.current?.querySelector("input")?.focus();
    }
  }, [withPasskey]);

  // Options come before the password is sent, so that the hub never says the
  // password was right before the second factor has been checked.
  async function ceremony(): Promise<unknown> {
    const started = await api<Started>("POST", "/api/auth/passkey/options", {
      purpose: "sign-in",
    });
    const credential = await get(started.options);
    if (credential === null) return null;
    return { challenge_id: started.challenge_id, credential };
  }

  function passkeyOnly() {
    void run(async () => {
      const passkey = await ceremony();
      // Cancelled: the owner chose that, and there is nothing to say.
      if (passkey === null) return;
      await api<SignedIn>("POST", "/api/auth/passkey/sign-in", passkey);
      // A passkey is not a recovery code, so none is spent to be warned of.
      props.onSignedIn(null);
    });
  }

  function submit(event: Event) {
    event.preventDefault();
    if (withPasskey) {
      void run(async () => {
        const passkey = await ceremony();
        if (passkey === null) return;
        // Taken after the ceremony, which may be cancelled, so that the
        // password is not lost to a cancelled prompt.
        await api<SignedIn>("POST", "/api/auth/sign-in", {
          username,
          password: take(password),
          passkey,
        });
        props.onSignedIn(null);
      });
      return;
    }
    void run(async () => {
      try {
        const answer = await api<SignedIn>("POST", "/api/auth/sign-in", {
          username,
          password: take(password),
          code,
        });
        props.onSignedIn(
          isRecoveryCode(code) ? answer.recovery_codes_left : null,
        );
      } catch (refused) {
        // The code is for one attempt only, and `take` has emptied the password.
        setCode("");
        throw refused;
      }
    });
  }

  // The value is emptied because a six-digit code is not a recovery code and
  // the other kind would only be refused; focus follows so that typing goes on.
  function swap() {
    setRecovery(!recovery);
    setCode("");
    codePart.current?.querySelector("input")?.focus();
  }

  return (
    <Gate title="Sign in">
      <form aria-labelledby={heading} onSubmit={submit}>
        <h1 id={heading}>Sign in</h1>
        {props.notice !== undefined && (
          <GateNote message={props.notice} role="status" />
        )}
        {props.mismatch != null && (
          <GateNote message={props.mismatch} role="status" />
        )}
        <GateNote message={error} />
        {offered && (
          <>
            <Button primary block disabled={busy} onClick={passkeyOnly}>
              Sign in with a passkey
            </Button>
            <hr class="gate-rule" aria-hidden="true" />
          </>
        )}
        <div class="gate-part">
          <TextField
            label="User name"
            value={username}
            onInput={setUsername}
            autocomplete="username"
            required
          />
          <SecretField
            label="Password"
            inputRef={password}
            autocomplete="current-password"
            required
          />
        </div>
        <hr class="gate-rule" aria-hidden="true" />
        <div class="gate-part" ref={codePart}>
          {withPasskey ? (
            <>
              <p class="hint">
                Your device asks for your passkey when you press Sign in.
              </p>
              <button
                type="button"
                class="gate-link"
                ref={backButton}
                onClick={() => {
                  refocus.current = "code";
                  setWithPasskey(false);
                }}
              >
                Use a code instead
              </button>
            </>
          ) : (
            <>
              <TextField
                label={
                  recovery ? "Recovery code" : "Code from your authenticator"
                }
                hint={
                  recovery
                    ? "One of the codes you saved when you set up Panoptes. Each works once."
                    : "The six digits your authenticator app shows for Panoptes."
                }
                value={code}
                onInput={setCode}
                inputmode={recovery ? "text" : "numeric"}
                autocomplete={recovery ? "off" : "one-time-code"}
                required
              />
              <button type="button" class="gate-link" onClick={swap}>
                {recovery
                  ? "Use your authenticator instead"
                  : "Use a recovery code instead"}
              </button>
              {offered && (
                <button
                  type="button"
                  class="gate-link"
                  onClick={() => {
                    setCode("");
                    refocus.current = "back";
                    setWithPasskey(true);
                  }}
                >
                  Use a passkey instead
                </button>
              )}
            </>
          )}
        </div>
        <Button type="submit" primary={!offered} block disabled={busy}>
          Sign in
        </Button>
      </form>
    </Gate>
  );
}
