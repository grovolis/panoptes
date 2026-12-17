import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { longDate } from "../format";
import { kept, readKept } from "../kept";
import { Link, navigate, useQuery } from "../router";
import {
  Button,
  ErrorAlert,
  Held,
  messageOf,
  Seg,
  Select,
  State,
  useTitle,
} from "../ui";
import {
  addressOf,
  type Choice,
  choiceOf,
  type EventRow,
  eventRow,
  eventsPath,
  type EventsBody,
  groupOf,
  headingOf,
  KINDS,
  type KindChoice,
  ledeOf,
  type Range,
  RANGES,
  type TimelineEvent,
} from "./model";

// The hosts the owner can choose between, as the Hosts page lists them.
export const HOSTS_READ = "/api/sources";

type Host = { id: number; name: string; enabled: boolean };

// The first page of the timeline as the address chooses it, for reading the
// page ahead of the click that opens it.
export function timelineFirstReads(query: URLSearchParams): string[] {
  return [eventsPath(choiceOf(query), Date.now()), HOSTS_READ];
}

type Read = {
  events: TimelineEvent[];
  next: string | null;
  keptSince: number | null;
};

function useEvents(choice: Choice) {
  const path = eventsPath(choice, Date.now());
  const [had] = useState(() => kept<EventsBody>(path));
  const [read, setRead] = useState<Read | null>(
    had === undefined
      ? null
      : { events: had.events, next: had.next, keptSince: had.kept_since_ms },
  );
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(0);

  async function first() {
    const mine = ++live.current;
    setBusy(true);
    try {
      const found = await readKept<EventsBody>(path);
      if (mine !== live.current) return;
      setRead({
        events: found.events,
        next: found.next,
        keptSince: found.kept_since_ms,
      });
      setError(null);
    } catch (failed) {
      if (mine === live.current) setError(messageOf(failed));
    } finally {
      if (mine === live.current) setBusy(false);
    }
  }

  async function earlier() {
    if (read?.next === null || read === null) return;
    const mine = live.current;
    setBusy(true);
    try {
      // Only the first page is kept: an earlier one is read on the owner's ask.
      const found = await api<EventsBody>(
        "GET",
        eventsPath(choice, Date.now(), read.next),
      );
      if (mine !== live.current) return;
      setRead({
        events: [...read.events, ...found.events],
        next: found.next,
        keptSince: found.kept_since_ms,
      });
      setError(null);
    } catch (failed) {
      if (mine === live.current) setError(messageOf(failed));
    } finally {
      if (mine === live.current) setBusy(false);
    }
  }

  useEffect(() => {
    const fresh = kept<EventsBody>(path);
    setRead(
      fresh === undefined
        ? null
        : {
            events: fresh.events,
            next: fresh.next,
            keptSince: fresh.kept_since_ms,
          },
    );
    void first();
    return () => {
      live.current += 1;
    };
  }, [path]);

  return { read, error, busy, first, earlier };
}

function useHosts(): Host[] {
  const [hosts, setHosts] = useState<Host[]>(
    () => kept<{ sources: Host[] }>(HOSTS_READ)?.sources ?? [],
  );
  useEffect(() => {
    let live = true;
    readKept<{ sources: Host[] }>(HOSTS_READ).then(
      (found) => {
        if (live) setHosts(found.sources);
      },
      () => {
        // The choice of host is offered from what is known; the list reads
        // without it.
      },
    );
    return () => {
      live = false;
    };
  }, []);
  return hosts;
}

function Row(props: { row: EventRow; together: boolean }) {
  const { row } = props;
  const [open, setOpen] = useState(false);
  const time = new Date(row.atMs);
  const hhmm = `${String(time.getHours()).padStart(2, "0")}:${String(time.getMinutes()).padStart(2, "0")}`;
  return (
    <li class={open ? "evt-row open" : "evt-row"}>
      <span class="evt-time">{hhmm}</span>
      <div class="evt-body">
        <button
          type="button"
          class="evt-head"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          <State kind={row.kind}>{row.word}</State>
          <span class="evt-name">{row.name}</span>
          {row.where !== null && <span class="evt-where">{row.where}</span>}
          {(row.now !== null || props.together) && (
            <span class={row.nowNeeds ? "evt-now needs" : "evt-now"}>
              {[row.now, props.together ? "Began together" : null]
                .filter((words) => words !== null)
                .join(". ")}
            </span>
          )}
        </button>
        {open && (
          <div class="evt-more">
            {row.detail !== null && <p>{row.detail}</p>}
            {row.steps.length > 0 && (
              <ul class="evt-steps">
                {row.steps.map((step) => (
                  <li key={step}>{step}</li>
                ))}
              </ul>
            )}
            {row.links.length > 0 && (
              <p class="acts">
                {row.links.map((link, at) => (
                  <Link
                    key={link.href}
                    class={at === 0 ? "btn primary" : "btn"}
                    href={link.href}
                  >
                    {link.words}
                  </Link>
                ))}
              </p>
            )}
          </div>
        )}
      </div>
    </li>
  );
}

function Groups(props: { rows: EventRow[]; now: number }) {
  // A story's members that began in one millisecond say so in place.
  const counted = new Map<string, number>();
  for (const row of props.rows) {
    if (row.storyId === null) continue;
    const key = `${String(row.storyId)}:${String(row.atMs)}`;
    counted.set(key, (counted.get(key) ?? 0) + 1);
  }
  const groups: { name: string; rows: EventRow[] }[] = [];
  for (const row of props.rows) {
    const name = groupOf(row.atMs, props.now);
    const last = groups.at(-1);
    if (last?.name === name) last.rows.push(row);
    else groups.push({ name, rows: [row] });
  }
  return (
    <>
      {groups.map((group) => (
        <section key={group.name} class="evt-group" aria-label={group.name}>
          <h2 class="evt-group-name">{group.name}</h2>
          <ol class="evt-rows">
            {group.rows.map((row) => (
              <Row
                key={row.key}
                row={row}
                together={
                  row.storyId !== null &&
                  (counted.get(`${String(row.storyId)}:${String(row.atMs)}`) ??
                    0) > 1
                }
              />
            ))}
          </ol>
        </section>
      ))}
    </>
  );
}

export function TimelinePage() {
  const query = useQuery();
  const choice = choiceOf(query);
  const { read, error, busy, first, earlier } = useEvents(choice);
  const hosts = useHosts();
  const now = Date.now();
  const heading = headingOf(choice.range, now);
  useTitle("Timeline");

  const choose = (change: Partial<Choice>) => {
    navigate(addressOf({ ...choice, ...change }), { replace: true });
  };
  const rows =
    read?.events.flatMap((event, at) => {
      const row = eventRow(event, at);
      return row === null ? [] : [row];
    }) ?? [];
  const filtered = choice.host !== null || choice.kind !== "all";
  const serviceName =
    choice.service === null
      ? null
      : (read?.events.find((e) => e.stream?.id === choice.service)?.stream
          ?.name ?? "one service");

  return (
    <div class="evt">
      <header class="evt-top">
        <div>
          <h1>{heading}</h1>
          <p class="evt-lede">
            {read === null
              ? "\u00a0"
              : rows.length === 0
                ? "Nothing to list yet."
                : ledeOf(rows, read.next !== null, choice.range)}
          </p>
        </div>
        <Seg<Range>
          label="How far back"
          value={choice.range}
          options={RANGES}
          onChange={(range) => {
            choose({ range });
          }}
        />
      </header>
      <div class="evt-tools">
        <Seg<KindChoice>
          label="Kind of event"
          value={choice.kind}
          options={KINDS}
          onChange={(kind) => {
            choose({ kind });
          }}
        />
        <label class="evt-pick">
          Host
          <Select
            value={choice.host === null ? "" : String(choice.host)}
            onChange={(event) => {
              const value = (event.target as HTMLSelectElement).value;
              choose({
                host: value === "" ? null : Number(value),
                service: null,
              });
            }}
          >
            <option value="">All hosts</option>
            {hosts
              .filter((host) => host.enabled || host.id === choice.host)
              .map((host) => (
                <option key={host.id} value={String(host.id)}>
                  {host.name}
                </option>
              ))}
          </Select>
        </label>
        {serviceName !== null && (
          <p class="evt-service">
            {`Only ${serviceName}. `}
            <Link href={addressOf({ ...choice, service: null })}>
              Show the whole host
            </Link>
          </p>
        )}
      </div>
      {read === null ? (
        error === null ? (
          <Held words="Reading what happened." count={8} shape="row" />
        ) : (
          <div class="evt-failed">
            <ErrorAlert message={error} />
            <Button
              onClick={() => {
                void first();
              }}
            >
              Try again
            </Button>
          </div>
        )
      ) : rows.length === 0 ? (
        <p class="evt-none">
          {filtered
            ? "Nothing of that kind happened there in this time."
            : choice.range === "today"
              ? "Nothing has happened today."
              : "Nothing happened in this time."}
        </p>
      ) : (
        <>
          <Groups rows={rows} now={now} />
          <div class="evt-foot">
            <ErrorAlert message={error} />
            {read.next !== null ? (
              <Button
                disabled={busy}
                onClick={() => {
                  void earlier();
                }}
              >
                Earlier
              </Button>
            ) : (
              read.keptSince !== null &&
              choice.range !== "today" &&
              choice.range !== "7d" && (
                <p class="sub">{`Panoptes keeps what happened since ${longDate(read.keptSince, now)}.`}</p>
              )
            )}
          </div>
        </>
      )}
    </div>
  );
}
