import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { useToast } from "../toast";
import { Chip, ErrorAlert, messageOf } from "../ui";
import { days, times } from "./hours";
import {
  Act,
  Empty,
  Failed,
  on,
  originWords,
  Head,
  Panel,
  Reading,
  Table,
} from "./parts";
import { useRead } from "./read";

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
  origin: "owner" | "suggestion" | "trial";
};

type Listing = { zone: string; quiet_hours: Hours[] };

const STALE =
  "The quiet hours could not be read again, so this list may be out of date.";

function scopeOf(hours: Hours): string {
  return hours.scope === "stream" ? on(hours.name, hours.host) : hours.name;
}

// The times of day when a stream's or a host's alerts are held, each with
// where it came from, to remove.
export function QuietHours(props: { onChanged?: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const { shown, stale, load, change } = useRead<Listing>(
    "/api/quiet-hours",
    busy,
  );
  const toast = useToast();
  const live = useRef(true);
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

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  async function remove(hours: Hours, rows: Hours[]) {
    if (busy) return;
    const index = rows.indexOf(hours);
    const next = rows[index + 1] ?? rows[index - 1];
    setBusy(true);
    setError(null);
    try {
      await api<undefined>("DELETE", `/api/quiet-hours/${String(hours.id)}`);
      if (!live.current) return;
      focusAfter.current = next === undefined ? "empty" : next.id;
      change((was) => ({
        ...was,
        quiet_hours: was.quiet_hours.filter((h) => h.id !== hours.id),
      }));
      toast("Quiet hours removed.");
      props.onChanged?.();
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        // A refusal means the list has moved on since it was read.
        void load("after");
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const listing = shown.kind === "shown" ? shown.data : null;
  const rows = listing?.quiet_hours ?? [];

  return (
    <section class="tuning" aria-label="Quiet hours">
      <Head
        title="Quiet hours"
        note={
          <>
            Times of day when a stream&apos;s usual trouble is held and not
            alerted.
            {listing !== null &&
              ` Times are in the digest’s time zone, ${listing.zone}.`}{" "}
            Alerts in these hours wait until they end; crashes, running out of
            memory, failing health checks and losing contact alert at once.
          </>
        }
      />
      <Panel>
        {shown.kind === "loading" && (
          <Reading>Reading the quiet hours.</Reading>
        )}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {listing !== null && rows.length === 0 && (
          <Empty title="No quiet hours yet." at={empty}>
            Panoptes suggests them when a stream&apos;s problems keep to a
            regular time.
          </Empty>
        )}
        {rows.length > 0 && (
          <Table label="Quiet hours">
            <thead>
              <tr>
                <th scope="col">For</th>
                <th scope="col">Days</th>
                <th scope="col">Times</th>
                <th scope="col">From</th>
                <th scope="col">
                  <span class="sr">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((hours) => (
                <tr key={hours.id}>
                  <th scope="row">{scopeOf(hours)}</th>
                  <td>{days(hours.weekdays)}</td>
                  <td class="tu-nowrap">{times(hours)}</td>
                  <td>
                    <Chip>{originWords(hours.origin)}</Chip>
                  </td>
                  <td class="tu-do">
                    <Act
                      small
                      label={`Remove quiet hours for ${hours.name}`}
                      busy={busy}
                      at={(el) => {
                        if (el === null) removes.current.delete(hours.id);
                        else removes.current.set(hours.id, el);
                      }}
                      onClick={() => {
                        void remove(hours, rows);
                      }}
                    >
                      Remove
                    </Act>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        <ErrorAlert message={error} />
        {stale && listing !== null && (
          <Failed
            message={STALE}
            onRetry={() => {
              void load("after");
            }}
          />
        )}
      </Panel>
    </section>
  );
}
