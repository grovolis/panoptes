import { useState } from "preact/hooks";

import { api } from "../api";
import { RecoveryCodes } from "../recovery-codes";
import { Button, ErrorAlert, TextField, useAction } from "../ui";

function ChangePassword() {
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [done, setDone] = useState(false);
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    setDone(false);
    void run(async () => {
      await api("POST", "/api/account/password", {
        current_password: current,
        new_password: next,
      });
      setCurrent("");
      setNext("");
      setDone(true);
    });
  }

  return (
    <form onSubmit={submit}>
      <h3>Change password</h3>
      <TextField
        label="Current password"
        type="password"
        value={current}
        onInput={setCurrent}
        autocomplete="current-password"
        required
      />
      <TextField
        label="New password"
        type="password"
        value={next}
        onInput={setNext}
        autocomplete="new-password"
        hint="12 to 256 characters."
        required
      />
      <ErrorAlert message={error} />
      {done && (
        <p role="status" class="notice">
          Your password has been changed. Every other session has been signed
          out.
        </p>
      )}
      <div class="actions">
        <Button type="submit" primary disabled={busy}>
          Change password
        </Button>
      </div>
    </form>
  );
}

function NewRecoveryCodes() {
  const [password, setPassword] = useState("");
  const [codes, setCodes] = useState<string[] | null>(null);
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    setCodes(null);
    void run(async () => {
      const made = await api<{ recovery_codes: string[] }>(
        "POST",
        "/api/account/recovery-codes",
        { password },
      );
      setPassword("");
      setCodes(made.recovery_codes);
    });
  }

  return (
    <form onSubmit={submit}>
      <h3>New recovery codes</h3>
      <p>Makes ten new codes to replace the ones you have.</p>
      <TextField
        label="Password"
        type="password"
        value={password}
        onInput={setPassword}
        autocomplete="current-password"
        required
      />
      <ErrorAlert message={error} />
      <div class="actions">
        <Button type="submit" disabled={busy}>
          Make new recovery codes
        </Button>
      </div>
      {codes !== null && (
        <>
          <p>
            These are shown only now. Your earlier codes no longer work, so keep
            these somewhere safe.
          </p>
          <RecoveryCodes codes={codes} />
        </>
      )}
    </form>
  );
}

function SignOut(props: { onLeave: () => void }) {
  const { busy, error, run } = useAction();
  function leave(path: string) {
    void run(async () => {
      await api("POST", path);
      props.onLeave();
    });
  }
  return (
    <div>
      <h3>Sign out</h3>
      <ErrorAlert message={error} />
      <div class="actions">
        <Button
          disabled={busy}
          onClick={() => {
            leave("/api/auth/sign-out");
          }}
        >
          Sign out
        </Button>
        <Button
          disabled={busy}
          onClick={() => {
            leave("/api/auth/sign-out-everywhere");
          }}
        >
          Sign out everywhere
        </Button>
      </div>
    </div>
  );
}

export function AccountSettings(props: { onLeave: () => void }) {
  return (
    <section>
      <h2>Account and security</h2>
      <ChangePassword />
      <NewRecoveryCodes />
      <SignOut onLeave={props.onLeave} />
    </section>
  );
}
