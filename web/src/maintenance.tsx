import { useContext, useEffect, useState } from "preact/hooks";

import { api } from "./api";
import { clock, count, plural } from "./format";
import { Link } from "./router";
import { RunContext } from "./tab";

export type MaintenanceEvent = {
  kind: string;
  // Panoptes's words around names the hosts gave, so shown only as text.
  words: string;
  source_id: number;
  host: string;
  at_ms: number;
};

export type MaintenanceWindow = {
  id: number;
  start_ms: number;
  end_ms: number;
  holds_until_ms: number;
  settled: boolean;
  events: MaintenanceEvent[];
  more_events: number;
  began: number;
  stopped: number;
  still: number;
  // The lead event's words.
  words: string;
};

// What an issue row and an issue page carry of the window that explained it.
export type MaintenanceRef = { id: number; words: string };

// A line ages off once its window is a day old.
const HOURS = 24;

export function maintenanceHref(id: number): string {
  return `/issues?maintenance=${String(id)}&group=none`;
}

// When the lead event happened; it may be among the events the hub left out,
// and then the window's start is the nearest time the page has.
function leadAt(window: MaintenanceWindow): number {
  const lead = window.events.find((e) => e.words === window.words);
  return lead?.at_ms ?? window.start_ms;
}

function lineText(window: MaintenanceWindow, now: number): string {
  const head = `${window.words} at ${clock(leadAt(window), now)} · `;
  if (!window.settled) {
    return `${head}holding alerts until ${clock(window.holds_until_ms, now)}.`;
  }
  return `${head}${plural(window.began, "issue")} began, ${count(window.stopped)} stopped.`;
}

// Read on arrival, after each of the hub's reads and when the window comes
// back into focus; a failed read keeps what was shown.
export function useMaintenance(): MaintenanceWindow[] {
  const [windows, setWindows] = useState<MaintenanceWindow[]>([]);
  const run = useContext(RunContext);
  const lastRun = run?.lastMs ?? null;
  const [focused, setFocused] = useState(0);
  useEffect(() => {
    const onFocus = () => {
      setFocused((n) => n + 1);
    };
    window.addEventListener("focus", onFocus);
    return () => {
      window.removeEventListener("focus", onFocus);
    };
  }, []);
  useEffect(() => {
    const controller = new AbortController();
    api<{ windows: MaintenanceWindow[] }>(
      "GET",
      `/api/maintenance?hours=${String(HOURS)}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        if (!controller.signal.aborted) setWindows(body.windows);
      },
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [lastRun, focused]);
  return windows;
}

// One quiet line for each window, as the heartbeat line sits under the
// verdict; nothing at all when there is none.
export function MaintenanceLines(props: {
  windows: MaintenanceWindow[];
  now?: number;
}) {
  if (props.windows.length === 0) return null;
  const now = props.now ?? Date.now();
  return (
    <>
      {props.windows.map((w) => (
        <p key={w.id} class="maint-line">
          <span>{lineText(w, now)}</span>{" "}
          <Link href={maintenanceHref(w.id)}>Show them</Link>
        </p>
      ))}
    </>
  );
}

// "After the Docker upgrade on alpha", the fact a linked issue carries.
export function afterWords(ref: MaintenanceRef): string {
  return `After ${ref.words}`;
}
