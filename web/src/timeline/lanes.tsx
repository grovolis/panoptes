import type { ComponentChildren, RefObject } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { plural } from "../format";
import { kept, readKept } from "../kept";
import { messageOf } from "../ui";
import {
  clockOf,
  filterOf,
  type Lane,
  type LaneGroup,
  type Mark,
  ticksOf,
  type Tone,
  type WindowBody,
  windowWords,
} from "./lanes-model";
import { eventRow } from "./model";

// What each mark is called, for the key and in the order it lists them.
const TONES: [Tone, string][] = [
  ["needs", "Needs you"],
  ["on", "Still going"],
  ["quiet", "Came and went"],
  ["maint", "Maintenance"],
  ["down", "Out of reach"],
  ["spike", "Logging far more than usual"],
  ["silent", "Silent"],
  ["upd", "Update"],
  ["alert", "Alert"],
  ["new", "New service"],
  ["gone", "Service gone"],
];

// The marks drawn just now and what each means: one that is nowhere on the
// lanes needs no explaining.
export function KeyList(props: { marks: Mark[] }) {
  const drawn = new Set(props.marks.map((mark) => mark.tone));
  return (
    <ul>
      {TONES.filter(([tone]) => drawn.has(tone)).map(([tone, words]) => (
        <li key={tone}>
          <i class={`tl-swatch t-${tone}`} aria-hidden="true" />
          {words}
        </li>
      ))}
    </ul>
  );
}

// The lanes' own read: what overlaps their window.
export function useWindow(path: string) {
  const [body, setBody] = useState<WindowBody | undefined>(() =>
    kept<WindowBody>(path),
  );
  const [error, setError] = useState<string | null>(null);
  // The path the body is of, and the one the hub itself last answered.
  const [of, setOf] = useState(path);
  const [answered, setAnswered] = useState<string | null>(null);
  const live = useRef(0);

  async function read() {
    const mine = ++live.current;
    try {
      const found = await readKept<WindowBody>(path);
      if (mine !== live.current) return;
      setBody(found);
      setOf(path);
      setAnswered(path);
      setError(null);
    } catch (failed) {
      if (mine === live.current) setError(messageOf(failed));
    }
  }

  useEffect(() => {
    setError(null);
    const had = kept<WindowBody>(path);
    if (had !== undefined) {
      setBody(had);
      setOf(path);
    }
    void read();
    return () => {
      live.current += 1;
    };
  }, [path]);

  return {
    // Until another window is read the one before it stays, but never one read
    // for another filter, whose marks are not what is asked for.
    body: filterOf(of) === filterOf(path) ? body : undefined,
    error,
    read,
    drawn: body !== undefined && of === path,
    fresh: answered === path,
  };
}

function labelOf(mark: Mark): string {
  const row = eventRow(mark.event, 0);
  const where =
    mark.stream === null
      ? ""
      : `, ${mark.stream.name} on ${mark.event.source.name}`;
  return `${row?.name ?? ""}${where}, ${clockOf(mark.start)}`;
}

// Where a time falls across the window, in percent; before it is below
// nought, since earlier time goes on to the left of the clock.
function pct(at: number, from: number, to: number): number {
  return ((at - from) / (to - from)) * 100;
}

// The canvas's own margins beside the clock, which the stylesheet gives it: a
// bar that began before the window, or outlasts it, runs on to its edge.
const LEFT = 16;
const LEFT_OF_LIST = 392;
const RIGHT = 64;

function MarkButton(props: {
  mark: Mark;
  lane: Lane;
  from: number;
  to: number;
  // How far left of the clock the canvas goes.
  room: number;
  chosen: boolean;
  inTabOrder: boolean;
  onChoose: (mark: Mark, lane: string) => void;
  onKey: (event: KeyboardEvent, lane: Lane, mark: Mark) => void;
}) {
  const { mark, from, to } = props;
  // Its round end is drawn past the edge.
  const left = `max(-${String(props.room + 20)}px, ${String(pct(mark.start, from, to))}%)`;
  // A window of maintenance is often minutes, and its hatch needs some width.
  const least = mark.tone === "maint" || mark.tone === "down" ? 14 : 6;
  return (
    <button
      type="button"
      class={`tl-mark t-${mark.tone}${mark.end === null ? " point" : ""}`}
      style={
        mark.end === null
          ? { left: `${String(pct(mark.start, from, to))}%` }
          : {
              left,
              width: `max(${String(least)}px, min(100% + ${String(RIGHT)}px, ${String(pct(mark.end, from, to))}%) - ${left})`,
            }
      }
      aria-label={labelOf(mark)}
      aria-pressed={props.chosen}
      title={labelOf(mark)}
      tabIndex={props.inTabOrder ? 0 : -1}
      data-mark={`${props.lane.key}|${mark.key}`}
      onClick={() => {
        props.onChoose(mark, props.lane.key);
      }}
      onKeyDown={(event) => {
        props.onKey(event, props.lane, mark);
      }}
    />
  );
}

export type CanvasProps = {
  groups: LaneGroup[];
  from: number;
  to: number;
  now: number;
  chosen: Mark | null;
  // A service's mark is on its host's lane too, so which was pressed is told.
  onChoose: (mark: Mark, lane: string) => void;
  canvas: RefObject<HTMLDivElement | null>;
  // What is said over the lanes: that they are being read, or hold nothing.
  children?: ComponentChildren;
};

// Every host on one clock: a band for each host and, when it is opened, for
// each of its services, with the time held along the top.
export function LanesCanvas(
  props: CanvasProps & {
    // Whether the list stands at the left of the clock.
    withList: boolean;
    open: ReadonlySet<number>;
    onOpen: (host: number) => void;
  },
) {
  const { groups, from, to, now, chosen, canvas } = props;
  const [cursor, setCursor] = useState<number | null>(null);
  const clock = useRef<HTMLDivElement>(null);
  const room = props.withList ? LEFT_OF_LIST : LEFT;
  const ticks = ticksOf(from, to, now);
  const showsNow = now >= from && now <= to + 60_000;
  const at = (ms: number) => ({ left: `${String(pct(ms, from, to))}%` });
  const placed = groups.flatMap((group) =>
    group.rows.flatMap((row) => [row.lane, ...row.services]),
  );

  const focusMark = (lane: Lane, mark: Mark) => {
    const found = canvas.current?.querySelector<HTMLElement>(
      `[data-mark="${CSS.escape(`${lane.key}|${mark.key}`)}"]`,
    );
    found?.focus();
  };

  const onKey = (event: KeyboardEvent, lane: Lane, mark: Mark) => {
    const inTime = [...lane.marks].sort((a, b) => a.start - b.start);
    const at = inTime.findIndex((m) => m.key === mark.key);
    let next: [Lane, Mark] | null = null;
    if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
      const step = event.key === "ArrowRight" ? 1 : -1;
      const other = inTime[at + step];
      if (other !== undefined) next = [lane, other];
    } else if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const step = event.key === "ArrowDown" ? 1 : -1;
      const index = placed.findIndex((p) => p.key === lane.key);
      for (let i = index + step; i >= 0 && i < placed.length; i += step) {
        const other = placed[i];
        if (other === undefined || other.marks.length === 0) continue;
        const nearest = [...other.marks].sort(
          (a, b) =>
            Math.abs(a.start - mark.start) - Math.abs(b.start - mark.start),
        )[0];
        if (nearest !== undefined) next = [other, nearest];
        break;
      }
    } else {
      return;
    }
    event.preventDefault();
    if (next !== null) focusMark(...next);
  };

  const run = (lane: Lane) => {
    const first = [...lane.marks].sort((a, b) => a.start - b.start)[0];
    const tabbed = lane.marks.find((m) => m.key === chosen?.key) ?? first;
    return (
      <div
        class="tl-in"
        role="group"
        aria-label={
          lane.stream === null
            ? lane.host.name
            : `${lane.stream.name} on ${lane.host.name}`
        }
      >
        {lane.marks.map((mark) => (
          <MarkButton
            key={mark.key}
            mark={mark}
            lane={lane}
            from={from}
            to={to}
            room={room}
            chosen={mark.key === chosen?.key}
            inTabOrder={mark.key === tabbed?.key}
            onChoose={props.onChoose}
            onKey={onKey}
          />
        ))}
        {lane.marks
          .filter((mark) => mark.tone === "maint" && mark.end !== null)
          .map((mark) => (
            <span
              key={`${mark.key}:n`}
              class="tl-count"
              aria-hidden="true"
              style={{
                left: `calc(max(${String(pct(mark.end ?? mark.start, from, to))}%, ${String(pct(mark.start, from, to))}% + 14px) + 6px)`,
              }}
            >
              {plural(mark.event.window?.began ?? 0, "issue")}
            </span>
          ))}
      </div>
    );
  };

  return (
    <div class="tl-canvas" ref={canvas}>
      <div
        class="tl-lanes"
        onPointerMove={(event) => {
          if (event.pointerType !== "mouse") return;
          // Over a name the pointer is at no time.
          if ((event.target as Element).closest(".tl-host") !== null) {
            setCursor(null);
            return;
          }
          const box = clock.current?.getBoundingClientRect();
          if (box === undefined || box.width <= 0) return;
          const along = (event.clientX - box.left) / box.width;
          setCursor(along < 0 || along > 1 ? null : along);
        }}
        onPointerLeave={() => {
          setCursor(null);
        }}
      >
        <div class="tl-clock" aria-hidden="true">
          <div class="tl-in" ref={clock}>
            {ticks.map((tick) => (
              <span key={tick.at} class="tl-hour" style={at(tick.at)}>
                {tick.words}
              </span>
            ))}
            {showsNow && (
              <span class="tl-hour now" style={at(Math.min(now, to))}>
                now
              </span>
            )}
            {cursor !== null && (
              <span
                class="tl-cursor-time"
                style={{ left: `${String(cursor * 100)}%` }}
              >
                {clockOf(from + cursor * (to - from))}
              </span>
            )}
          </div>
        </div>
        <div class="tl-lines" aria-hidden="true">
          <div class="tl-in">
            {ticks.map((tick) => (
              <i key={tick.at} style={at(tick.at)} />
            ))}
            {showsNow && <i class="now" style={at(Math.min(now, to))} />}
            {cursor !== null && (
              <i class="cursor" style={{ left: `${String(cursor * 100)}%` }} />
            )}
          </div>
        </div>
        <p class="tl-window">{windowWords(from, to, now)}</p>
        {props.children}
        {groups.map((group) => (
          <div key={group.network ?? ""} class="tl-group">
            {group.network !== null && (
              <p class="tl-network">{group.network}</p>
            )}
            {group.rows.map((row) => (
              <div key={row.lane.key} class="tl-of-host">
                <div class="tl-lane">
                  <button
                    type="button"
                    class="tl-host"
                    aria-expanded={props.open.has(row.lane.host.id)}
                    title={row.lane.host.name}
                    onClick={() => {
                      props.onOpen(row.lane.host.id);
                    }}
                  >
                    {row.lane.host.name}
                    {row.needs && <span class="sr">, needs you</span>}
                  </button>
                  {run(row.lane)}
                </div>
                {row.services.map((lane) => (
                  <div key={lane.key} class="tl-lane service">
                    <span class="tl-host service" title={lane.stream?.name}>
                      {lane.stream?.name}
                    </span>
                    {run(lane)}
                  </div>
                ))}
              </div>
            ))}
          </div>
        ))}
      </div>
    </div>
  );
}

function along(at: number, from: number, to: number): number {
  // From the top, newest first.
  return ((to - Math.min(to, Math.max(from, at))) / (to - from)) * 100;
}

// The lanes turned on their side: time runs down, newest at the top, and a
// column for each host, or for each service of the host opened.
export function Columns(
  props: CanvasProps & {
    opened: number | null;
    onOpen: (host: number | null) => void;
  },
) {
  const { from, to, now } = props;
  const rows = props.groups.flatMap((group) => group.rows);
  const opened = rows.find((row) => row.lane.host.id === props.opened) ?? null;
  const columns =
    opened === null
      ? rows.map((row) => ({
          lane: row.lane,
          name: row.lane.host.name,
          needs: row.needs,
        }))
      : opened.services.map((lane) => ({
          lane,
          name: lane.stream?.name ?? "",
          needs: lane.marks.some((mark) => mark.tone === "needs"),
        }));
  const hours = ticksOf(from, to, now);
  const down = (ms: number) => ({ top: `${String(along(ms, from, to))}%` });
  // The way back to the hosts stands over the hours, and needs more room.
  const first = opened === null ? "52px" : "84px";
  return (
    <div class="tl-canvas" ref={props.canvas}>
      {props.children}
      <div
        class="tl-columns"
        style={{
          gridTemplateColumns: `${first} repeat(${String(Math.max(1, columns.length))}, minmax(64px, 1fr))`,
        }}
      >
        <div class="tl-corner">
          {opened !== null && (
            <button
              type="button"
              class="tl-host"
              onClick={() => {
                props.onOpen(null);
              }}
            >
              All hosts
            </button>
          )}
        </div>
        {columns.map(({ lane, name, needs }) => {
          const look = needs ? "tl-host needs" : "tl-host";
          return (
            <div key={lane.key} class="tl-over">
              {lane.stream === null ? (
                <button
                  type="button"
                  class={look}
                  aria-label={`${name}: show its services`}
                  onClick={() => {
                    props.onOpen(lane.host.id);
                  }}
                >
                  {name}
                </button>
              ) : (
                <span class={look}>{name}</span>
              )}
            </div>
          );
        })}
        <div class="tl-hours" aria-hidden="true">
          {to >= now - 60_000 && (
            <span class="tl-hour now" style={{ top: "0%" }}>
              now
            </span>
          )}
          {hours.map((tick) => (
            <span key={tick.at} class="tl-hour" style={down(tick.at)}>
              {tick.words}
            </span>
          ))}
        </div>
        {columns.map(({ lane }) => (
          <div
            key={lane.key}
            class="tl-column"
            role="group"
            aria-label={
              lane.stream === null
                ? lane.host.name
                : `${lane.stream.name} on ${lane.host.name}`
            }
          >
            {hours.map((tick) => (
              <i key={tick.at} style={down(tick.at)} />
            ))}
            {lane.marks.map((mark) => {
              const top = along(mark.end ?? mark.start, from, to);
              const height = along(mark.start, from, to) - top;
              return (
                <button
                  key={mark.key}
                  type="button"
                  class={`tl-mark upright t-${mark.tone}${mark.end === null ? " point" : ""}`}
                  style={
                    mark.end === null
                      ? { top: `${String(top)}%` }
                      : {
                          top: `${String(top)}%`,
                          height: `max(6px, ${String(height)}%)`,
                        }
                  }
                  aria-label={labelOf(mark)}
                  aria-pressed={mark.key === props.chosen?.key}
                  onClick={() => {
                    props.onChoose(mark, lane.key);
                  }}
                />
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
}
