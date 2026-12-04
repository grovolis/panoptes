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
// The most lines shown, the rest counted, so that a flapping host cannot fill
// the head of a page.
export const MAX_LINES = 5;

export function maintenanceHref(id: number): string {
  return `/issues?maintenance=${String(id)}&group=none`;
}

// When the maintenance began: its first event, or the window's start when
// the hub listed none.
function beganAt(window: MaintenanceWindow): number {
  if (window.events.length === 0) return window.start_ms;
  return Math.min(...window.events.map((e) => e.at_ms));
}

function lineText(window: MaintenanceWindow, now: number): string {
  const head = `${window.words} at ${clock(beganAt(window), now)} · `;
  if (!window.settled) {
    return `${head}holding alerts until ${clock(window.holds_until_ms, now)}.`;
  }
  return `${head}${plural(window.began, "issue")} began, ${count(window.stopped)} stopped.`;
}

// Read on arrival, after each of the hub's reads and when the window comes
// back into focus; a failed read keeps what was shown. The overview's week
// asks for more than the day's lines do.
export function useMaintenance(hours: number = HOURS): MaintenanceWindow[] {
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
      `/api/maintenance?hours=${String(hours)}`,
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
  }, [lastRun, focused, hours]);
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
  const more = props.windows.length - MAX_LINES;
  return (
    <>
      {props.windows.slice(0, MAX_LINES).map((w) => (
        <p key={w.id} class="maint-line">
          <span>{lineText(w, now)}</span>{" "}
          <Link href={maintenanceHref(w.id)}>Show them</Link>
        </p>
      ))}
      {more > 0 && (
        <p class="maint-line maint-more">
          {`And ${plural(more, "more maintenance window")}.`}
        </p>
      )}
    </>
  );
}

// "After the Docker upgrade on alpha", the fact a linked issue carries.
export function afterWords(ref: MaintenanceRef): string {
  return `After ${ref.words}`;
}
