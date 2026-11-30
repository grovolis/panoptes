import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, plural } from "../format";
import { byNetwork, type NetworkGroup } from "../networks";
import { Link } from "../router";
import { needState, sourceState } from "../states";
import { type Mark, State } from "../ui";
import type { SourceView } from "./dashboard";

export type LaneMark = "down" | "now" | "maintenance" | "earlier" | "alerted";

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
// A body or a failure counts only for the hours it was read for, so that a
// change of view never draws another view's hours or hides its failure.
export function useLanes(
  hours: number,
  refresh: unknown = null,
): { lanes: LanesBody | null; failed: boolean } {
  const [read, setRead] = useState<{ hours: number; body: LanesBody } | null>(
    null,
  );
  const [failedFor, setFailedFor] = useState<number | null>(null);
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
          setRead({ hours, body });
          setFailedFor(null);
        },
        () => {
          if (!left) setFailedFor(hours);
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
  return {
    lanes: read !== null && read.hours === hours ? read.body : null,
    failed: failedFor === hours,
  };
}

// A host's worst current need in words, else why it is not read, else that
// it is learning, else Quiet.
export function hostWords(
  source: { state: string; learning_until_ms?: number },
  lane: Lane | undefined,
  now: number = Date.now(),
): [Mark, string] {
  const need = lane?.need ?? null;
  if (need !== null) {
    const [mark, word] = needState(need.reason);
    return [mark, need.stream === null ? word : `${word}, ${need.stream}`];
  }
  if (source.state !== "healthy") return sourceState(source.state);
  // Its log issues are held back while it learns, so Quiet would mislead.
  const until = source.learning_until_ms ?? 0;
  if (until > now) return ["quiet", `Learning until ${clock(until, now)}`];
  const waiting = lane?.can_wait ?? 0;
  return ["quiet", waiting > 0 ? `Quiet, ${count(waiting)} can wait` : "Quiet"];
}

type Grouped = {
  id: number;
  name: string;
  network: string | null;
  state: string;
  learning_until_ms?: number;
};

export type HostGroups<T extends Grouped = SourceView> = {
  words: Map<number, [Mark, string]>;
  groups: NetworkGroup<T>[];
  named: boolean;
};

// The hosts under their networks, those in trouble first, with each host's
// words; the overview's two views and the Hosts page group them the same way.
export function hostGroups<T extends Grouped>(
  sources: T[],
  byId: Map<number, Lane>,
): HostGroups<T> {
  const words = new Map(
    sources.map((s) => [s.id, hostWords(s, byId.get(s.id))]),
  );
  const troubled = (s: T) => TROUBLE.has((words.get(s.id) ?? ["quiet", ""])[0]);
  const groups = byNetwork(sources, troubled);
  return { words, groups, named: groups.some((g) => g.network !== null) };
}

export function lanesById(lanes: LanesBody | null): Map<number, Lane> {
  return new Map((lanes?.lanes ?? []).map((l) => [l.source_id, l]));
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
    case "maintenance":
      return "m";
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

// The list's rows; the Hosts section around them is `HostsSection`'s.
export function HostList(props: {
  sources: SourceView[];
  lanes: LanesBody | null;
}) {
  const { sources, lanes } = props;
  const byId = lanesById(lanes);
  const { words, groups, named } = hostGroups(sources, byId);
  if (sources.length === 0) return <p class="body muted">No hosts yet.</p>;
  return (
    <>
      <div class="host-axis" aria-hidden="true">
        <span>Host</span>
        <span class="ticks">
          <span>24 h ago</span>
          <span>now</span>
        </span>
        <span class="num">Lines an hour</span>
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
                  <Link class="host-row" href={`/hosts/${String(source.id)}`}>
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
                      {count(source.events_per_hour)}{" "}
                      <span class="sr">lines an hour</span>
                      <span>{plural(source.streams.length, "stream")}</span>
                    </span>
                  </Link>
                </li>
              );
            })}
          </ul>
        </div>
      ))}
    </>
  );
}
