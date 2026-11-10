import { useEffect, useState } from "preact/hooks";

import { fetchHealth, type Health } from "./api";

type State =
  | { kind: "loading" }
  | { kind: "unreachable" }
  | { kind: "reported"; health: Health };

function describe(state: State): string {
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

export function App() {
  const [state, setState] = useState<State>({ kind: "loading" });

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

  return (
    <main>
      <h1>Panoptes</h1>
      <p role="status" class="status">
        {describe(state)}
      </p>
      {state.kind === "reported" && (
        <dl>
          <dt>Version</dt>
          <dd>{state.health.version}</dd>
        </dl>
      )}
      <p>
        Nothing is being watched yet. This build contains the foundation only.
      </p>
    </main>
  );
}
