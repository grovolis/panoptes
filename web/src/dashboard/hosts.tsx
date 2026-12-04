import { useEffect, useState } from "preact/hooks";

import { api } from "../api";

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
