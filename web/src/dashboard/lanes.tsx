import type { ComponentChildren } from "preact";
import { useState } from "preact/hooks";

import { clock, count, plural } from "../format";
import { byNetwork } from "../networks";
import { Link } from "../router";
import { type Mark, Panel, State } from "../ui";
import type { SourceView } from "./dashboard";
import {
  HostList,
  hostWords,
  type Lane,
  type LaneMark,
  type LanesBody,
  useLanes,
} from "./hosts";

export type HostsView = "lanes" | "list";
type Shade = 0 | 1 | 2 | 3 | null;

const VIEW_KEY = "panoptes.hosts-view";
const H = 3_600_000;
// The most cells a lane shows; the stylesheet hides the oldest on narrower
// screens, so every width reads the same request.
const LANE_HOURS = 72;
const LIST_HOURS = 24;
const WIDTHS = [72, 48, 24] as const;
const TROUBLE: ReadonlySet<Mark> = new Set(["down", "worse", "new"]);
const NO_LANES: LanesBody = { first_hour_ms: 0, hours: 0, lanes: [] };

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

function Cells(props: { lane: Lane }) {
  const events = props.lane.events.slice(-LANE_HOURS);
  const marks = props.lane.marks.slice(-LANE_HOURS);
  const padding = LANE_HOURS - events.length;
  const shaded = shades(events);
  return (
    <span class="cells" aria-hidden="true">
      {Array.from({ length: padding }, (_, i) => (
        <i key={`pad-${String(i)}`} class="none" />
      ))}
      {shaded.map((shade, i) => (
        <i key={i} class={cellClass(shade, marks[i] ?? null)} />
      ))}
    </span>
  );
}

// The first hour each width shows, from the hub's own hours so that the
// label and the cells agree.
function Ticks(props: { lanes: LanesBody; now: number }) {
  const { lanes, now } = props;
  const last = lanes.first_hour_ms + (lanes.hours - 1) * H;
  return (
    <span class="ticks">
      {lanes.hours > 0 ? (
        WIDTHS.map((n) => (
          <span key={n} class={`from-${String(n)}`}>
            {clock(last - (n - 1) * H, now)}
          </span>
        ))
      ) : (
        <span />
      )}
      <span>now</span>
    </span>
  );
}

function Swatch(props: { kind: string }) {
  return <i class={props.kind} />;
}

export function Lanes(props: {
  sources: SourceView[];
  lanes: LanesBody;
  now?: number;
}) {
  const { lanes } = props;
  const watched = props.sources.filter((s) => s.enabled);
  const byId = new Map(lanes.lanes.map((l) => [l.source_id, l]));
  const words = new Map(
    watched.map((s) => [s.id, hostWords(s, byId.get(s.id))]),
  );
  const troubled = (s: SourceView) =>
    TROUBLE.has((words.get(s.id) ?? ["quiet", ""])[0]);
  const groups = byNetwork(watched, troubled);
  const named = groups.some((g) => g.network !== null);
  if (watched.length === 0) {
    return (
      <p class="body muted">
        {props.sources.length === 0 ? "No hosts yet." : "No host is turned on."}
      </p>
    );
  }
  return (
    <>
      <div class="lane axis" aria-hidden="true">
        <span>Host</span>
        <Ticks lanes={lanes} now={props.now ?? Date.now()} />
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
                    <span class="name">{source.name}</span>
                    {lane === undefined ? (
                      <span class="cells-gap" />
                    ) : (
                      <Cells lane={lane} />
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
    </>
  );
}

function ViewSwitch(props: {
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

// Owns the overview's layout: the hosts full width under the funnel as lanes,
// or as a column beside the issue tables as a list. The tree is the same in
// both views, so the pressed button keeps the focus.
export function HostsSection(props: {
  sources: SourceView[];
  now: number;
  refresh?: unknown;
  children?: ComponentChildren;
}) {
  const [view, setView] = useHostsView();
  const { lanes, failed } = useLanes(
    view === "lanes" ? LANE_HOURS : LIST_HOURS,
    props.refresh ?? null,
  );
  const { sources } = props;
  const streams = sources.reduce((n, s) => n + s.streams.length, 0);
  return (
    <div class={`overview ${view}`}>
      <div class={view === "lanes" ? "host-lanes" : "host-list"}>
        <Panel
          title="Hosts"
          aside={
            <>
              <span>{`${plural(sources.length, "host")}, ${plural(streams, "stream")}`}</span>
              <ViewSwitch view={view} onChange={setView} />
            </>
          }
        >
          {failed && lanes === null && (
            <p class="body muted">The hosts' activity could not be read.</p>
          )}
          {view === "lanes" ? (
            <Lanes
              sources={sources}
              lanes={lanes ?? NO_LANES}
              now={props.now}
            />
          ) : (
            <HostList sources={sources} lanes={lanes} />
          )}
        </Panel>
      </div>
      {props.children}
    </div>
  );
}
