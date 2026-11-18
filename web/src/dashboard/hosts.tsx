import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { count, plural } from "../format";
import { byNetwork } from "../networks";
import { Link } from "../router";
import { needState, sourceState } from "../states";
import { type Mark, Panel, State } from "../ui";
import type { SourceView } from "./dashboard";

export type LaneMark = "down" | "now" | "earlier" | "alerted";

export type Lane = {
  source_id: number;
  events: (number | null)[];
  marks: (LaneMark | null)[];
  need: { reason: string; title: string; stream: string | null } | null;
  can_wait: number;
};

export type LanesBody = { first_hour_ms: number; hours: number; lanes: Lane[] };

const READ_TIMEOUT_MS = 15_000;
const SPARK_HOURS = 24;
const TROUBLE: ReadonlySet<Mark> = new Set(["down", "worse", "new"]);

// Read apart from the dashboard, so that the verdict never waits for it.
// `refresh` changes with each dashboard read, to read the lanes again with it.
export function useLanes(
  hours: number,
  refresh: unknown = null,
): { lanes: LanesBody | null; failed: boolean } {
  const [lanes, setLanes] = useState<LanesBody | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    const controller = new AbortController();
    // A read cut short by leaving the page, or by a newer read, is no failure.
    let left = false;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    api<LanesBody>(
      "GET",
      `/api/sources/lanes?hours=${String(hours)}`,
      undefined,
      controller.signal,
    )
      .then(
        (body) => {
          if (left) return;
          setLanes(body);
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
  }, [hours, refresh]);
  return { lanes, failed };
}

// A host's worst current need in words, else why it is not read, else Quiet.
export function hostWords(
  source: SourceView,
  lane: Lane | undefined,
): [Mark, string] {
  const need = lane?.need ?? null;
  if (need !== null) {
    const [mark, word] = needState(need.reason);
    return [mark, need.stream === null ? word : `${word}, ${need.stream}`];
  }
  if (source.state !== "healthy") return sourceState(source.state);
  const waiting = lane?.can_wait ?? 0;
  return ["quiet", waiting > 0 ? `Quiet, ${count(waiting)} can wait` : "Quiet"];
}

function sparkClass(mark: LaneMark | null | undefined): string | undefined {
  switch (mark) {
    case "down":
      return "r";
    case "now":
      return "a";
    case "earlier":
      return "o";
    case "alerted":
      return "x";
    default:
      return undefined;
  }
}

// Heights are relative to the host's own busiest hour, so a quiet host still
// shows its rhythm; an hour it could not be reached is drawn full.
function Spark(props: { lane: Lane }) {
  const events = props.lane.events.slice(-SPARK_HOURS);
  const marks = props.lane.marks.slice(-SPARK_HOURS);
  const busiest = Math.max(0, ...events.map((v) => v ?? 0));
  const padding = SPARK_HOURS - events.length;
  return (
    <span class="spark" aria-hidden="true">
      {Array.from({ length: padding }, (_, i) => (
        <i key={`pad-${String(i)}`} class="none" />
      ))}
      {events.map((value, i) => {
        const mark = marks[i] ?? null;
        const share =
          mark === "down"
            ? 100
            : value === null || busiest === 0
              ? 0
              : Math.round((value / busiest) * 100);
        return (
          <i
            key={i}
            class={value === null && mark === null ? "none" : sparkClass(mark)}
            style={{ height: `${String(share)}%` }}
          />
        );
      })}
    </span>
  );
}

export function HostList(props: {
  sources: SourceView[];
  lanes: LanesBody | null;
  failed: boolean;
}) {
  const { sources, lanes } = props;
  const byId = new Map((lanes?.lanes ?? []).map((l) => [l.source_id, l]));
  const words = new Map(
    sources.map((s) => [s.id, hostWords(s, byId.get(s.id))]),
  );
  const troubled = (s: SourceView) =>
    TROUBLE.has((words.get(s.id) ?? ["quiet", ""])[0]);
  const groups = byNetwork(sources, troubled);
  const named = groups.some((g) => g.network !== null);
  const streams = sources.reduce((n, s) => n + s.streams.length, 0);
  return (
    <div class="host-list">
      <Panel
        title="Hosts"
        aside={`${plural(sources.length, "host")}, ${plural(streams, "stream")}`}
      >
        {sources.length === 0 ? (
          <p class="body muted">No hosts yet.</p>
        ) : (
          <>
            <div class="host-axis" aria-hidden="true">
              <span>Host</span>
              <span class="ticks">
                <span>24 h ago</span>
                <span>now</span>
              </span>
              <span class="num">Lines an hour</span>
            </div>
            {props.failed && lanes === null && (
              <p class="body muted">The last hours could not be read.</p>
            )}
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
                          class="host-row"
                          href={`/hosts/${String(source.id)}`}
                        >
                          <span class="n">
                            <span class="name">{source.name}</span>
                            <State mark={mark}>{word}</State>
                          </span>
                          {lane === undefined ? (
                            <span class="spark-gap" />
                          ) : (
                            <Spark lane={lane} />
                          )}
                          <span class="num rate">
                            {count(source.events_per_hour)}
                            <span>
                              {plural(source.streams.length, "stream")}
                            </span>
                          </span>
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              </div>
            ))}
          </>
        )}
      </Panel>
    </div>
  );
}
