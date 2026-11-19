import { useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { AuthFrame, AuthNotice } from "../brand";
import { Button, TextField, useAction } from "../ui";

type SignedIn = { csrf: string; recovery_codes_left: number };

// A code from an authenticator is six digits, perhaps with a space in the
// middle. Anything else is a recovery code.
function isRecoveryCode(code: string): boolean {
  return !/^\d{6}$/.test(code.replaceAll(/\s/g, ""));
}

export function SignIn(props: {
  notice?: string | undefined;
  onSignedIn: (recoveryCodesLeft: number | null) => void;
}) {
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [code, setCode] = useState("");
  const [recovery, setRecovery] = useState(false);
  const codePart = useRef<HTMLDivElement>(null);
  const { busy, error, run } = useAction();
  const heading = useId();

  function submit(event: Event) {
    event.preventDefault();
    void run(async () => {
      try {
        const answer = await api<SignedIn>("POST", "/api/auth/sign-in", {
          username,
          password,
          code,
        });
        props.onSignedIn(
          isRecoveryCode(code) ? answer.recovery_codes_left : null,
        );
      } catch (refused) {
        // The password and code are for one attempt only.
        setPassword("");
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
    <AuthFrame title="Sign in">
      <form aria-labelledby={heading} onSubmit={submit}>
        <h1 id={heading}>Sign in</h1>
        {props.notice !== undefined && (
          <AuthNotice message={props.notice} role="status" />
        )}
        <AuthNotice message={error} />
        <div class="part">
          <TextField
            label="User name"
            value={username}
            onInput={setUsername}
            autocomplete="username"
            required
          />
          <TextField
            label="Password"
            type="password"
            value={password}
            onInput={setPassword}
            autocomplete="current-password"
            required
          />
        </div>
        <hr class="rule" aria-hidden="true" />
        <div class="part" ref={codePart}>
          <TextField
            label={recovery ? "Recovery code" : "Code from your authenticator"}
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
          <button type="button" class="linkbtn" onClick={swap}>
            {recovery
              ? "Use your authenticator instead"
              : "Use a recovery code instead"}
          </button>
        </div>
        <Button type="submit" primary block disabled={busy}>
          Sign in
        </Button>
      </form>
    </AuthFrame>
  );
}
