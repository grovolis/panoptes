import { Fragment, type JSX } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import { clock, count } from "../format";
import type { MaintenanceWindow } from "../maintenance";
import { Link } from "../router";
import { State } from "../ui";
import type { SourceView } from "./dashboard";
import type { LanesBody } from "./hosts";
import {
  columns,
  dayTicks,
  hostWords,
  issueName,
  issueTail,
  issueType,
  type Range,
  recurring,
  share,
  stateWord,
  stretches,
  type Tick,
  type TimelineBody,
  type TimelineIssue,
  ticks,
  WEEKDAYS,
} from "./timeline-model";

const H = 3_600_000;
const READ_TIMEOUT_MS = 15_000;
// Below this the ticks are six hours apart and a band's count stands alone.
const NARROW = "(max-width: 699px)";
// A host's other services are named in full up to this many.
const NAMED = 9;
// The tallest a column of the strip is drawn, in pixels.
const COLUMN = 44;
const DRAWN_MS = 1600;

// Read apart from the dashboard, so that the verdict never waits for it, and
// again with each of the dashboard's reads. A body counts only for the hours
// it was read for, so that a change of view never draws the other's.
export function useTimeline(
  refresh: unknown,
  hours = 24,
): {
  timeline: TimelineBody | null;
  failed: boolean;
} {
  const [read, setRead] = useState<TimelineBody | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    let left = false;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    const path =
      hours === 24 ? "/api/timeline" : `/api/timeline?hours=${String(hours)}`;
    api<TimelineBody>("GET", path, undefined, controller.signal)
      .then(
        (body) => {
          if (left) return;
          setRead(body);
          setFailed(false);
        },
        () => {
          if (!left) setFailed(true);
        },
      )
      .finally(() => {
        window.clearTimeout(timer);
      });
    return () => {
      left = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [refresh, hours]);
  return {
    timeline: read !== null && read.hours === hours ? read : null,
    failed,
  };
}

// Not every browser the tests stand in for has matchMedia.
function narrowQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function"
    ? window.matchMedia(NARROW)
    : null;
}

function useNarrow(): boolean {
  const [narrow, setNarrow] = useState(() => narrowQuery()?.matches ?? false);
  useEffect(() => {
    const media = narrowQuery();
    if (media === null) return;
    const change = () => {
      setNarrow(media.matches);
    };
    media.addEventListener("change", change);
    return () => {
      media.removeEventListener("change", change);
    };
  }, []);
  return narrow;
}

// The windows' first event, which says when the maintenance began.
function beganAt(window: MaintenanceWindow): number {
  if (window.events.length === 0) return window.start_ms;
  return Math.min(...window.events.map((e) => e.at_ms));
}

function burstWords(window: MaintenanceWindow): string {
  return window.stopped === window.began
    ? `${count(window.began)} began and stopped`
    : `${count(window.began)} began, ${count(window.stopped)} stopped`;
}

type Axis = { first: number; now: number };

// On a phone a week's ticks are every other day, counted back from today's.
function everyOther(found: Tick[], narrow: boolean): Tick[] {
  if (!narrow) return found;
  return found.filter((_, i) => (found.length - 1 - i) % 2 === 0);
}

function pct(n: number): string {
  return `${String(Math.round(n * 1000) / 1000)}%`;
}

function Bands(props: { windows: MaintenanceWindow[]; axis: Axis }) {
  const { first, now } = props.axis;
  return (
    <>
      {props.windows.map((w) => {
        const left = share(w.start_ms, first, now);
        const width = share(w.end_ms, first, now) - left;
        return (
          <i
            key={w.id}
            class="tl-mnt"
            style={{ left: pct(left), width: `max(8px, ${pct(width)})` }}
          />
        );
      })}
    </>
  );
}

function Bars(props: {
  issues: TimelineIssue[];
  axis: Axis;
  // Counts the bars drawn so far, so that each is drawn in a beat after the
  // one before it.
  order: { n: number };
  chosen: string | null;
  onChoose: (id: string) => void;
}) {
  const { first, now } = props.axis;
  const drawn: JSX.Element[] = [];
  for (const issue of props.issues) {
    const id = `issue:${String(issue.id)}`;
    const type = issueType(issue);
    const need = issue.bucket === "needs";
    const classes = ["tl-bar", `t-${type}`];
    if (recurring(issue, first)) classes.push("rec");
    if (need) classes.push("need");
    for (const [a, b] of stretches(issue)) {
      const left = share(first + a * H, first, now);
      const right = share(Math.min(first + b * H, now), first, now);
      drawn.push(
        <button
          key={`${id}-${String(a)}`}
          type="button"
          class={classes.join(" ")}
          aria-pressed={props.chosen === id}
          aria-label={`${issueName(issue)}, ${stateWord(issue)}`}
          style={{
            left: pct(left),
            width: pct(right - left),
            "--i": String(props.order.n++),
          }}
          onClick={() => {
            props.onChoose(id);
          }}
        />,
      );
    }
    const alert = issue.alert_sent_ms;
    if (alert !== null && alert >= first) {
      drawn.push(
        <i
          key={`${id}-pin`}
          class="tl-pin"
          title="Alert sent"
          style={{ left: pct(share(alert, first, now)) }}
        />,
      );
    }
  }
  return <>{drawn}</>;
}

type Service = {
  key: string;
  name: string;
  issues: TimelineIssue[];
};

// The host's services with an issue drawn, in the order they were found, and
// an issue of the host as a whole last.
function services(source: SourceView, issues: TimelineIssue[]): Service[] {
  const found: Service[] = [];
  for (const stream of [...source.streams].sort((a, b) => a.id - b.id)) {
    const mine = issues.filter((i) => i.stream?.id === stream.id);
    if (mine.length > 0) {
      found.push({ key: String(stream.id), name: stream.name, issues: mine });
    }
  }
  const known = new Set(source.streams.map((s) => s.id));
  const rest = issues.filter(
    (i) => i.stream === null || !known.has(i.stream.id),
  );
  if (rest.length > 0) {
    found.push({ key: "host", name: "The whole host", issues: rest });
  }
  return found;
}

// The issue whose words end the row: what needs the owner, else what is
// still going on, else the latest.
function lead(issues: TimelineIssue[]): TimelineIssue | undefined {
  return (
    issues.find((i) => i.bucket === "needs") ??
    issues.find((i) => i.bucket === "live") ??
    issues[issues.length - 1]
  );
}

function More(props: { names: string[] }) {
  const [open, setOpen] = useState(false);
  const { names } = props;
  if (names.length === 0) return null;
  const label =
    names.length > NAMED
      ? "The rest are quiet"
      : `${String(names.length)} more, all quiet`;
  return (
    <div class={open ? "tl-row tl-more open" : "tl-row tl-more"}>
      <div class="tl-lab">
        <button
          type="button"
          aria-expanded={open}
          onClick={() => {
            setOpen(!open);
          }}
        >
          {label}
        </button>
      </div>
      {open && <div class="tl-names">{names.join(", ")}</div>}
    </div>
  );
}

function Host(props: {
  source: SourceView;
  lane: { need: { reason: string } | null; can_wait: number } | undefined;
  issues: TimelineIssue[];
  windows: MaintenanceWindow[];
  axis: Axis;
  narrow: boolean;
  order: { n: number };
  chosen: string | null;
  onChoose: (id: string) => void;
}) {
  const { source, axis } = props;
  const [mark, word] = hostWords(source, props.lane, axis.now);
  const rows = services(source, props.issues);
  const shownIds = new Set(rows.map((r) => r.key));
  const quiet = source.streams
    .filter((s) => !shownIds.has(String(s.id)))
    .map((s) => s.name);
  // A window is told once, on the host its first event was on.
  const told = props.windows.filter(
    (w) => w.events[0]?.source_id === source.id,
  );
  return (
    <>
      <div class="tl-row tl-host">
        <div class="tl-lab">
          {source.name}
          <small>{count(source.events_per_hour)} lines an hour</small>
        </div>
        <div class="tl-track">
          <Bands windows={props.windows} axis={axis} />
          {told.map((w) => {
            const id = `window:${String(w.id)}`;
            const start = share(beganAt(w), axis.first, axis.now);
            const end = share(w.end_ms, axis.first, axis.now);
            const place =
              start > 50
                ? { right: `calc(${pct(100 - start)} + 6px)` }
                : { left: `calc(${pct(end)} + 6px)` };
            return (
              <button
                key={w.id}
                type="button"
                class="tl-burst"
                aria-pressed={props.chosen === id}
                aria-label={`${w.words}: ${burstWords(w)}`}
                style={place}
                onClick={() => {
                  props.onChoose(id);
                }}
              >
                {props.narrow ? count(w.began) : burstWords(w)}
              </button>
            );
          })}
        </div>
        <div class="tl-tail">
          <State mark={mark}>{word}</State>
        </div>
      </div>
      {rows.map((row) => (
        <div
          key={row.key}
          class={
            row.issues.some((i) => i.bucket === "needs")
              ? "tl-row tl-svc needs"
              : "tl-row tl-svc"
          }
        >
          <div class="tl-lab">{row.name}</div>
          <div class="tl-track">
            <Bands windows={props.windows} axis={axis} />
            <Bars
              issues={row.issues}
              axis={axis}
              order={props.order}
              chosen={props.chosen}
              onChoose={props.onChoose}
            />
          </div>
          <div class="tl-tail">
            {issueTail(lead(row.issues) as TimelineIssue, axis.first, axis.now)}
          </div>
        </div>
      ))}
      <More names={quiet} />
    </>
  );
}

// The lines read in each clock hour across the hosts shown.
function linesRead(sources: SourceView[], timeline: TimelineBody): number[] {
  const wanted = new Set(sources.map((s) => s.id));
  const sums = Array.from({ length: timeline.hours }, () => 0);
  for (const found of timeline.volume) {
    if (!wanted.has(found.source_id)) continue;
    found.events.forEach((v, i) => {
      sums[i] = (sums[i] ?? 0) + v;
    });
  }
  return sums;
}

// The strip's columns: an hour each over a day, six over a week, each with
// the lines read and what was sent to the model.
type Strip = { step: number; lines: number[]; sent: number[] };

function strip(
  sources: SourceView[],
  timeline: TimelineBody | null,
  range: Range,
): Strip {
  const step = range === 24 ? 1 : 6;
  if (timeline === null) return { step, lines: [], sent: [] };
  return {
    step,
    lines: columns(linesRead(sources, timeline), step),
    sent: columns(timeline.sent, step),
  };
}

// What the strip's second track says of a column: the more sent, the
// stronger, and never quite gone, so that the track reads as one.
function sentOpacity(sent: number): string {
  return String(Math.min(1, 0.18 + sent / 90));
}

function dayClock(ms: number, now: number): string {
  const day = new Date(ms);
  const today = new Date(now);
  const same =
    day.getFullYear() === today.getFullYear() &&
    day.getMonth() === today.getMonth() &&
    day.getDate() === today.getDate();
  const time = clock(ms, ms);
  return same ? time : `${WEEKDAYS[day.getDay()] ?? ""} ${time}`;
}

type Pointed = { x: number; y: number; column: number; share: number };

// What the column under the pointer held. It follows the pointer alone and
// is hidden from assistive technology, whose bars keep their spoken labels.
function Readout(props: {
  at: Pointed;
  axis: Axis;
  strip: Strip;
  issues: TimelineIssue[];
  windows: MaintenanceWindow[];
}) {
  const { at, axis } = props;
  const span = props.strip.step * H;
  const from = axis.first + at.column * span;
  const to = Math.min(from + span, axis.now);
  const began = [
    ...props.windows
      .filter((w) => beganAt(w) >= from && beganAt(w) < from + span)
      .map((w) => w.words),
    ...props.issues
      .filter((i) => i.first_seen_ms >= from && i.first_seen_ms < from + span)
      .map((i) => `${issueName(i)} began on ${i.source.name}`),
  ];
  const left = Math.min(at.x + 16, window.innerWidth - 220);
  return (
    <div
      class="tl-readout"
      aria-hidden="true"
      style={{ left: `${String(left)}px`, top: `${String(at.y + 18)}px` }}
    >
      <b>{`${dayClock(from, axis.now)} to ${clock(to, to)}`}</b>
      <div>
        <span>Lines read</span>
        <span>{count(props.strip.lines[at.column] ?? 0)}</span>
      </div>
      <div>
        <span>Sent to the model</span>
        <span>{count(props.strip.sent[at.column] ?? 0)}</span>
      </div>
      {began.length > 0 && (
        <p>
          {began.map((line, i) => (
            <span key={i}>{line}</span>
          ))}
        </p>
      )}
    </div>
  );
}

export function Timeline(props: {
  range: Range;
  sources: SourceView[];
  lanes: LanesBody | null;
  timeline: TimelineBody | null;
  failed: boolean;
  windows: MaintenanceWindow[];
  lastReadMs: number | null;
  now: number;
  chosen: string | null;
  onChoose: (id: string) => void;
}) {
  const id = useId();
  const narrow = useNarrow();
  const plot = useRef<HTMLDivElement>(null);
  const [at, setAt] = useState<Pointed | null>(null);
  // The bars are drawn in when the page opens, and only then.
  const [drawing, setDrawing] = useState(true);
  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDrawing(false);
    }, DRAWN_MS);
    return () => {
      window.clearTimeout(timer);
    };
  }, []);
  const order = { n: 0 };
  const week = props.range === 168;
  const first =
    props.timeline?.first_hour_ms ??
    (week ? null : props.lanes?.first_hour_ms) ??
    props.now - (props.now % H) - 23 * H;
  const axis: Axis = { first, now: Math.max(props.now, first + 1) };
  const shown = strip(props.sources, props.timeline, props.range);
  const busiest = Math.max(1, ...shown.lines);
  const width = (100 * shown.step * H) / (axis.now - axis.first);
  const marks = week
    ? everyOther(dayTicks(axis.first, axis.now), narrow)
    : ticks(axis.first, axis.now, narrow ? 6 : 3);
  // A day's tick may sit nearer the time's tag than an hour's, which the
  // layout effect below hides if they meet.
  const nearNow = week ? 0 : H;
  const issues = props.timeline?.issues ?? [];
  const windows = props.windows.filter((w) => w.end_ms > axis.first);
  const named = props.sources.some((s) => s.network !== null);
  const groups: { network: string | null; hosts: SourceView[] }[] = [];
  for (const source of props.sources) {
    const group = groups.find((g) => g.network === source.network);
    if (group === undefined) {
      groups.push({ network: source.network, hosts: [source] });
    } else {
      group.hosts.push(source);
    }
  }
  groups.sort((a, b) =>
    a.network === null
      ? 1
      : b.network === null
        ? -1
        : a.network.localeCompare(b.network),
  );
  const lanesById = new Map(
    (props.lanes?.lanes ?? []).map((l) => [l.source_id, l]),
  );
  const tag = props.lastReadMs ?? props.now;

  // On a narrow screen the time's tag sits inside the axis, and a tick too
  // near it would lie under it.
  useLayoutEffect(() => {
    const root = plot.current;
    const now = root?.querySelector(".tl-now")?.getBoundingClientRect();
    if (root == null || now === undefined) return;
    for (const tick of root.querySelectorAll<HTMLElement>(".tl-tick")) {
      tick.hidden = false;
      tick.hidden = tick.getBoundingClientRect().right > now.left - 4;
    }
  });

  function move(event: MouseEvent) {
    const target = event.target as Element | null;
    const track = target?.closest(".tl-track");
    if (track == null || track.closest(".tl-axis") !== null) {
      setAt(null);
      return;
    }
    const box = track.getBoundingClientRect();
    const part = Math.max(
      0,
      Math.min(0.9999, (event.clientX - box.left) / box.width),
    );
    const span = (axis.now - axis.first) / (shown.step * H);
    setAt({
      x: event.clientX,
      y: event.clientY,
      column: Math.min(
        Math.max(0, shown.lines.length - 1),
        Math.floor(part * span),
      ),
      share: part * 100,
    });
  }

  return (
    <section class={drawing ? "watch drawing" : "watch"} aria-labelledby={id}>
      <div class="watch-head">
        <h2 id={id}>What is happening, and since when</h2>
        <div class="tl-key" aria-hidden="true">
          <span>
            <i class="t-obs" />
            Observation
          </span>
          <span>
            <i class="t-error" />
            Error
          </span>
          <span>
            <i class="t-warning" />
            Warning
          </span>
          <span>
            <i class="t-info" />
            Info
          </span>
          <span>
            <i class="rec" />
            Keeps recurring
          </span>
          <span>
            <i class="mnt" />
            Maintenance
          </span>
          <span>
            <i class="pin" />
            Alert sent
          </span>
        </div>
      </div>
      {props.failed && props.timeline === null && (
        <p class="tl-note">What happened today could not be read.</p>
      )}
      <div
        class="tl-plot"
        ref={plot}
        onMouseMove={move}
        onMouseLeave={() => {
          setAt(null);
        }}
      >
        <div class="tl-row tl-vol">
          <div class="tl-lab">
            {week ? "Lines read each 6 hours" : "Lines read each hour"}
            <br />
            Sent to the model
          </div>
          <div class="tl-track" aria-hidden="true">
            {shown.lines.map((v, i) => {
              const place = {
                left: `calc(${pct(i * width)} + 1px)`,
                width: `calc(${pct(width)} - 2px)`,
              };
              return (
                <Fragment key={i}>
                  <i
                    class="tl-col"
                    style={{
                      ...place,
                      height: `${String(Math.max(2, (v / busiest) * COLUMN))}px`,
                    }}
                  />
                  <i
                    class="tl-sent"
                    style={{
                      ...place,
                      opacity: sentOpacity(shown.sent[i] ?? 0),
                    }}
                  />
                </Fragment>
              );
            })}
          </div>
          <div class="tl-tail">
            <b>{count(shown.lines.reduce((a, v) => a + v, 0))}</b>
            {count(shown.sent.reduce((a, v) => a + v, 0))} sent
          </div>
        </div>
        <div class="tl-row tl-axis" aria-hidden="true">
          <div class="tl-lab" />
          <div class="tl-track">
            {marks
              .filter(
                (t) => t.at > axis.first + 0.4 * H && t.at < axis.now - nearNow,
              )
              .map((t) => (
                <span
                  key={t.at}
                  class="tl-tick"
                  style={{ left: pct(share(t.at, axis.first, axis.now)) }}
                >
                  {t.label}
                </span>
              ))}
            <span class="tl-now">{clock(tag, props.now)}</span>
          </div>
          <div class="tl-tail" />
        </div>
        <div class="tl-rows">
          <div class="tl-grid" aria-hidden="true">
            {marks
              .filter((t) => t.at > axis.first + 0.4 * H)
              .map((t) => (
                <i
                  key={t.at}
                  style={{ left: pct(share(t.at, axis.first, axis.now)) }}
                />
              ))}
            <i class="tl-edge" />
            {at !== null && (
              <i class="tl-cross" style={{ left: pct(at.share) }} />
            )}
          </div>
          {props.sources.length === 0 && (
            <p class="tl-note">No host is turned on.</p>
          )}
          {groups.map((group) => (
            <div key={group.network ?? ""} class="tl-group">
              {named && (
                <div class="tl-net">{group.network ?? "No network"}</div>
              )}
              {group.hosts.map((source) => (
                <Host
                  key={source.id}
                  source={source}
                  lane={lanesById.get(source.id)}
                  issues={issues.filter((i) => i.source.id === source.id)}
                  windows={windows.filter((w) =>
                    w.events.some((e) => e.source_id === source.id),
                  )}
                  axis={axis}
                  narrow={narrow}
                  order={order}
                  chosen={props.chosen}
                  onChoose={props.onChoose}
                />
              ))}
            </div>
          ))}
        </div>
      </div>
      {(props.timeline?.left_out ?? 0) > 0 && (
        <p class="tl-note">
          {props.timeline?.left_out === 1
            ? "1 older issue is not drawn."
            : `${count(props.timeline?.left_out ?? 0)} older issues are not drawn.`}{" "}
          <Link href="/issues">The Issues page</Link> lists every one.
        </p>
      )}
      {at !== null && (
        <Readout
          at={at}
          axis={axis}
          strip={shown}
          issues={issues}
          windows={windows}
        />
      )}
    </section>
  );
}
