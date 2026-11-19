import type { ComponentChildren } from "preact";
import { useId, useRef, useState } from "preact/hooks";

import { clock, count, kindName, plural } from "../format";
import { Link } from "../router";
import { Panel, State } from "../ui";
import type { SourceView } from "./dashboard";
import {
  HostList,
  hostGroups,
  type Lane,
  type LaneMark,
  type LanesBody,
  lanesById,
} from "./hosts";
import { hostInitials, watchedSince } from "./tiles";

export type HostsView = "lanes" | "list";
type Shade = 0 | 1 | 2 | 3 | null;

const VIEW_KEY = "panoptes.hosts-view";
const H = 3_600_000;
// The most cells a lane shows; the stylesheet hides the oldest on narrower
// screens, so every width reads the same request.
const LANE_HOURS = 72;
const LIST_HOURS = 24;
const WIDTHS = [72, 48, 24] as const;

// The hours each view reads.
export function viewHours(view: HostsView): number {
  return view === "lanes" ? LANE_HOURS : LIST_HOURS;
}

// Thirds of the host's own busiest hour, so that a quiet host still shows its
// rhythm; null is an hour before the host was watched.
export function shades(events: (number | null)[]): Shade[] {
  const busiest = Math.max(0, ...events.map((v) => v ?? 0));
  return events.map((v) => {
    if (v === null) return null;
    if (v <= 0 || busiest === 0) return 0;
    return Math.min(3, Math.max(1, Math.ceil((3 * v) / busiest))) as Shade;
  });
}

function stored(): HostsView {
  try {
    return localStorage.getItem(VIEW_KEY) === "list" ? "list" : "lanes";
  } catch {
    // Storage refused, as in some private windows: the default holds.
    return "lanes";
  }
}

// The choice outlives the visit where the browser keeps storage, and lasts
// the visit where it does not.
export function useHostsView(): [HostsView, (view: HostsView) => void] {
  const [view, setView] = useState<HostsView>(stored);
  function choose(next: HostsView) {
    setView(next);
    try {
      localStorage.setItem(VIEW_KEY, next);
    } catch {
      // Not remembered, but still switched.
    }
  }
  return [view, choose];
}

function cellClass(shade: Shade, mark: LaneMark | null): string {
  if (mark !== null) return mark;
  return shade === null ? "none" : `s${String(shade)}`;
}

// Cells carry their place in the row only while the lanes sweep in, so that
// each starts a little after the one before it.
export function Cells(props: {
  lane: Lane;
  since?: string | null;
  sweep?: boolean;
  fresh?: number;
}) {
  const events = props.lane.events.slice(-LANE_HOURS);
  const marks = props.lane.marks.slice(-LANE_HOURS);
  const padding = LANE_HOURS - events.length;
  const shaded = shades(events);
  const newest = shaded.length - 1;
  const fresh = props.fresh ?? 0;
  // The hours before the first watched one, which the note is written over.
  const unwatched =
    padding +
    Math.max(
      0,
      events.findIndex((v) => v !== null),
    );
  return (
    <span class="cells" aria-hidden="true">
      {props.since != null && (
        <span class="since" style={`--n: ${String(unwatched)}`}>
          {props.since}
        </span>
      )}
      {Array.from({ length: padding }, (_, i) => (
        <i
          key={`pad-${String(i)}`}
          class="none"
          style={props.sweep === true ? `--c: ${String(i)}` : undefined}
        />
      ))}
      {shaded.map((shade, i) => {
        const latest = fresh > 0 && i === newest;
        // A new key makes the newest hour a new element, so that its mark
        // plays again with each read.
        return (
          <i
            key={latest ? `fresh-${String(fresh)}` : i}
            class={`${cellClass(shade, marks[i] ?? null)}${latest ? " fresh" : ""}`}
            style={
              props.sweep === true ? `--c: ${String(padding + i)}` : undefined
            }
          />
        );
      })}
    </span>
  );
}

// The first hour each width shows, from the hub's own hours once they are
// read so that the label and the cells agree.
// With the time of the last read, the end of the strip is a tag with it.
export function Ticks(props: {
  lanes: LanesBody | null;
  now: number;
  read?: number | null;
}) {
  const { lanes, now, read } = props;
  const last =
    lanes === null || lanes.hours === 0
      ? Math.floor(now / H) * H
      : lanes.first_hour_ms + (lanes.hours - 1) * H;
  return (
    <span class="ticks">
      {WIDTHS.map((n) => (
        <span key={n} class={`from-${String(n)}`}>
          {clock(last - (n - 1) * H, now)}
        </span>
      ))}
      {read == null ? (
        <span>now</span>
      ) : (
        <span class="read-tag">{clock(read, now)}</span>
      )}
    </span>
  );
}

function Swatch(props: { kind: string }) {
  return <i class={props.kind} />;
}

// What the cells' shades and colours say, for every lane on a page.
export function LaneKey() {
  return (
    <div class="lane-key" aria-hidden="true">
      <span>
        <Swatch kind="s1" />
        <Swatch kind="s2" />
        <Swatch kind="s3" />
        Activity, low to high
      </span>
      <span>
        <Swatch kind="now" />
        Needs attention now
      </span>
      <span>
        <Swatch kind="earlier" />
        Open earlier
      </span>
      <span>
        <Swatch kind="alerted" />
        Alert sent, since resolved
      </span>
      <span>
        <Swatch kind="down" />
        Unreachable
      </span>
    </div>
  );
}

// Whether the lanes have been swept in during this visit. The first drawing
// of them does, and a later one, after a visit to another page or another
// view, only shows them.
let swept = false;

export function resetSweep() {
  swept = false;
}

// Whether this drawing is the settled kind, and how many reads have been
// drawn, so that the newest hour can mark each read after the first.
function useDrawing(lanes: LanesBody | null) {
  const held = useRef<{
    settled: boolean | null;
    body: LanesBody | null;
    reads: number;
  }>({ settled: null, body: null, reads: 0 });
  const state = held.current;
  if (lanes !== null && lanes !== state.body) {
    state.body = lanes;
    state.reads += 1;
    if (state.settled === null) {
      state.settled = swept;
      swept = true;
    }
  }
  return { settled: state.settled === true, reads: state.reads };
}

export function Lanes(props: {
  sources: SourceView[];
  lanes: LanesBody | null;
  now: number;
  lastReadMs: number | null;
}) {
  const watched = props.sources.filter((s) => s.enabled);
  const byId = lanesById(props.lanes);
  const { words, groups, named } = hostGroups(watched, byId);
  const { settled, reads } = useDrawing(props.lanes);
  if (watched.length === 0) {
    return (
      <p class="muted">
        {props.sources.length === 0 ? "No hosts yet." : "No host is turned on."}
      </p>
    );
  }
  return (
    <div class={settled ? "lanes settled" : "lanes"}>
      <div class="lane lane-head" aria-hidden="true">
        <span>Host</span>
        <Ticks lanes={props.lanes} now={props.now} read={props.lastReadMs} />
        <span class="num rate">Lines an hour</span>
        <span class="say">State</span>
      </div>
      {groups.map((group) => (
        <div key={group.network ?? ""} class="net-group">
          {named && (
            <div class="net">
              <h3>{group.network ?? "No network"}</h3>
              <span>{plural(group.hosts.length, "host")}</span>
            </div>
          )}
          <ul class="rows">
            {group.hosts.map((source) => {
              const [mark, word] = words.get(source.id) ?? ["quiet", ""];
              const lane = byId.get(source.id);
              return (
                <li key={source.id}>
                  <Link
                    class="lane"
                    href={`/hosts/${String(source.id)}`}
                    aria-label={`${source.name}: ${word}`}
                  >
                    <span class="name">
                      <span class="tile" aria-hidden="true">
                        {hostInitials(source.name)}
                      </span>
                      <span class="who">
                        <b>{source.name}</b>
                        <small>{kindName(source.kind)}</small>
                      </span>
                    </span>
                    {lane === undefined || props.lanes === null ? (
                      <span class="cells-gap" />
                    ) : (
                      <Cells
                        lane={lane}
                        since={watchedSince(
                          lane,
                          props.lanes.first_hour_ms,
                          props.now,
                        )}
                        sweep={!settled}
                        fresh={reads > 1 ? reads : 0}
                      />
                    )}
                    <span class="num rate">
                      {count(source.events_per_hour)}
                    </span>
                    <span class="say">
                      <State mark={mark}>{word}</State>
                    </span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </div>
  );
}

export function ViewSwitch(props: {
  view: HostsView;
  onChange: (view: HostsView) => void;
}) {
  const options: [HostsView, string][] = [
    ["lanes", "Lanes"],
    ["list", "List"],
  ];
  return (
    <div class="view-switch" role="group" aria-label="Hosts view">
      {options.map(([value, label]) => (
        <button
          key={value}
          type="button"
          aria-pressed={props.view === value}
          onClick={() => {
            props.onChange(value);
          }}
        >
          {label}
        </button>
      ))}
    </div>
  );
}

// The lanes are a watch window of their own, with the key in its heading.
function Window(props: { counted: string; children: ComponentChildren }) {
  const id = useId();
  return (
    <section class="window" aria-labelledby={id}>
      <div class="win-top">
        <div class="win-title">
          <h2 id={id}>Hosts</h2>
          <span>{props.counted}</span>
        </div>
        <LaneKey />
      </div>
      {props.children}
    </section>
  );
}

// Lays out the overview: the hosts full width under the funnel as lanes in
// the watch window, or as a column beside the issue tables as a list. The
// dashboard reads the lanes beside its own read and holds the choice, and its
// switch sits in the verdict's row, so that the tree here changes without the
// pressed button losing the focus.
export function HostsSection(props: {
  sources: SourceView[];
  now: number;
  view: HostsView;
  lanes: LanesBody | null;
  failed: boolean;
  lastReadMs: number | null;
  children?: ComponentChildren;
}) {
  const { sources, view, lanes } = props;
  const shown = view === "lanes" ? sources.filter((s) => s.enabled) : sources;
  const off = sources.length - shown.length;
  const streams = shown.reduce((n, s) => n + s.streams.length, 0);
  const counted = `${plural(shown.length, "host")}, ${plural(streams, "stream")}`;
  const heading = off > 0 ? `${counted}, ${count(off)} turned off` : counted;
  const unread = props.failed && lanes === null && (
    <p class={view === "list" ? "body muted" : "muted"}>
      The hosts' activity could not be read.
    </p>
  );
  return (
    <div class={view === "list" ? "overview list" : "overview across"}>
      <div class={view === "lanes" ? "host-lanes" : "host-list"}>
        {view === "lanes" ? (
          <Window counted={heading}>
            {unread}
            <Lanes
              sources={sources}
              lanes={lanes}
              now={props.now}
              lastReadMs={props.lastReadMs}
            />
          </Window>
        ) : (
          <Panel title="Hosts" aside={<span>{heading}</span>}>
            {unread}
            <HostList sources={sources} lanes={lanes} />
          </Panel>
        )}
      </div>
      {props.children}
    </div>
  );
}
