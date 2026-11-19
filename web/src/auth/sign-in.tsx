import { useState } from "preact/hooks";

import { api } from "../api";
import { Bare } from "../shell";
import { Button, ErrorAlert, TextField, useAction, useTitle } from "../ui";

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
  const { busy, error, run } = useAction();
  useTitle("Sign in");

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

  return (
    <Bare>
      <main class="narrow">
        <div class="page-head">
          <h1>Sign in</h1>
        </div>
        {props.notice !== undefined && (
          <p class="notice neutral" role="status">
            {props.notice}
          </p>
        )}
        <form class="sign-in surface" aria-label="Sign in" onSubmit={submit}>
          <div class="sign-in-fields">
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
            <TextField
              label="Code from your authenticator, or a recovery code"
              value={code}
              onInput={setCode}
              autocomplete="one-time-code"
              required
            />
            <ErrorAlert message={error} />
          </div>
          <div class="sign-in-foot">
            <Button type="submit" primary disabled={busy}>
              Sign in
            </Button>
          </div>
        </form>
      </main>
    </Bare>
  );
}
