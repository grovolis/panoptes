import { useEffect, useState } from "preact/hooks";

import { api, onSignedOut } from "./api";
import { SignIn } from "./auth/sign-in";
import { describeHealth, Home, useHealth } from "./home";
import { Wizard } from "./setup/wizard";
import { Button } from "./ui";

type AuthState = {
  account: boolean;
  signed_in: boolean;
  setup_complete: boolean;
};

type Screen =
  | { kind: "loading" }
  | { kind: "unavailable" }
  | { kind: "wizard"; from: 1 | 4 }
  | { kind: "sign-in"; notice?: string | undefined }
  | { kind: "home" };

function screenFor(state: AuthState, notice?: string): Screen {
  if (!state.account) return { kind: "wizard", from: 1 };
  if (!state.signed_in) return { kind: "sign-in", notice };
  if (!state.setup_complete) return { kind: "wizard", from: 4 };
  return { kind: "home" };
}

function Unavailable(props: { onRetry: () => void }) {
  const health = useHealth();
  // The hub answers /api/health even when it cannot read its database, which
  // is the likeliest reason for a state it could not give.
  const text =
    health.kind === "reported" && health.health.checks.database === "ok"
      ? "The hub could not say who is signed in."
      : describeHealth(health);
  return (
    <section>
      <p role="status" class="status">
        {text}
      </p>
      <div class="actions">
        <Button onClick={props.onRetry}>Try again</Button>
      </div>
    </section>
  );
}

export function App() {
  const [screen, setScreen] = useState<Screen>({ kind: "loading" });
  const [recoveryCodesLeft, setRecoveryCodesLeft] = useState<number | null>(
    null,
  );

  function load(notice?: string) {
    api<AuthState>("GET", "/api/auth/state").then(
      (state) => {
        setScreen(screenFor(state, notice));
      },
      () => {
        setScreen({ kind: "unavailable" });
      },
    );
  }

  useEffect(() => {
    onSignedOut(() => {
      load("Your session has ended. Sign in again.");
    });
    load();
  }, []);

  let body;
  switch (screen.kind) {
    case "loading":
      body = <p role="status">Checking the hub</p>;
      break;
    case "unavailable":
      body = (
        <Unavailable
          onRetry={() => {
            setScreen({ kind: "loading" });
            load();
          }}
        />
      );
      break;
    case "wizard":
      body = (
        <Wizard
          from={screen.from}
          onDone={() => {
            load();
          }}
        />
      );
      break;
    case "sign-in":
      body = (
        <SignIn
          notice={screen.notice}
          onSignedIn={(left) => {
            setRecoveryCodesLeft(left);
            load();
          }}
        />
      );
      break;
    case "home":
      body = (
        <Home
          recoveryCodesLeft={recoveryCodesLeft}
          onLeave={() => {
            setRecoveryCodesLeft(null);
            load();
          }}
        />
      );
      break;
  }

  return (
    <main>
      <h1>Panoptes</h1>
      {body}
    </main>
  );
}
