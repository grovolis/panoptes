import { useEffect, useState } from "preact/hooks";

import { fetchHealth, type Health } from "./api";

export type HealthState =
  | { kind: "loading" }
  | { kind: "unreachable" }
  | { kind: "reported"; health: Health };

export function describeHealth(state: HealthState): string {
  switch (state.kind) {
    case "loading":
      return "Checking the hub";
    case "unreachable":
      return "The hub is not responding";
    case "reported":
      return state.health.checks.database === "ok"
        ? "The hub is running"
        : "The hub is running, but its database is unavailable";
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
