import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count } from "../format";
import { byNetwork, type NetworkGroup } from "../networks";
import { needState, sourceState } from "../states";
import type { Mark } from "../ui";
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
