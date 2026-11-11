import { useEffect, useState } from "preact/hooks";

import { fetchHealth, type Health } from "./api";
import { AccountSettings } from "./settings/account";
import { Watching } from "./settings/watching";
import { Button } from "./ui";

type HealthState =
  | { kind: "loading" }
  | { kind: "unreachable" }
  | { kind: "reported"; health: Health };

export function describeHealth(state: HealthState): string {
  switch (state.kind) {
    case "loading":
      return "Checking the hub";
    case "unreachable":
      return "Hub is not responding";
    case "reported":
      return state.health.checks.database === "ok"
        ? "Hub is running"
        : "Hub is running, but its database is unavailable";
  }
}

export function useHealth(): HealthState {
  const [state, setState] = useState<HealthState>({ kind: "loading" });
  useEffect(() => {
    let current = true;
    fetchHealth().then(
      (health) => {
        if (current) setState({ kind: "reported", health });
      },
      () => {
        if (current) setState({ kind: "unreachable" });
      },
    );
    return () => {
      current = false;
    };
  }, []);
  return state;
}

function recoveryNotice(left: number): string {
  if (left === 0) return "You have no recovery codes left.";
  const noun = left === 1 ? "code" : "codes";
  return `You have ${String(left)} recovery ${noun} left.`;
}

type View = "home" | "account" | "watching";

export function Home(props: {
  recoveryCodesLeft: number | null;
  onLeave: () => void;
}) {
  const [view, setView] = useState<View>("home");
  const health = useHealth();

  if (view !== "home") {
    return (
      <>
        <Button
          onClick={() => {
            setView("home");
          }}
        >
          Back
        </Button>
        {view === "account" ? (
          <AccountSettings onLeave={props.onLeave} />
        ) : (
          <Watching />
        )}
      </>
    );
  }

  const low = props.recoveryCodesLeft !== null && props.recoveryCodesLeft <= 3;
  return (
    <>
      {low && props.recoveryCodesLeft !== null && (
        <p class="notice">
          {recoveryNotice(props.recoveryCodesLeft)} You can make new ones under
          Account and security.
        </p>
      )}
      <p role="status" class="status">
        {describeHealth(health)}
      </p>
      {health.kind === "reported" && (
        <dl>
          <dt>Version</dt>
          <dd>{health.health.version}</dd>
        </dl>
      )}
      <p>The dashboard arrives in a later version.</p>
      <div class="menu">
        <Button
          onClick={() => {
            setView("account");
          }}
        >
          Account and security
        </Button>
        <Button
          onClick={() => {
            setView("watching");
          }}
        >
          Watching
        </Button>
      </div>
    </>
  );
}
