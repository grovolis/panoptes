import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { useToast } from "../toast";
import { Button, ErrorAlert, messageOf, Panel } from "../ui";

type Hours = {
  id: number;
  scope: "source" | "stream";
  source_id: number;
  stream_id: number | null;
  name: string;
  host: string;
  // Monday is bit 0.
  weekdays: number;
  start_minute: number;
  minutes: number;
  origin: "owner" | "suggestion";
};

type Listing = { zone: string; quiet_hours: Hours[] };

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; listing: Listing };

const DAYS = [
  "Mondays",
  "Tuesdays",
  "Wednesdays",
  "Thursdays",
  "Fridays",
  "Saturdays",
  "Sundays",
];

const ALL_DAYS = 0b1111111;

const STALE =
  "The quiet hours could not be read again, so this list may be out of date.";

const NONE_YET =
  "No quiet hours yet. Panoptes suggests them when a stream's problems keep to a regular time.";

function days(weekdays: number): string {
  if (weekdays === ALL_DAYS) return "Every day";
  const named = DAYS.filter((_, bit) => (weekdays >> bit) & 1);
  const last = named.pop();
  if (last === undefined) return "";
  return named.length === 0 ? last : `${named.join(", ")} and ${last}`;
}

function clock(minute: number): string {
  const day = minute % 1440;
  const two = (n: number) => String(n).padStart(2, "0");
  return `${two(Math.floor(day / 60))}:${two(day % 60)}`;
}

// Hours that run past midnight end on the next day's clock, so the end time
// simply wraps.
function span(hours: Hours): string {
  return `${days(hours.weekdays)} ${clock(hours.start_minute)}–${clock(hours.start_minute + hours.minutes)}`;
}

// `version` changes when something else on the page may have added or removed
// quiet hours, such as an accepted suggestion or its undoing.
export function QuietHours(props: { version: number }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [error, setError] = useState<string | null>(null);
  const [stale, setStale] = useState(false);
  const [busy, setBusy] = useState(false);
  const toast = useToast();
  const live = useRef(true);
  // Only the latest read may show its list: one that began before another, or
  // before a removal, holds what the page has since moved past.
  const latest = useRef(0);
  const removes = useRef(new Map<number, HTMLButtonElement>());
  const empty = useRef<HTMLParagraphElement>(null);
  const focusAfter = useRef<number | "empty" | null>(null);

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") empty.current?.focus();
    else removes.current.get(target)?.focus();
  });

  async function load(quiet = false) {
    const call = ++latest.current;
    if (!quiet) setShown({ kind: "loading" });
    try {
      const listing = await api<Listing>("GET", "/api/quiet-hours");
      if (!live.current || call !== latest.current) return;
      setShown({ kind: "shown", listing });
      setStale(false);
    } catch (caught) {
      if (!live.current || call !== latest.current) return;
      if (quiet) setStale(true);
      else setShown({ kind: "failed", message: messageOf(caught) });
    }
  }

  useEffect(() => {
    live.current = true;
    // The first read shows that it is reading; a later one swaps the list in.
    void load(props.version > 0);
    return () => {
      live.current = false;
    };
  }, [props.version]);

  async function remove(hours: Hours, rows: Hours[]) {
    if (busy) return;
    const index = rows.indexOf(hours);
    const next = rows[index + 1] ?? rows[index - 1];
    setBusy(true);
    setError(null);
    try {
      await api<undefined>("DELETE", `/api/quiet-hours/${String(hours.id)}`);
      latest.current++;
      if (!live.current) return;
      focusAfter.current = next === undefined ? "empty" : next.id;
      setShown((was) =>
        was.kind === "shown"
          ? {
              kind: "shown",
              listing: {
                ...was.listing,
                quiet_hours: was.listing.quiet_hours.filter(
                  (h) => h.id !== hours.id,
                ),
              },
            }
          : was,
      );
      toast("Quiet hours removed.");
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        // A refusal means the list has moved on since it was read.
        void load(true);
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const listing = shown.kind === "shown" ? shown.listing : null;
  const rows = listing?.quiet_hours ?? [];

  return (
    <>
      <h2 class="section-head">What Panoptes has learned</h2>
      <Panel title="Quiet hours">
        {shown.kind === "loading" && (
          <p class="body muted">Reading the quiet hours.</p>
        )}
        {shown.kind === "failed" && (
          <div class="body">
            <ErrorAlert message={shown.message} />
            <div class="actions">
              <Button
                onClick={() => {
                  void load();
                }}
              >
                Try again
              </Button>
            </div>
          </div>
        )}
        {listing !== null && rows.length === 0 && (
          <p ref={empty} class="body muted" tabIndex={-1}>
            {NONE_YET}
          </p>
        )}
        {rows.length > 0 && (
          <ul class="rows offers">
            {rows.map((hours) => (
              <li key={hours.id} class="offer">
                <h3>
                  {hours.scope === "stream"
                    ? `${hours.name} on ${hours.host}`
                    : hours.name}
                </h3>
                <p>{span(hours)}</p>
                {hours.origin === "suggestion" && (
                  <p class="muted">From a suggestion you accepted.</p>
                )}
                <div class="actions">
                  <button
                    ref={(el) => {
                      if (el === null) removes.current.delete(hours.id);
                      else removes.current.set(hours.id, el);
                    }}
                    type="button"
                    class="btn"
                    aria-label={`Remove quiet hours for ${hours.name}`}
                    aria-disabled={busy ? "true" : undefined}
                    onClick={() => {
                      void remove(hours, rows);
                    }}
                  >
                    Remove
                  </button>
                </div>
              </li>
            ))}
          </ul>
        )}
        {error !== null && (
          <div class="body">
            <ErrorAlert message={error} />
          </div>
        )}
        {stale && listing !== null && (
          <div class="body">
            <ErrorAlert message={STALE} />
            <div class="actions">
              <Button
                onClick={() => {
                  void load(true);
                }}
              >
                Try again
              </Button>
            </div>
          </div>
        )}
        {listing !== null && rows.length > 0 && (
          <p class="panel-foot">
            Times are in the digest&apos;s time zone, {listing.zone}. Alerts in
            these hours wait until they end; crashes, running out of memory,
            failing health checks and losing contact alert at once.
          </p>
        )}
      </Panel>
    </>
  );
}
