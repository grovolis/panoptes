import type { ComponentChildren } from "preact";
import { useEffect, useId, useState } from "preact/hooks";

import { api } from "../api";
import type { SourceView, StreamView } from "../dashboard/dashboard";
import type { Lane, LanesBody } from "../dashboard/hosts";
import { clock, count, longDate, plural } from "../format";
import { dayIndex, hoursSince } from "../issues/hours";
import { Link } from "../router";
import { kindLine } from "./frame";
import {
  changeWords,
  firstRead,
  type HostChange,
  reachOf,
  type Service,
  serviceState,
  type Sort,
  type SortKey,
  sortServices,
  weekTime,
} from "./model";
import type { Source } from "./sources";

// What the page knows of the chosen host beyond the source itself.
export type HostContext = {
  // Its state, figures and streams, which the page stands without.
  view: SourceView | undefined;
  lanes: LanesBody | null;
  // The networks already used, offered when one is changed.
  networks: string[];
  now: number;
};

type Changes =
  | { kind: "loading" }
  | { kind: "failed" }
  | { kind: "shown"; changes: HostChange[] };

function useChanges(id: number): Changes {
  const [changes, setChanges] = useState<Changes>({ kind: "loading" });
  useEffect(() => {
    const controller = new AbortController();
    setChanges({ kind: "loading" });
    api<{ changes: HostChange[] }>(
      "GET",
      `/api/sources/${String(id)}/changes`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setChanges({ kind: "shown", changes: body.changes });
      },
      () => {
        if (!controller.signal.aborted) setChanges({ kind: "failed" });
      },
    );
    return () => {
      controller.abort();
    };
  }, [id]);
  return changes;
}

// What the host runs, as its top line says it after where it is.
function runs(source: Source, view: SourceView | undefined): string | null {
  if (source.kind === "home_assistant") {
    const core = view?.streams.find((s) => s.key === "ha:core");
    return core?.version == null ? null : `Core ${core.version}`;
  }
  const versions = view?.versions ?? {};
  const said = [
    versions.docker === undefined ? null : `Docker ${versions.docker}`,
    versions.kernel === undefined ? null : `kernel ${versions.kernel}`,
  ].filter((s): s is string => s !== null);
  return said.length === 0 ? null : said.join(", ");
}

function where(source: Source, view: SourceView | undefined): string {
  const net =
    source.network === null || source.network === ""
      ? kindLine(source.kind)
      : `${kindLine(source.kind)} on the ${source.network} network`;
  const what = runs(source, view);
  return what === null ? `${net}.` : `${net}. ${what}.`;
}

function Facts(props: { view: SourceView | undefined; now: number }) {
  const { view, now } = props;
  if (view === undefined) return null;
  const silent = view.streams.filter((s) => s.state === "silent").length;
  return (
    <div class="hp-facts">
      <div>
        <b>
          {view.last_read_ms === null
            ? "Not yet"
            : clock(view.last_read_ms, now)}
        </b>
        Last read
      </div>
      <div>
        <b>{count(view.events_per_hour)}</b>
        Lines an hour
      </div>
      <div>
        <b>
          {count(view.streams.length)}
          {silent > 0 ? `, ${count(silent)} silent` : ""}
        </b>
        Services
      </div>
      <div>
        <b>
          {view.created_ms === undefined
            ? "Not known"
            : longDate(view.created_ms, now)}
        </b>
        Watched since
      </div>
    </div>
  );
}

function ReachLine(props: {
  lane: Lane | undefined;
  lanes: LanesBody | null;
  name: string;
  now: number;
}) {
  const { lanes } = props;
  if (lanes === null) return null;
  const reach = reachOf(
    props.lane,
    lanes.first_hour_ms,
    lanes.hours,
    props.now,
  );
  const days = Math.round(lanes.hours / 24);
  return (
    <>
      <div class="hp-reach">
        <span>{`In reach, last ${String(days)} days`}</span>
        <div
          class="hp-track"
          role="img"
          aria-label={`${props.name}: ${reach.words}${reach.stretches.some((s) => s.kind === "mnt") ? ", with maintenance" : ""}.`}
        >
          {reach.stretches.map((s) => (
            <i
              key={`${s.kind}${String(s.from)}`}
              class={s.kind === "gap" ? "hp-gap" : "hp-mnt"}
              style={{
                left: `${String(s.from * 100)}%`,
                width: `${String((s.to - s.from) * 100)}%`,
              }}
            />
          ))}
        </div>
        <span class="hp-tail">{reach.words}</span>
      </div>
      <div class="hp-reach hp-days" aria-hidden="true">
        <span />
        <div class="hp-track">
          {reach.days.map((d) => (
            <span
              key={d.label}
              class="hp-day"
              style={{ left: `${String(d.at * 100)}%` }}
            >
              {d.label}
            </span>
          ))}
        </div>
        <span />
      </div>
    </>
  );
}

const COLUMNS: [SortKey | null, string, boolean][] = [
  ["name", "Service", false],
  ["state", "State", false],
  ["rate", "Lines an hour", true],
  ["issues", "Open issues", true],
  [null, "Last 7 days", false],
  [null, "Last line", false],
];

const H = 3_600_000;
const WEEK = 7;
// The tallest a day's bar is drawn, in pixels.
const TALLEST = 18;

type Volume = {
  first_hour_ms: number;
  hours: number;
  streams: Map<number, number[]>;
};

// Each of the host's streams with its lines by the hour over the week from
// midnight six days ago, read once for the whole table.
function useVolume(id: number, now: number): Volume | null {
  const hours = hoursSince(now, WEEK);
  const [read, setRead] = useState<{ key: string; found: Volume } | null>(null);
  const key = `${String(id)}:${String(hours)}`;
  useEffect(() => {
    const controller = new AbortController();
    api<{
      first_hour_ms: number;
      hours: number;
      streams: { id: number; events: number[] }[];
    }>(
      "GET",
      `/api/sources/${String(id)}/hours?hours=${String(hours)}`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        if (controller.signal.aborted) return;
        setRead({
          key,
          found: {
            first_hour_ms: body.first_hour_ms,
            hours: body.hours,
            streams: new Map(body.streams.map((s) => [s.id, s.events])),
          },
        });
      },
      // Without it the column stays empty, as before it came.
      () => undefined,
    );
    return () => {
      controller.abort();
    };
  }, [key]);
  return read !== null && read.key === key ? read.found : null;
}

// A day's lines summed from its hours, oldest day first.
function daily(events: number[], volume: Volume, now: number): number[] {
  const found = Array.from({ length: WEEK }, () => 0);
  events.forEach((n, offset) => {
    const day = dayIndex(volume.first_hour_ms + offset * H, now, WEEK);
    if (day !== null) found[day] = (found[day] ?? 0) + n;
  });
  return found;
}

// Seven bars, a day each, each as tall as its lines against the busiest.
function Week(props: { days: number[] | null }) {
  if (props.days === null) return null;
  const days = props.days;
  const busiest = Math.max(1, ...days);
  const logged = days.filter((v) => v > 0).length;
  return (
    <span
      class="hp-week"
      role="img"
      aria-label={
        logged === 0
          ? "No lines in the last 7 days"
          : `${count(days.reduce((a, v) => a + v, 0))} lines on ${plural(logged, "day")} of the last 7`
      }
    >
      {days.map((v, i) => (
        <i
          key={i}
          class={v > 0 ? undefined : "z"}
          style={{
            height: `${String(v > 0 ? Math.max(4, Math.round((v / busiest) * TALLEST)) : 2)}px`,
          }}
        />
      ))}
    </span>
  );
}

function Services(props: {
  source: number;
  streams: StreamView[];
  changes: HostChange[];
  waiting: boolean;
  now: number;
}) {
  const { streams, now } = props;
  const volume = useVolume(props.source, now);
  const [only, setOnly] = useState(false);
  const [sort, setSort] = useState<Sort>({ key: "look", dir: 1 });
  const id = useId();
  const first = firstRead(streams);
  const all: Service[] = streams.map((stream) => ({
    stream,
    state: serviceState(stream, first, props.changes, now),
  }));
  const looked = all.filter((s) => s.state.look !== "log");
  const rows = sortServices(only ? looked : all, sort);

  function sortBy(key: SortKey) {
    setSort((was) =>
      was.key === key
        ? { key, dir: was.dir === 1 ? -1 : 1 }
        : { key, dir: key === "rate" || key === "issues" ? -1 : 1 },
    );
  }

  return (
    <section aria-labelledby={id}>
      <div class="hp-sec">
        <h3 id={id}>Services</h3>
        {streams.length > 0 && (
          <div class="hp-chips" role="group" aria-label="Which services">
            <button
              type="button"
              class="hp-chip"
              aria-pressed={only ? "false" : "true"}
              onClick={() => {
                setOnly(false);
              }}
            >
              {`All ${count(all.length)}`}
            </button>
            <button
              type="button"
              class="hp-chip"
              aria-pressed={only ? "true" : "false"}
              onClick={() => {
                setOnly(true);
              }}
            >
              {`Changed or silent ${count(looked.length)}`}
            </button>
          </div>
        )}
      </div>
      {streams.length === 0 ? (
        <p class="hp-empty">
          {props.waiting
            ? "Nothing is read until the host is paired."
            : "No services yet."}
        </p>
      ) : (
        <div class="hp-tablewrap">
          <table class="hp-table">
            <thead>
              <tr>
                {COLUMNS.map(([key, name, num]) => {
                  if (key === null) {
                    return (
                      <th key={name} class="hp-plain" scope="col">
                        {name}
                      </th>
                    );
                  }
                  const on = sort.key === key;
                  return (
                    <th
                      key={name}
                      scope="col"
                      class={num ? "hp-num" : undefined}
                      aria-sort={
                        on
                          ? sort.dir === 1
                            ? "ascending"
                            : "descending"
                          : undefined
                      }
                    >
                      <button
                        type="button"
                        onClick={() => {
                          sortBy(key);
                        }}
                      >
                        {name}
                        <span class="hp-dir" aria-hidden="true">
                          {on ? (sort.dir === 1 ? "↑" : "↓") : ""}
                        </span>
                      </button>
                    </th>
                  );
                })}
              </tr>
            </thead>
            <tbody>
              {rows.map(({ stream, state }) => (
                <tr
                  key={stream.id}
                  class={state.look === "gone" ? "hp-gone" : undefined}
                >
                  <td class="hp-svc">
                    <Link
                      href={`/logs?stream=${String(stream.id)}`}
                      title="Read its logs"
                    >
                      <span>{stream.name}</span>
                    </Link>
                    {(stream.version ?? stream.image) != null && (
                      <small>{stream.version ?? stream.image}</small>
                    )}
                  </td>
                  <td>
                    <span class={`hp-st ${state.look}`}>{state.word}</span>
                  </td>
                  <td class="hp-num">{count(stream.events_per_hour)}</td>
                  <td class="hp-num">
                    {stream.open_issues > 0 ? (
                      <Link
                        href={`/issues?view=table&stream=${String(stream.id)}`}
                        aria-label={`${count(stream.open_issues)} open issues of ${stream.name}`}
                      >
                        {count(stream.open_issues)}
                      </Link>
                    ) : (
                      "0"
                    )}
                  </td>
                  <td>
                    <Week
                      days={
                        volume === null
                          ? null
                          : daily(
                              volume.streams.get(stream.id) ?? [],
                              volume,
                              now,
                            )
                      }
                    />
                  </td>
                  <td class="hp-last">
                    {stream.last_event_ms === null ? (
                      "None yet"
                    ) : (
                      <time
                        dateTime={new Date(stream.last_event_ms).toISOString()}
                      >
                        {weekTime(stream.last_event_ms, now)}
                      </time>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function Changed(props: { changes: Changes; now: number }) {
  const { changes } = props;
  const id = useId();
  return (
    <section class="hp-changes" aria-labelledby={id}>
      <div class="hp-sec">
        <h3 id={id}>What changed here</h3>
        <span class="hp-aside">Last 7 days</span>
      </div>
      {changes.kind === "failed" && (
        <p class="hp-empty">What changed could not be read.</p>
      )}
      {changes.kind === "shown" &&
        (changes.changes.length === 0 ? (
          <p class="hp-empty">Nothing changed in what it runs.</p>
        ) : (
          <ul>
            {changes.changes.map((change) => {
              const words = changeWords(change, props.now);
              return (
                <li
                  key={`${String(change.at_ms)}-${String(change.stream.id)}-${change.kind}`}
                >
                  <time dateTime={new Date(change.at_ms).toISOString()}>
                    {words.when}
                  </time>
                  <span>
                    {words.what}
                    {words.more !== "" && <small>{words.more}</small>}
                  </span>
                </li>
              );
            })}
          </ul>
        ))}
    </section>
  );
}

// The chosen host: what it is and where, the actions on it, its figures, its
// reach, its services, what changed there and how it is read. Each kind of
// host gives its own actions and boxes.
export function HostPanel(props: {
  source: Source;
  view: SourceView | undefined;
  lanes: LanesBody | null;
  now: number;
  waiting?: boolean;
  acts: ComponentChildren;
  boxes?: ComponentChildren;
  conn: ComponentChildren;
  connActs?: ComponentChildren;
  connBoxes?: ComponentChildren;
}) {
  const { source, view, lanes, now } = props;
  const changes = useChanges(source.id);
  const id = useId();
  const lane = lanes?.lanes.find((l) => l.source_id === source.id);
  return (
    <section class="hp-host" aria-labelledby={id}>
      <div class="hp-top">
        <div>
          <h2 id={id}>{source.name}</h2>
          <p>{where(source, view)}</p>
        </div>
        <div class="hp-acts">{props.acts}</div>
      </div>
      {source.error !== null && (
        <p class={source.state === "unreachable" ? "hp-err down" : "hp-err"}>
          {source.error}
        </p>
      )}
      <div class="hp-boxes">{props.boxes}</div>
      <Facts view={view} now={now} />
      <ReachLine lane={lane} lanes={lanes} name={source.name} now={now} />
      <Services
        source={source.id}
        streams={view?.streams ?? []}
        changes={changes.kind === "shown" ? changes.changes : []}
        waiting={props.waiting === true}
        now={now}
      />
      <Changed changes={changes} now={now} />
      <div class="hp-conn">
        <p>{props.conn}</p>
        {props.connActs !== undefined && (
          <div class="hp-acts">{props.connActs}</div>
        )}
      </div>
      <div class="hp-boxes">{props.connBoxes}</div>
    </section>
  );
}
