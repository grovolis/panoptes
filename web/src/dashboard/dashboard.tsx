import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import {
  ago,
  clock,
  costText,
  count,
  every,
  lasting,
  midnight,
  plural,
  sourceLabel,
  times,
} from "../format";
import { ChevronRightIcon } from "../icons";
import { ModelLine, type ModelStatus } from "../model-status";
import { Link } from "../router";
import { Badge, Button, ErrorAlert, messageOf, PageHead, Panel } from "../ui";

export type Ref = { id: number; name: string };

type State = "quiet" | "attention" | "learning" | "reading" | "empty";
type Tone = "ok" | "att" | "ser" | "neu";

type Verdict = {
  state: State;
  needs: number;
  streams: number;
  sources: number;
  last_run_ms: number | null;
  next_run_ms: number | null;
  learning: { source_id: number; name: string; until_ms: number }[];
};

type Need = {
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

type Activity = {
  at_ms: number;
  kind: string;
  text: string;
  issue_id: number | null;
  digest_id: number | null;
};

export type DashboardBody = {
  verdict: Verdict;
  needs: Need[];
  needs_more: number;
  kpis: {
    streams_watched: number;
    streams_total: number;
    open_issues: number;
    events_today: number;
    patterns_today: number;
  };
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
  sources: SourceView[];
  activity: Activity[];
  interval_seconds: number;
};

type Loaded = { body: DashboardBody; at: number };

const VERDICT_BADGES: Record<State, [Tone, string]> = {
  quiet: ["ok", "All quiet"],
  attention: ["att", "Attention"],
  learning: ["neu", "Learning"],
  reading: ["neu", "Reading"],
  empty: ["neu", "Not watching"],
};

const NEED_BADGES: Record<string, [Tone, string]> = {
  unreachable: ["ser", "Unreachable"],
  unread: ["att", "Not read"],
  hard_rule: ["ser", "Serious"],
  urgent: ["att", "Urgent"],
  worse: ["att", "Worse"],
  returned: ["att", "Returned"],
  new: ["att", "New"],
  silent: ["neu", "Silent"],
};

const SOURCE_BADGES: Record<string, [Tone, string]> = {
  healthy: ["ok", "Healthy"],
  attention: ["att", "Attention"],
  unreachable: ["ser", "Unreachable"],
  not_read: ["neu", "Not read yet"],
  off: ["neu", "Off"],
};

const STREAM_BADGES: Record<string, [Tone, string]> = {
  attention: ["att", "Attention"],
  unread: ["att", "Not read"],
  silent: ["neu", "Silent"],
  ignored: ["neu", "Ignored"],
  no_logs: ["neu", "No logs"],
  gone: ["neu", "Gone"],
  not_read: ["neu", "Not read yet"],
};

const KIND_NAMES: Record<string, string> = { docker_local: "Docker" };

function Tag(props: { badges: Record<string, [Tone, string]>; state: string }) {
  const [tone, word] = props.badges[props.state] ?? ["neu", props.state];
  return <Badge tone={tone}>{word}</Badge>;
}

// How long a read may take before it is given up, so that a hub that has
// stopped answering cannot hold back every later refresh.
const READ_TIMEOUT_MS = 15_000;
// The page's own clock, so that ages and the stale note move on even while
// no read is answered.
const TICK_MS = 15_000;

// Reads the dashboard now, every interval and whenever the window comes back
// into focus, keeping the last answer while a refresh fails.
function useDashboard(onOpenIssues: (n: number) => void) {
  const [loaded, setLoaded] = useState<Loaded | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [now, setNow] = useState(Date.now);
  const busy = useRef(false);
  const live = useRef(true);
  const reading = useRef<AbortController | null>(null);

  async function load() {
    if (busy.current) return;
    busy.current = true;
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
      onOpenIssues(body.kpis.open_issues);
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
      if (live.current) setNow(Date.now());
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

  return { loaded, error, now, load };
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

function nextRun(verdict: Verdict, now: number): string {
  return verdict.next_run_ms === null
    ? ""
    : ` Next run at ${clock(verdict.next_run_ms, now)}.`;
}

function Explanation(props: { verdict: Verdict; needs: Need[]; now: number }) {
  const { verdict, now } = props;
  const last = verdict.last_run_ms;
  switch (verdict.state) {
    case "quiet":
      return (
        <p class="muted">
          Read {plural(verdict.streams, "stream")} on{" "}
          {plural(verdict.sources, "source")}
          {last === null ? "" : ` at ${clock(last, now)}`}.
          {nextRun(verdict, now)}
        </p>
      );
    case "attention": {
      const down = props.needs.filter((n) => n.reason === "unreachable").length;
      const unread =
        down === 0
          ? ""
          : down === 1
            ? "One source could not be read. "
            : `${count(down)} sources could not be read. `;
      return (
        <p class="muted">
          {unread}
          {last === null ? "" : `Last run ${clock(last, now)}.`}
          {nextRun(verdict, now)}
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
          No source is turned on. See <Link href="/settings">Settings</Link>.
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
      <Badge tone="att">Out of date</Badge>
      <span>{text}</span>
    </p>
  );
}

function Figure(props: {
  term: string;
  children: ComponentChildren;
  hint?: string;
  att?: boolean;
}) {
  return (
    <li class="kpi">
      <span class="term">{props.term}</span>
      <span class={props.att === true ? "figure att" : "figure"}>
        {props.children}
      </span>
      {props.hint !== undefined && <span class="hint">{props.hint}</span>}
    </li>
  );
}

function Banner(props: { loaded: Loaded; error: string | null; now: number }) {
  const id = useId();
  const { verdict, kpis, needs, model } = props.loaded.body;
  const [tone, word] = VERDICT_BADGES[verdict.state];
  return (
    <section class="panel status" aria-labelledby={id}>
      <div class="status-line">
        <Badge tone={tone}>{word}</Badge>
        <div class="status-text">
          <h2 id={id}>{sentence(verdict)}</h2>
          <Explanation verdict={verdict} needs={needs} now={props.now} />
          {verdict.state !== "empty" && <ModelLine status={model} />}
          <Stale loaded={props.loaded} error={props.error} now={props.now} />
        </div>
      </div>
      <ul class="kpis" aria-label="Today in figures">
        <Figure term="Streams watched">
          {count(kpis.streams_watched)}
          <small> of {count(kpis.streams_total)}</small>
        </Figure>
        <Figure term="Open issues" att={kpis.open_issues > 0}>
          {count(kpis.open_issues)}
        </Figure>
        <Figure term="Events today" hint="logged since midnight">
          {count(kpis.events_today)}
        </Figure>
        <Figure term="Patterns today">{count(kpis.patterns_today)}</Figure>
      </ul>
    </section>
  );
}

function where(need: Need, kinds: Map<number, string>): string {
  const source = sourceLabel(kinds.get(need.source.id), need.source.name);
  return need.stream === null ? source : `${need.stream.name} · ${source}`;
}

function subLine(need: Need): string | null {
  if (need.reason === "unreachable" || need.reason === "unread") {
    return need.error;
  }
  if (need.reason === "silent") return null;
  if (need.reason === "urgent") return "The model judged this urgent.";
  return `Seen ${times(need.count)}`;
}

function Needs(props: { body: DashboardBody; now: number }) {
  const { needs, needs_more, verdict, sources } = props.body;
  const kinds = new Map(sources.map((s) => [s.id, s.kind]));
  const aside = <Link href="/issues">All issues</Link>;
  if (needs.length === 0) {
    const read = verdict.state !== "reading" && verdict.state !== "empty";
    return (
      <Panel title="Needs attention" aside={aside}>
        <div class="empty">
          {read && <Badge tone="ok">Clear</Badge>}
          <span>
            {read
              ? "Nothing needs your attention right now."
              : "Nothing has been read yet."}
          </span>
        </div>
      </Panel>
    );
  }
  return (
    <Panel title="Needs attention" aside={aside}>
      <table class="problems">
        <thead>
          <tr>
            <th scope="col">Severity</th>
            <th scope="col">Issue</th>
            <th scope="col">Where</th>
            <th scope="col" class="num">
              Since
            </th>
          </tr>
        </thead>
        <tbody>
          {needs.map((need, index) => {
            const sub = subLine(need);
            return (
              <tr key={`${need.reason}-${String(need.issue_id ?? index)}`}>
                <td class="sev">
                  <span class="badges">
                    <Tag badges={NEED_BADGES} state={need.reason} />
                    {need.muted && <Badge tone="neu">Muted</Badge>}
                    {need.alert_sent_ms !== null && (
                      <Badge tone="neu" plain>
                        {`Alert sent ${clock(need.alert_sent_ms, props.now)}`}
                      </Badge>
                    )}
                  </span>
                </td>
                <td class="title">
                  {need.issue_id === null ? (
                    <span class="strong">{need.title}</span>
                  ) : (
                    <Link href={`/issues/${String(need.issue_id)}`}>
                      {need.title}
                    </Link>
                  )}
                  {sub !== null && <span class="sub">{sub}</span>}
                </td>
                <td class="where">{where(need, kinds)}</td>
                <td class="num since">{lasting(need.since_ms, props.now)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
      {needs_more > 0 && (
        <p class="panel-foot">
          <Link href="/issues">and {count(needs_more)} more</Link>
        </p>
      )}
    </Panel>
  );
}

function hasProblem(source: SourceView): boolean {
  return source.state === "unreachable" || source.state === "attention";
}

function SourceRows(props: {
  source: SourceView;
  open: boolean;
  onToggle: () => void;
  now: number;
}) {
  const { source, now } = props;
  const id = useId();
  return (
    <>
      <tbody>
        <tr class="src-row">
          <td>
            <button
              type="button"
              class="toggle"
              aria-expanded={props.open ? "true" : "false"}
              aria-controls={id}
              onClick={props.onToggle}
            >
              <ChevronRightIcon />
              <span>{sourceLabel(source.kind, source.name)}</span>
            </button>
            <span class="sub">
              {KIND_NAMES[source.kind] ?? source.kind} ·{" "}
              {plural(source.streams.length, "stream")}
            </span>
            {source.error !== null && (
              <span class="sub problem">{source.error}</span>
            )}
          </td>
          <td>
            <Tag badges={SOURCE_BADGES} state={source.state} />
          </td>
          <td class="num hide-sm">{count(source.events_per_hour)}/h</td>
          <td class="num">
            {source.last_read_ms === null
              ? "Not yet"
              : ago(source.last_read_ms, now)}
          </td>
        </tr>
      </tbody>
      <tbody id={id} class="streams" hidden={!props.open}>
        {source.streams.length > 0 && (
          <tr class="stream-head">
            <th scope="col" colSpan={3}>
              Streams
            </th>
            <th scope="col" class="num">
              Last log line
            </th>
          </tr>
        )}
        {source.streams.map((stream) => (
          <tr key={stream.id} class="stream-row">
            <td>
              <Link href={`/logs?stream=${String(stream.id)}`}>
                {stream.name}
              </Link>
              {stream.no_logs !== null && (
                <span class="sub">{stream.no_logs}</span>
              )}
              {stream.error !== null && (
                <span class="sub problem">{stream.error}</span>
              )}
            </td>
            <td>
              {stream.state === "reading" ? (
                <span class="muted">Reading</span>
              ) : (
                <Tag badges={STREAM_BADGES} state={stream.state} />
              )}
            </td>
            <td class="num hide-sm">{count(stream.events_per_hour)}/h</td>
            <td class="num">
              {stream.last_event_ms === null
                ? "Never"
                : ago(stream.last_event_ms, now)}
            </td>
          </tr>
        ))}
      </tbody>
    </>
  );
}

function Sources(props: { sources: SourceView[]; now: number }) {
  // What the owner opened or closed by hand; the rest follows the problems.
  const [chosen, setChosen] = useState<Record<number, boolean>>({});
  const streams = props.sources.reduce((n, s) => n + s.streams.length, 0);
  return (
    <Panel
      title="Sources"
      aside={`${plural(props.sources.length, "source")} · ${plural(streams, "stream")}`}
    >
      {props.sources.length === 0 ? (
        <p class="body muted">No sources yet.</p>
      ) : (
        <table class="sources">
          <thead>
            <tr>
              <th scope="col">Source</th>
              <th scope="col">Status</th>
              <th scope="col" class="num hide-sm">
                Events
              </th>
              <th scope="col" class="num">
                Last read
              </th>
            </tr>
          </thead>
          {props.sources.map((source) => {
            const open = chosen[source.id] ?? hasProblem(source);
            return (
              <SourceRows
                key={source.id}
                source={source}
                open={open}
                now={props.now}
                onToggle={() => {
                  setChosen((was) => ({ ...was, [source.id]: !open }));
                }}
              />
            );
          })}
        </table>
      )}
    </Panel>
  );
}

// A log scale, so that a day's 184,302 events and its one new issue share a
// chart; anything above nothing keeps a sliver of bar.
export function barWidth(value: number, largest: number): string {
  if (value <= 0 || largest <= 0) return "0%";
  const share = (Math.log10(value + 1) / Math.log10(largest + 1)) * 100;
  return `${String(Number(Math.max(2, share).toFixed(4)))}%`;
}

type Stage = {
  name: string;
  value: number;
  lit: boolean;
  cost?: string;
  hint?: string;
};

// The model's stages join the funnel once it is used, or has been today. A
// digest item or an alert alone does not count: rules and templates make
// those without the model.
function stagesOf(p: DashboardBody["pipeline"], model: ModelStatus): Stage[] {
  const funnel: Stage[] = [
    {
      name: "Events read",
      value: p.events_read,
      lit: false,
      hint: "read by runs since midnight, history included",
    },
    { name: "Warnings or errors", value: p.candidates, lit: false },
    { name: "Distinct patterns", value: p.patterns, lit: false },
    { name: "Known or ignored", value: p.known_or_ignored, lit: false },
    { name: "New issues", value: p.new_issues, lit: false },
  ];
  if (model.state !== "on" && p.triaged === 0) {
    const last = funnel[funnel.length - 1];
    if (last !== undefined) last.lit = true;
    return funnel;
  }
  return [
    ...funnel,
    {
      name: "Sent to the model",
      value: p.triaged,
      lit: true,
      cost: costText(p.model_cost_usd, p.model_cost_known),
    },
    { name: "Digest items", value: p.digest_items, lit: false },
    { name: "Alerts", value: p.alerts, lit: true },
  ];
}

function Pipeline(props: {
  pipeline: DashboardBody["pipeline"];
  model: ModelStatus;
}) {
  const p = props.pipeline;
  const stages = stagesOf(p, props.model);
  const largest = Math.max(...stages.map((stage) => stage.value));
  return (
    <Panel title="Today's pipeline" aside="since midnight">
      <ol class="pipe">
        {stages.map((stage) => (
          <li key={stage.name} class={stage.lit ? "lit" : ""}>
            <span class="name">{stage.name}</span>
            <span class="val">
              {count(stage.value)}
              {stage.cost !== undefined && (
                <small class="cost"> {stage.cost}</small>
              )}
            </span>
            {stage.hint !== undefined && (
              <span class="hint stage-hint">{stage.hint}</span>
            )}
            <span class="track" aria-hidden="true">
              <span
                class="fill"
                style={{ width: barWidth(stage.value, largest) }}
              />
            </span>
          </li>
        ))}
      </ol>
      <div class="panel-foot">
        <p>{plural(p.runs, "run")} since midnight.</p>
        <ModelLine status={props.model} />
      </div>
    </Panel>
  );
}

function activityLink(item: Activity): string | null {
  if (item.issue_id !== null) return `/issues/${String(item.issue_id)}`;
  if (item.digest_id !== null) return `/digests/${String(item.digest_id)}`;
  return null;
}

function Feed(props: { activity: Activity[]; now: number }) {
  return (
    <Panel title="Recent activity">
      {props.activity.length === 0 ? (
        <p class="body muted">Nothing has happened yet.</p>
      ) : (
        <ul class="feed">
          {props.activity.map((item, index) => {
            const link = activityLink(item);
            return (
              <li key={`${String(item.at_ms)}-${String(index)}`}>
                <time dateTime={new Date(item.at_ms).toISOString()}>
                  {clock(item.at_ms, props.now)}
                </time>
                <span class="what">
                  {link === null ? (
                    item.text
                  ) : (
                    <Link href={link}>{item.text}</Link>
                  )}
                </span>
              </li>
            );
          })}
        </ul>
      )}
    </Panel>
  );
}

function Meta(props: { body: DashboardBody; now: number }) {
  const { verdict, interval_seconds } = props.body;
  const interval = `interval ${every(interval_seconds)}`;
  if (verdict.last_run_ms === null) {
    return <>No run has finished yet · {interval}</>;
  }
  return (
    <>
      Last run <b>{clock(verdict.last_run_ms, props.now)}</b>
      {verdict.next_run_ms !== null && (
        <>
          {" "}
          · next <b>{clock(verdict.next_run_ms, props.now)}</b>
        </>
      )}{" "}
      · {interval}
    </>
  );
}

function recoveryNotice(left: number): string {
  if (left === 0) return "You have no recovery codes left.";
  return `You have ${plural(left, "recovery code")} left.`;
}

export function Dashboard(props: {
  recoveryCodesLeft: number | null;
  onOpenIssues: (n: number) => void;
}) {
  const { loaded, error, now, load } = useDashboard(props.onOpenIssues);
  const left = props.recoveryCodesLeft;
  return (
    <>
      <PageHead
        title="Dashboard"
        meta={
          loaded === null ? undefined : <Meta body={loaded.body} now={now} />
        }
      />
      {left !== null && left <= 3 && (
        <p class="notice">
          {recoveryNotice(left)} You can make new ones in{" "}
          <Link href="/settings/account">Account and security</Link>.
        </p>
      )}
      {loaded === null ? (
        error === null ? (
          <p role="status" class="muted">
            Reading the dashboard
          </p>
        ) : (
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
          <Banner loaded={loaded} error={error} now={now} />
          <div class="columns">
            <div class="col">
              <Needs body={loaded.body} now={now} />
              <Sources sources={loaded.body.sources} now={now} />
            </div>
            <div class="col">
              <Pipeline
                pipeline={loaded.body.pipeline}
                model={loaded.body.model}
              />
              <Feed activity={loaded.body.activity} now={now} />
            </div>
          </div>
        </>
      )}
    </>
  );
}
