import { useState } from "preact/hooks";

import { api } from "../api";
import { RecoveryCodes } from "../recovery-codes";
import {
  Button,
  ErrorAlert,
  PASSWORDS_DIFFER,
  Panel,
  TextField,
  useAction,
} from "../ui";
import { PasskeysPanel } from "./passkeys";

function ChangePassword() {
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
      await api("POST", "/api/account/password", {
        current_password: current,
        new_password: next,
      });
      setCurrent("");
      setNext("");
      setAgain("");
      setDone(true);
    });
  }

  return (
    <Panel title="Change password">
      <form class="body stack narrow-form" onSubmit={submit}>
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
        <TextField
          label="Repeat the new password"
          type="password"
          value={again}
          onInput={setAgain}
          autocomplete="new-password"
          required
        />
        <ErrorAlert message={error} />
        {done && (
          <p role="status" class="notice ok">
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
    </Panel>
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
    <Panel title="New recovery codes">
      <form class="body stack narrow-form" onSubmit={submit}>
        <p class="muted">Makes ten new codes to replace the ones you have.</p>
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
            <p class="notice">
              These are shown only now. Your earlier codes no longer work, so
              keep these somewhere safe.
            </p>
            <RecoveryCodes codes={codes} />
          </>
        )}
      </form>
    </Panel>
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
    <Panel title="Sign out">
      <div class="body stack">
        <p class="muted">
          Signing out everywhere also ends the sessions in other browsers.
        </p>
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
    </Panel>
  );
}

export function AccountSettings(props: { onLeave: () => void }) {
  return (
    <>
      <ChangePassword />
      <NewRecoveryCodes />
      <PasskeysPanel />
      <SignOut onLeave={props.onLeave} />
    </>
  );
}
