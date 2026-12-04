import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, every, plural } from "../format";
import { LearningNote, type LearningSource } from "../learning-note";
import { useMaintenance } from "../maintenance";
import type { ModelStatus } from "../model-status";
import type { Pin, PinOrigin } from "../issues/issue";
import { Link, navigate, useQuery } from "../router";
import { type DashboardHeartbeat, HeartbeatLine } from "../settings/heartbeat";
import type { RunTiming } from "../run";
import { Button, ErrorAlert, messageOf, PageHead, Select, State } from "../ui";
import { Chosen } from "./chosen";
import { Day, useHandled } from "./day";
import { useLanes } from "./hosts";
import { Timeline, useTimeline } from "./timeline";
import { issueName, type Range, rangeHours } from "./timeline-model";

export type Ref = { id: number; name: string };

type VerdictState = "quiet" | "attention" | "learning" | "reading" | "empty";

type Verdict = {
  state: VerdictState;
  needs: number;
  streams: number;
  sources: number;
  last_run_ms: number | null;
  next_run_ms: number | null;
  learning: LearningSource[];
};

export type Need = {
  reason: string;
  title: string;
  issue_id: number | null;
  source: Ref;
  stream: Ref | null;
  since_ms: number;
  count: number;
  level: number | null;
  error: string | null;
  muted: boolean;
  alert_sent_ms: number | null;
  // Written by a model: shown only as text.
  summary: string | null;
  // The key of the group this row stands for, and how many issues it holds.
  fold: string | null;
  folded: number;
  // The model's name for the problem, where it gave one.
  topic?: string | null;
};

export type StreamView = {
  id: number;
  name: string;
  key: string;
  state: string;
  events_per_hour: number;
  last_event_ms: number | null;
  open_issues: number;
  no_logs: string | null;
  error: string | null;
  pin: Pin | null;
  pin_origin: PinOrigin | null;
  // What runs: a container's image, or the label of a Home Assistant part.
  image?: string;
  // Home Assistant's own version of the part; null for a container.
  version?: string | null;
  first_seen_ms?: number;
  last_listed_ms?: number;
};

export type SourceView = {
  id: number;
  name: string;
  network: string | null;
  kind: string;
  enabled: boolean;
  state: string;
  error: string | null;
  events_per_hour: number;
  last_read_ms: number | null;
  open_issues: number;
  learning_until_ms: number;
  created_ms?: number;
  // Docker's and the kernel's, as the host last said them.
  versions?: Record<string, string>;
  streams: StreamView[];
};

export type DashboardBody = {
  verdict: Verdict;
  needs: Need[];
  needs_more: number;
  can_wait: Need[];
  can_wait_more: number;
  pipeline: {
    events_read: number;
    candidates: number;
    patterns: number;
    known_or_ignored: number;
    new_issues: number;
    runs: number;
    triaged: number;
    model_cost_usd: string;
    model_cost_known: boolean;
    digest_items: number;
    alerts: number;
  };
  model: ModelStatus;
  heartbeat: DashboardHeartbeat;
  sources: SourceView[];
  interval_seconds: number;
  next_digest_ms: number | null;
};

type Loaded = { body: DashboardBody; at: number };

const H = 3_600_000;

// The start of the first of the 24 clock hours the timeline draws.
function firstHour(now: number): number {
  return now - (now % H) - 23 * H;
}

// How long a read may take before it is given up, so that a hub that has
// stopped answering cannot hold back every later refresh.
const READ_TIMEOUT_MS = 15_000;
// The page's own clock, so that ages and the stale note move on even while
// no read is answered.
const TICK_MS = 15_000;
// The hub writes its next run only once a pass has finished, so the overview
// looks again shortly after the time it was given, and then on a short beat
// while that time is still past, a limited number of times.
const AFTER_DUE_MS = 5_000;
const RETRY_MS = 15_000;
const MAX_RETRIES = 8;

// Reads the dashboard now, every interval and whenever the window comes back
// into focus, keeping the last answer while a refresh fails.
function useDashboard(
  onNeeds: (n: number) => void,
  onRun: (t: RunTiming) => void,
) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  const busy = useRef(false);
  const live = useRef(true);
  const reading = useRef<AbortController | null>(null);
  // Counts the reads after the first, so that what is read beside the
  // dashboard is read again with each of them.
  const [round, setRound] = useState(0);
  const started = useRef(false);
  // Counts the reads that have ended, answered or not, so that the follow-up
  // read is planned again after each.
  const [settled, setSettled] = useState(0);
  const retries = useRef(0);

  async function load() {
    if (busy.current) return;
    busy.current = true;
    if (started.current) setRound((n) => n + 1);
    started.current = true;
    const controller = new AbortController();
    reading.current = controller;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    try {
      // The day's figures are those of the timeline's 24 clock hours, so that
      // its strip and the figures under it agree.
      const body = await api<DashboardBody>(
        "GET",
        `/api/dashboard?day_start_ms=${String(firstHour(Date.now()))}`,
        undefined,
        controller.signal,
      );
      if (!live.current) return;
      setLoaded({ body, at: Date.now() });
      setError(null);
      onNeeds(body.verdict.needs);
      onRun({
        lastMs: body.verdict.last_run_ms,
        nextMs: body.verdict.next_run_ms,
        intervalS: body.interval_seconds,
      });
    } catch (caught) {
      if (live.current) {
        setError(
          controller.signal.aborted
            ? "The hub did not answer in time."
            : messageOf(caught),
        );
      }
    } finally {
      window.clearTimeout(timer);
      busy.current = false;
      reading.current = null;
      if (live.current) {
        setNow(Date.now());
        setSettled((n) => n + 1);
      }
    }
  }

  useEffect(() => {
    live.current = true;
    void load();
    const onFocus = () => {
      void load();
    };
    window.addEventListener("focus", onFocus);
    const tick = window.setInterval(() => {
      setNow(Date.now());
    }, TICK_MS);
    return () => {
      live.current = false;
      reading.current?.abort();
      window.removeEventListener("focus", onFocus);
      window.clearInterval(tick);
    };
  }, []);

  const interval = loaded?.body.interval_seconds;
  useEffect(() => {
    if (interval === undefined) return;
    const timer = window.setInterval(() => {
      void load();
    }, interval * 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [interval]);

  const nextRun = loaded?.body.verdict.next_run_ms ?? null;
  useEffect(() => {
    if (nextRun === null) return;
    const left = nextRun - Date.now();
    let delay: number;
    if (left > 0) {
      retries.current = 0;
      delay = left + AFTER_DUE_MS;
    } else {
      if (retries.current >= MAX_RETRIES) return;
      retries.current += 1;
      delay = RETRY_MS;
    }
    const timer = window.setTimeout(() => {
      void load();
    }, delay);
    return () => {
      window.clearTimeout(timer);
    };
  }, [nextRun, settled]);

  return { loaded, error, now, load, round };
}

function sentence(verdict: Verdict): string {
  switch (verdict.state) {
    case "quiet":
      return "Nothing needs you.";
    case "attention":
      return verdict.needs === 1
        ? "One thing needs you."
        : `${count(verdict.needs)} things need you.`;
    case "learning":
      return "Learning what normal looks like.";
    case "reading":
      return "Reading your hosts.";
    case "empty":
      return "Not watching anything yet.";
  }
}

// "5 hosts and 96 services, read every 5 minutes. Last read 22:47."
function readLine(verdict: Verdict, intervalS: number, now: number): string {
  const what = `${plural(verdict.sources, "host")} and ${plural(verdict.streams, "service")}, read every ${every(intervalS)}.`;
  const next = verdict.next_run_ms;
  if (verdict.last_run_ms === null) {
    const first =
      next === null ? "" : ` The first is due at ${clock(next, now)}.`;
    return `${what} No run has finished yet.${first}`;
  }
  return `${what} Last read ${clock(verdict.last_run_ms, now)}.`;
}

// The line under the verdict: what needs the owner, with the way to it on
// the timeline, or what is watched and when it was read.
function Context(props: {
  body: DashboardBody;
  now: number;
  onShow: (id: string) => void;
}) {
  const { verdict, needs } = props.body;
  switch (verdict.state) {
    case "attention": {
      const first = needs[0];
      if (first === undefined) return null;
      const more = verdict.needs - 1;
      const down = needs.filter((n) => n.reason === "unreachable").length;
      return (
        <p class="ov-context">
          {`${issueName({ title: first.title, topic: first.topic ?? null })} on ${first.source.name}. `}
          {more > 0
            ? `${plural(more, "more thing")} ${more === 1 ? "needs" : "need"} you. `
            : "Everything else is quiet. "}
          {down > 1 && `${count(down)} hosts could not be read. `}
          {first.issue_id === null ? (
            <Link href={`/hosts/${String(first.source.id)}`}>Show it</Link>
          ) : (
            <a
              href={`/?issue=${String(first.issue_id)}`}
              onClick={(event) => {
                event.preventDefault();
                props.onShow(`issue:${String(first.issue_id)}`);
              }}
            >
              Show it
            </a>
          )}
        </p>
      );
    }
    case "reading":
      return (
        <p class="ov-context">
          {readLine(verdict, props.body.interval_seconds, props.now)} The first
          run has not finished yet.
        </p>
      );
    case "empty":
      return (
        <p class="ov-context">
          No host is turned on. See <Link href="/hosts">Hosts</Link>.
        </p>
      );
    default:
      return (
        <p class="ov-context">
          {readLine(verdict, props.body.interval_seconds, props.now)}
        </p>
      );
  }
}

function Stale(props: { loaded: Loaded; error: string | null; now: number }) {
  const { body, at } = props.loaded;
  const limit = 2 * body.interval_seconds * 1000;
  const last = body.verdict.last_run_ms;
  let text: string | null = null;
  if (props.now - at > limit) {
    text = `This was read at ${clock(at, props.now)} and could not be refreshed since.`;
    if (props.error !== null) text += ` ${props.error}`;
  } else if (last !== null && props.now - last > limit) {
    text = `The last run finished at ${clock(last, props.now)}, more than two intervals ago.`;
  }
  if (text === null) return null;
  return (
    <p class="stale">
      <State mark="new">Out of date</State>
      <span>{text}</span>
    </p>
  );
}

function recoveryNotice(left: number): string {
  if (left === 0) return "You have no recovery codes left.";
  return `You have ${plural(left, "recovery code")} left.`;
}

// The address of the overview with one of its two settings changed, the
// other kept.
function overviewPath(range: Range, chosen: string | null): string {
  const query = new URLSearchParams();
  if (range === 168) query.set("range", "168");
  const [kind, value] = (chosen ?? "").split(":");
  if (chosen === "none") query.set("chosen", "none");
  else if (kind !== undefined && value !== undefined) query.set(kind, value);
  const text = query.toString();
  return text === "" ? "/" : `/?${text}`;
}

// The view and the bar or band chosen on the timeline, kept in the address so
// that they can be linked to and survive a reload: `issue:12`, `window:3`,
// "none" once the owner has put down what was chosen, or null for what the
// page chooses.
function useView(): {
  range: Range;
  chosen: string | null;
  choose: (id: string) => void;
  setRange: (range: Range) => void;
} {
  const query = useQuery();
  const range: Range = query.get("range") === "168" ? 168 : 24;
  const issue = query.get("issue");
  const window = query.get("window");
  let chosen: string | null = null;
  if (issue !== null) chosen = `issue:${issue}`;
  else if (window !== null) chosen = `window:${window}`;
  else if (query.get("chosen") === "none") chosen = "none";
  return {
    range,
    chosen,
    choose: (id) => {
      navigate(overviewPath(range, id.includes(":") ? id : "none"), {
        replace: true,
      });
    },
    setRange: (next) => {
      navigate(overviewPath(next, chosen), { replace: true });
    },
  };
}

function Controls(props: {
  range: Range;
  onRange: (range: Range) => void;
  networks: string[];
  network: string;
  onNetwork: (network: string) => void;
}) {
  return (
    <div class="ov-controls">
      <div class="seg" role="group" aria-label="Period">
        {([24, 168] as const).map((range) => (
          <button
            key={range}
            type="button"
            aria-pressed={props.range === range}
            onClick={() => {
              props.onRange(range);
            }}
          >
            {range === 24 ? "24 hours" : "7 days"}
          </button>
        ))}
      </div>
      {props.networks.length > 0 && (
        <Select
          aria-label="Network"
          value={props.network}
          onChange={(event) => {
            props.onNetwork(event.currentTarget.value);
          }}
        >
          <option value="">Every network</option>
          {props.networks.map((name) => (
            <option key={name} value={name}>
              {name}
            </option>
          ))}
        </Select>
      )}
    </div>
  );
}

export function Dashboard(props: {
  recoveryCodesLeft: number | null;
  onNeeds: (n: number) => void;
  onRun: (t: RunTiming) => void;
}) {
  const { loaded, error, now, load, round } = useDashboard(
    props.onNeeds,
    props.onRun,
  );
  const { range, chosen, choose, setRange } = useView();
  // Read beside the dashboard, not after it, and again with each of its reads.
  const { lanes } = useLanes(24, round);
  const { timeline, failed } = useTimeline(round, rangeHours(range, now));
  const windows = useMaintenance(range);
  const handled = useHandled(round);
  const [network, setNetwork] = useState("");
  const left = props.recoveryCodesLeft;
  const body = loaded?.body;
  const networks = [
    ...new Set(
      (body?.sources ?? [])
        .map((s) => s.network)
        .filter((n): n is string => n !== null),
    ),
  ].sort((a, b) => a.localeCompare(b));
  // What needs the owner is chosen until something else is.
  const first = body?.needs.find((n) => n.issue_id !== null)?.issue_id ?? null;
  const drawn = timeline?.issues.some((i) => i.id === first) ?? false;
  const shown =
    chosen === "none"
      ? null
      : (chosen ?? (first !== null && drawn ? `issue:${String(first)}` : null));

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (shown !== null) choose("none");
    };
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, [shown]);

  return (
    <>
      <div class="verdict-head">
        <div class="verdict">
          <PageHead
            title={body === undefined ? "Overview" : sentence(body.verdict)}
            tab="Overview"
            lead={
              body?.verdict.state === "attention" ? (
                <span class="pulse" aria-hidden="true" />
              ) : undefined
            }
          />
          {body !== undefined && (
            <Context body={body} now={now} onShow={choose} />
          )}
        </div>
        {body !== undefined && (
          <Controls
            range={range}
            onRange={setRange}
            networks={networks}
            network={network}
            onNetwork={setNetwork}
          />
        )}
      </div>
      {loaded === null && error === null && (
        <p role="status" class="muted">
          Reading the hub.
        </p>
      )}
      {loaded !== null && (
        <div class="verdict-notes">
          <LearningNote learning={loaded.body.verdict.learning} now={now} />
          <Stale loaded={loaded} error={error} now={now} />
          <HeartbeatLine heartbeat={loaded.body.heartbeat} now={now} />
        </div>
      )}
      {left !== null && left <= 3 && (
        <p class="notice">
          {recoveryNotice(left)} You can make new ones in{" "}
          <Link href="/settings/account">Account and security</Link>.
        </p>
      )}
      {loaded === null ? (
        error !== null && (
          <>
            <ErrorAlert message={error} />
            <div class="actions">
              <Button
                onClick={() => {
                  void load();
                }}
              >
                Try again
              </Button>
            </div>
          </>
        )
      ) : (
        <>
          <Timeline
            range={range}
            sources={loaded.body.sources.filter(
              (s) => s.enabled && (network === "" || s.network === network),
            )}
            lanes={lanes}
            timeline={timeline}
            failed={failed}
            windows={windows}
            lastReadMs={loaded.body.verdict.last_run_ms}
            now={now}
            chosen={shown}
            onChoose={choose}
          />
          <div class="ov-below">
            <Chosen
              chosen={shown}
              timeline={timeline}
              windows={windows}
              now={now}
              onChanged={() => {
                void load();
              }}
            />
            <Day
              body={loaded.body}
              handled={handled}
              now={now}
              onChoose={choose}
            />
          </div>
        </>
      )}
    </>
  );
}
