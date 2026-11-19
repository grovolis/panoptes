import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, midnight, plural } from "../format";
import type { ModelStatus } from "../model-status";
import { Link } from "../router";
import { type DashboardHeartbeat, HeartbeatLine } from "../settings/heartbeat";
import type { RunTiming } from "../run";
import { Button, ErrorAlert, messageOf, PageHead, State } from "../ui";
import { Funnel } from "./funnel";
import { type LanesBody, useLanes } from "./hosts";
import {
  type HostsView,
  HostsSection,
  useHostsView,
  ViewSwitch,
  viewHours,
} from "./lanes";
import { NeedsTable } from "./needs";

export type Ref = { id: number; name: string };

type VerdictState = "quiet" | "attention" | "learning" | "reading" | "empty";

type Verdict = {
  state: VerdictState;
  needs: number;
  streams: number;
  sources: number;
  last_run_ms: number | null;
  next_run_ms: number | null;
  learning: { source_id: number; name: string; until_ms: number }[];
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
      const body = await api<DashboardBody>(
        "GET",
        `/api/dashboard?day_start_ms=${String(midnight(Date.now()))}`,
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
      return "Nothing needs your attention";
    case "attention":
      return verdict.needs === 1
        ? "1 issue needs your attention"
        : `${count(verdict.needs)} issues need your attention`;
    case "learning":
      return "Learning what normal looks like";
    case "reading":
      return "Reading your sources…";
    case "empty":
      return "Not watching anything yet";
  }
}

// The line under the title already says when the hub read and reads next.
function Explanation(props: { verdict: Verdict; needs: Need[]; now: number }) {
  const { verdict, now } = props;
  switch (verdict.state) {
    case "quiet":
      return null;
    case "attention": {
      const down = props.needs.filter((n) => n.reason === "unreachable").length;
      if (down === 0) return null;
      return (
        <p class="muted">
          {down === 1
            ? "One host could not be read."
            : `${count(down)} hosts could not be read.`}
        </p>
      );
    }
    case "learning":
      return (
        <>
          <p class="muted">
            The log patterns a source shows while it learns are taken as normal,
            not raised as issues.
          </p>
          <ul class="learning">
            {verdict.learning.map((s) => (
              <li key={s.source_id}>
                {s.name} learns until {clock(s.until_ms, now)}
              </li>
            ))}
          </ul>
        </>
      );
    case "reading":
      return <p class="muted">The first run has not finished yet.</p>;
    case "empty":
      return (
        <p class="muted">
          No source is turned on. See <Link href="/hosts">Hosts</Link>.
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

// "1 host, 3 streams. Last read 14:05, next 14:10."
function readLine(verdict: Verdict, now: number): string {
  const what = `${plural(verdict.sources, "host")}, ${plural(verdict.streams, "stream")}.`;
  const next = verdict.next_run_ms;
  if (verdict.last_run_ms === null) {
    const first =
      next === null ? "" : ` The first is due at ${clock(next, now)}.`;
    return `${what} No run has finished yet.${first}`;
  }
  const last = `Last read ${clock(verdict.last_run_ms, now)}`;
  return `${what} ${last}${next === null ? "" : `, next ${clock(next, now)}`}.`;
}

function recoveryNotice(left: number): string {
  if (left === 0) return "You have no recovery codes left.";
  return `You have ${plural(left, "recovery code")} left.`;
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
  // Read beside the dashboard, not after it, and again with each of its reads.
  const [view, setView] = useHostsView();
  const { lanes, failed } = useLanes(viewHours(view), round);
  const left = props.recoveryCodesLeft;
  const body = loaded?.body;
  return (
    <>
      <div class="verdict-head">
        <PageHead
          title={body === undefined ? "Overview" : sentence(body.verdict)}
          tab="Overview"
          meta={body === undefined ? undefined : readLine(body.verdict, now)}
          lead={
            body?.verdict.state === "attention" ? (
              <span class="pulse" aria-hidden="true" />
            ) : undefined
          }
        />
        {body !== undefined && <ViewSwitch view={view} onChange={setView} />}
      </div>
      {loaded === null && error === null && (
        <p role="status" class="muted">
          Reading the hub
        </p>
      )}
      {loaded !== null && (
        <div class="verdict-notes">
          <Explanation
            verdict={loaded.body.verdict}
            needs={loaded.body.needs}
            now={now}
          />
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
        <Overview
          body={loaded.body}
          now={now}
          view={view}
          lanes={lanes}
          failed={failed}
        />
      )}
    </>
  );
}

function Overview(props: {
  body: DashboardBody;
  now: number;
  view: HostsView;
  lanes: LanesBody | null;
  failed: boolean;
}) {
  const { body, now } = props;
  const kinds = new Map(body.sources.map((s) => [s.id, s.kind]));
  const read =
    body.verdict.state !== "reading" && body.verdict.state !== "empty";
  return (
    <>
      <HostsSection
        sources={body.sources}
        now={now}
        view={props.view}
        lanes={props.lanes}
        failed={props.failed}
        lastReadMs={body.verdict.last_run_ms}
      >
        <div class="overview-issues">
          <NeedsTable
            needs={body.needs}
            more={body.needs_more}
            kinds={kinds}
            now={now}
            read={read}
            canWait={body.can_wait.length + body.can_wait_more}
            nextDigestMs={body.next_digest_ms}
          />
          <Funnel pipeline={body.pipeline} model={body.model} />
        </div>
      </HostsSection>
    </>
  );
}
