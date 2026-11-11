import { useEffect, useState } from "preact/hooks";

import { fetchHealth, type Health } from "./api";
import { Link } from "./router";
import { Badge, Panel } from "./ui";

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

function healthBadge(state: HealthState) {
  switch (state.kind) {
    case "loading":
      return <Badge tone="neu">Checking</Badge>;
    case "unreachable":
      return <Badge tone="ser">Unreachable</Badge>;
    case "reported":
      return state.health.checks.database === "ok" ? (
        <Badge tone="ok">Running</Badge>
      ) : (
        <Badge tone="att">Degraded</Badge>
      );
  }
}

export function Home(props: { recoveryCodesLeft: number | null }) {
  const health = useHealth();
  const left = props.recoveryCodesLeft;
  return (
    <>
      {left !== null && left <= 3 && (
        <p class="notice">
          {recoveryNotice(left)} You can make new ones in{" "}
          <Link href="/settings/account">Account and security</Link>.
        </p>
      )}
      <Panel title="Hub">
        <div class="body verdict">
          {healthBadge(health)}
          <div>
            <p role="status" class="verdict-line">
              {describeHealth(health)}
            </p>
            {health.kind === "reported" && (
              <p class="muted">
                Version <span class="mono">{health.health.version}</span>
              </p>
            )}
          </div>
        </div>
        <p class="panel-foot">The dashboard arrives in a later version.</p>
      </Panel>
    </>
  );
}
