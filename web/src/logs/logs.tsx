import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, localInput, precise } from "../format";
import { LEVELS, Redacted } from "../issues/issue";
import { navigate, useQuery } from "../router";
import { StreamOptions, useSources } from "../streams";
import { Badge, Button, ErrorAlert, messageOf, PageHead, Panel } from "../ui";

type Range = "15m" | "1h" | "6h" | "1d" | "custom";

type Choice = {
  stream: string;
  range: Range;
  from: number | null;
  to: number | null;
  q: string;
  live: boolean;
};

type LogEvent = {
  ts_ns: string;
  stderr: boolean;
  level: number | null;
  text: string;
};

type Answer = { events: LogEvent[]; truncated: boolean; until_ns: string };

// Each shown event carries a number of its own, since two can share a time.
type Shown = LogEvent & { n: number };

type Read =
  | { kind: "idle" }
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown" };

const MIN = 60_000;
const RANGES: [Range, string, number][] = [
  ["15m", "Last 15 minutes", 15 * MIN],
  ["1h", "Last hour", 60 * MIN],
  ["6h", "Last 6 hours", 360 * MIN],
  ["1d", "Last day", 1440 * MIN],
  ["custom", "Between two times", 0],
];
const LIMIT = 500;
const TAIL_MS = 3_000;
// The most events the page keeps while it follows a stream live.
const KEEP = 2_000;
// As on the dashboard, so that a hub that has stopped answering cannot hold
// the tail for ever.
const READ_TIMEOUT_MS = 15_000;
const MAX_FILTER = 200;

function stamp(text: string | null): number | null {
  if (text === null || !/^\d{1,15}$/.test(text)) return null;
  return Number(text);
}

function choiceOf(query: URLSearchParams): Choice {
  const stream = query.get("stream") ?? "";
  const from = stamp(query.get("from"));
  const to = stamp(query.get("to"));
  const named = query.get("range");
  const custom = from !== null && to !== null;
  const range: Range = custom
    ? "custom"
    : (RANGES.find(([r]) => r === named && r !== "custom")?.[0] ?? "15m");
  return {
    stream: /^[1-9]\d{0,15}$/.test(stream) ? stream : "",
    range,
    from: custom ? from : null,
    to: custom ? to : null,
    q: (query.get("q") ?? "").slice(0, MAX_FILTER),
    live: !custom && query.get("live") === "1",
  };
}

function address(choice: Choice): string {
  const query = new URLSearchParams();
  if (choice.stream !== "") query.set("stream", choice.stream);
  if (choice.range === "custom") {
    query.set("from", String(choice.from ?? 0));
    query.set("to", String(choice.to ?? 0));
  } else if (choice.range !== "15m") {
    query.set("range", choice.range);
  }
  if (choice.q !== "") query.set("q", choice.q);
  if (choice.live && choice.range !== "custom") query.set("live", "1");
  const search = query.toString();
  return search === "" ? "/logs" : `/logs?${search}`;
}

function windowRequest(choice: Choice): string {
  const query = new URLSearchParams();
  if (choice.range === "custom") {
    query.set("from_ms", String(choice.from ?? 0));
    query.set("to_ms", String(choice.to ?? 0));
  } else {
    const span = RANGES.find(([r]) => r === choice.range)?.[2] ?? 15 * MIN;
    query.set("from_ms", String(Date.now() - span));
  }
  if (choice.q !== "") query.set("q", choice.q);
  query.set("limit", String(LIMIT));
  return `/api/streams/${choice.stream}/logs?${query.toString()}`;
}

function tailRequest(choice: Choice, after: string): string {
  const query = new URLSearchParams({ after_ns: after });
  if (choice.q !== "") query.set("q", choice.q);
  query.set("limit", String(LIMIT));
  return `/api/streams/${choice.stream}/logs?${query.toString()}`;
}

function millis(tsNs: string): number {
  try {
    return Number(BigInt(tsNs) / 1_000_000n);
  } catch {
    return 0;
  }
}

function useHidden(): boolean {
  const [hidden, setHidden] = useState(document.hidden);
  useEffect(() => {
    const update = () => {
      setHidden(document.hidden);
    };
    document.addEventListener("visibilitychange", update);
    return () => {
      document.removeEventListener("visibilitychange", update);
    };
  }, []);
  return hidden;
}

async function read(
  path: string,
  controller: AbortController,
): Promise<Answer> {
  const timer = window.setTimeout(() => {
    controller.abort();
  }, READ_TIMEOUT_MS);
  try {
    return await api<Answer>("GET", path, undefined, controller.signal);
  } finally {
    window.clearTimeout(timer);
  }
}

function failure(caught: unknown, controller: AbortController): string {
  return controller.signal.aborted
    ? "The hub did not answer in time."
    : messageOf(caught);
}

// Reads the chosen window, then, while live, what came after it every few
// seconds; one read at a time, and none while the page is hidden.
function useLogs(choice: Choice, hidden: boolean) {
  const [state, setState] = useState<Read>({ kind: "idle" });
  const [events, setEvents] = useState<Shown[]>([]);
  const [truncated, setTruncated] = useState(false);
  const [skipped, setSkipped] = useState(false);
  const [dropped, setDropped] = useState(false);
  const [tailError, setTailError] = useState<string | null>(null);
  const [ready, setReady] = useState(false);
  const shown = useRef<Shown[]>([]);
  const until = useRef<string | null>(null);
  const busy = useRef(false);
  const reading = useRef<AbortController | null>(null);
  const numbered = useRef(0);
  const key = windowKey(choice);

  function number(found: LogEvent[]): Shown[] {
    return found.map((e) => ({ ...e, n: (numbered.current += 1) }));
  }

  function show(next: Shown[]) {
    shown.current = next;
    setEvents(next);
  }

  async function load() {
    reading.current?.abort();
    until.current = null;
    setReady(false);
    show([]);
    setTruncated(false);
    setSkipped(false);
    setDropped(false);
    setTailError(null);
    if (choice.stream === "") {
      reading.current = null;
      busy.current = false;
      setState({ kind: "idle" });
      return;
    }
    const controller = new AbortController();
    reading.current = controller;
    busy.current = true;
    setState({ kind: "loading" });
    try {
      const answer = await read(windowRequest(choice), controller);
      if (reading.current !== controller) return;
      until.current = answer.until_ns;
      show(number(answer.events));
      setTruncated(answer.truncated);
      setState({ kind: "shown" });
      setReady(true);
    } catch (caught) {
      if (reading.current !== controller) return;
      setState({ kind: "failed", message: failure(caught, controller) });
    } finally {
      if (reading.current === controller) busy.current = false;
    }
  }

  async function tail() {
    const after = until.current;
    if (busy.current || after === null) return;
    const controller = new AbortController();
    reading.current = controller;
    busy.current = true;
    try {
      const answer = await read(tailRequest(choice, after), controller);
      if (reading.current !== controller) return;
      until.current = answer.until_ns;
      setTailError(null);
      if (answer.truncated) setSkipped(true);
      if (answer.events.length > 0) {
        const all = [...shown.current, ...number(answer.events)];
        if (all.length > KEEP) setDropped(true);
        show(all.slice(-KEEP));
      }
    } catch (caught) {
      if (reading.current !== controller) return;
      setTailError(failure(caught, controller));
    } finally {
      if (reading.current === controller) {
        busy.current = false;
        reading.current = null;
      }
    }
  }

  useEffect(() => {
    void load();
  }, [key]);

  useEffect(
    () => () => {
      reading.current?.abort();
      reading.current = null;
    },
    [],
  );

  const following = choice.live && ready && !hidden;
  useEffect(() => {
    if (!following) return;
    const timer = window.setInterval(() => {
      void tail();
    }, TAIL_MS);
    return () => {
      window.clearInterval(timer);
    };
  }, [following, key]);

  return { state, events, truncated, skipped, dropped, tailError, load };
}

function endsInPast(choice: Choice): boolean {
  return (
    choice.range === "custom" && choice.to !== null && choice.to < Date.now()
  );
}

function windowKey(choice: Choice): string {
  return [choice.stream, choice.range, choice.from, choice.to, choice.q].join(
    "|",
  );
}

function levelBadge(level: number | null) {
  if (level === null) return null;
  const word = LEVELS[level] ?? `Level ${String(level)}`;
  return <Badge tone={level >= 30 ? "att" : "neu"}>{word}</Badge>;
}

function Events(props: { events: Shown[] }) {
  const now = Date.now();
  return (
    <ol class="log" aria-label="Events">
      {props.events.map((event) => {
        const ms = millis(event.ts_ns);
        return (
          <li key={event.n}>
            <div class="log-meta">
              <time dateTime={new Date(ms).toISOString()}>
                {precise(ms, now)}
              </time>
              {event.stderr && <span class="tag">stderr</span>}
              {levelBadge(event.level)}
            </div>
            <pre class="log-text">
              <Redacted text={event.text} />
            </pre>
          </li>
        );
      })}
    </ol>
  );
}

function Field(props: {
  label: string;
  children: (id: string) => ComponentChildren;
}) {
  const id = useId();
  return (
    <div class="field">
      <label for={id}>{props.label}</label>
      {props.children(id)}
    </div>
  );
}

export function Logs() {
  const query = useQuery();
  const choice = choiceOf(query);
  const sources = useSources();
  const hidden = useHidden();
  const chosen = sources?.find((s) =>
    s.streams.some((stream) => String(stream.id) === choice.stream),
  );
  const fromHomeAssistant = chosen?.kind === "home_assistant";
  // Home Assistant's journal cannot be followed by time, since many of its
  // lines carry none; and until the sources are known, neither can be told.
  const canFollow = sources !== null && !fromHomeAssistant;
  const live = choice.live && canFollow;
  const logs = useLogs({ ...choice, live }, hidden);
  const [filter, setFilter] = useState(choice.q);
  const [from, setFrom] = useState(
    choice.from === null ? "" : localInput(choice.from),
  );
  const [to, setTo] = useState(choice.to === null ? "" : localInput(choice.to));
  const liveHint = useId();

  // The fields follow the address when it changes from outside the form.
  useEffect(() => {
    setFilter(choice.q);
  }, [choice.q]);
  useEffect(() => {
    setFrom(choice.from === null ? "" : localInput(choice.from));
    setTo(choice.to === null ? "" : localInput(choice.to));
  }, [choice.from, choice.to]);

  function choose(change: Partial<Choice>) {
    navigate(address({ ...choice, ...change }), { replace: true });
  }

  function chooseRange(range: Range) {
    if (range !== "custom") {
      choose({ range, from: null, to: null });
      return;
    }
    const end = Date.now();
    choose({ range, from: end - 15 * MIN, to: end, live: false });
  }

  function apply() {
    const change: Partial<Choice> = { q: filter.slice(0, MAX_FILTER) };
    if (choice.range === "custom") {
      const start = new Date(from).getTime();
      const end = new Date(to).getTime();
      if (Number.isFinite(start)) change.from = start;
      if (Number.isFinite(end)) change.to = end;
    }
    const next = address({ ...choice, ...change });
    // Unchanged choices read again, so that a range ending now ends now again.
    if (next === address(choice)) void logs.load();
    else navigate(next, { replace: true });
  }

  const streamName =
    chosen?.streams.find((s) => String(s.id) === choice.stream)?.name ?? null;
  const latestOnly = useId();
  const known = streamName !== null;
  const custom = choice.range === "custom";
  const noStreams =
    sources !== null && sources.every((s) => s.streams.length === 0);

  return (
    <>
      <PageHead title="Logs" />
      <form
        class="filters log-form"
        aria-label="Choose the logs"
        onSubmit={(event) => {
          event.preventDefault();
          apply();
        }}
      >
        <Field label="Stream">
          {(id) => (
            <select
              id={id}
              class="input"
              value={choice.stream}
              aria-describedby={fromHomeAssistant ? latestOnly : undefined}
              onChange={(event) => {
                choose({ stream: event.currentTarget.value });
              }}
            >
              <option value="">Choose a stream</option>
              {/* A stream the list does not hold, or not yet, is still chosen. */}
              {choice.stream !== "" && !known && (
                <option value={choice.stream}>Stream {choice.stream}</option>
              )}
              {sources !== null && <StreamOptions sources={sources} />}
            </select>
          )}
        </Field>
        <Field label="Range">
          {(id) => (
            <select
              id={id}
              class="input"
              value={choice.range}
              onChange={(event) => {
                chooseRange(event.currentTarget.value as Range);
              }}
            >
              {RANGES.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          )}
        </Field>
        {custom && (
          <>
            <Field label="From">
              {(id) => (
                <input
                  id={id}
                  class="input"
                  type="datetime-local"
                  step={1}
                  value={from}
                  onInput={(event) => {
                    setFrom(event.currentTarget.value);
                  }}
                />
              )}
            </Field>
            <Field label="To">
              {(id) => (
                <input
                  id={id}
                  class="input"
                  type="datetime-local"
                  step={1}
                  value={to}
                  onInput={(event) => {
                    setTo(event.currentTarget.value);
                  }}
                />
              )}
            </Field>
          </>
        )}
        <Field label="Filter">
          {(id) => (
            <input
              id={id}
              class="input"
              type="search"
              maxLength={MAX_FILTER}
              spellcheck={false}
              autocapitalize="off"
              value={filter}
              onInput={(event) => {
                setFilter(event.currentTarget.value);
              }}
            />
          )}
        </Field>
        <div class="actions filter-actions">
          <Button type="submit" primary>
            Show
          </Button>
          <button
            type="button"
            class="btn live"
            aria-pressed={live ? "true" : "false"}
            aria-disabled={custom || fromHomeAssistant ? "true" : undefined}
            aria-describedby={
              fromHomeAssistant ? latestOnly : custom ? liveHint : undefined
            }
            onClick={() => {
              if (!custom && !fromHomeAssistant) choose({ live: !choice.live });
            }}
          >
            Live
          </button>
        </div>
        {fromHomeAssistant && (
          <p id={latestOnly} class="hint form-note">
            Home Assistant's logs show their latest 500 entries, and a line
            without a time of its own takes the time of the line before it, so
            Live cannot follow them. Refresh to see newer entries.
          </p>
        )}
        {custom && !fromHomeAssistant && (
          <p id={liveHint} class="hint form-note">
            Live follows a range that ends now.
          </p>
        )}
      </form>
      {choice.stream === "" ? (
        <section class="panel">
          <p class="body muted">
            {noStreams
              ? "There are no streams to read yet."
              : "Choose a stream to read its logs."}
          </p>
        </section>
      ) : (
        <Panel
          title={streamName ?? "Logs"}
          aside={
            live
              ? hidden
                ? "Paused while this page is hidden."
                : "Reading every 3 s · oldest first"
              : logs.state.kind === "shown"
                ? `${count(logs.events.length)} ${logs.events.length === 1 ? "event" : "events"} · oldest first`
                : undefined
          }
        >
          <p class="panel-note">
            Read from the source just now. Nothing here is stored.
          </p>
          {logs.state.kind === "loading" && (
            <p role="status" class="body muted">
              Reading the logs
            </p>
          )}
          {logs.state.kind === "failed" && (
            <div class="body stack">
              <ErrorAlert message={logs.state.message} />
              <div class="actions">
                <Button
                  onClick={() => {
                    void logs.load();
                  }}
                >
                  Try again
                </Button>
              </div>
            </div>
          )}
          {logs.state.kind === "shown" && (
            <>
              {logs.tailError !== null && (
                <div class="body">
                  <ErrorAlert message={logs.tailError} />
                </div>
              )}
              {logs.truncated && (
                <p class="panel-note">
                  Some lines are not shown: the range holds more than can be
                  read at once. Choose a shorter range or add a filter.
                </p>
              )}
              {logs.skipped && (
                <p class="panel-note">
                  Lines came faster than Panoptes reads them; some were skipped.
                </p>
              )}
              {logs.dropped && (
                <p class="panel-note">
                  Only the newest {count(KEEP)} events are shown. Older ones
                  were dropped from this page.
                </p>
              )}
              {logs.events.length === 0 ? (
                <p class="body muted">
                  {choice.q === ""
                    ? "No events in this range."
                    : "No events in this range match the filter."}
                  {endsInPast(choice) &&
                    " The source may no longer keep logs this old."}
                </p>
              ) : (
                <Events events={logs.events} />
              )}
            </>
          )}
        </Panel>
      )}
    </>
  );
}
