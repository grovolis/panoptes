import { useContext, useEffect, useRef, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { RunContext } from "../tab";
import type { HoursBody } from "./views";

const READ_TIMEOUT_MS = 15_000;

// A number that changes after each of the hub's reads and whenever the
// window comes back, for a page left open to read again by.
export function useLive(): number {
  const run = useContext(RunContext);
  const lastRun = run?.lastMs ?? null;
  const seen = useRef(lastRun);
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    if (lastRun === seen.current) return;
    // The first time is the frame learning when the hub last read, which
    // the page's own first reads already followed.
    const first = seen.current === null;
    seen.current = lastRun;
    if (!first) setTurn((n) => n + 1);
  }, [lastRun]);
  useEffect(() => {
    function back() {
      if (document.visibilityState !== "hidden") setTurn((n) => n + 1);
    }
    window.addEventListener("focus", back);
    return () => {
      window.removeEventListener("focus", back);
    };
  }, []);
  return turn;
}

export type Read<T> = { body: T | null; failed: boolean };

// A GET of the hub's, read again whenever the path or `refresh` changes;
// null as the path reads nothing. What was read stays while the same route
// is read again with another query, as it is when the hour turns, and a
// read that fails keeps what was shown: `failed` is only for nothing to show.
export function useRead<T>(path: string | null, refresh: unknown = 0): Read<T> {
  const route = path === null ? null : (path.split("?")[0] ?? path);
  const [read, setRead] = useState<{ route: string; body: T } | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  useEffect(() => {
    if (path === null || route === null) return;
    const controller = new AbortController();
    // A read cut short by leaving, or by a newer read, is no failure.
    let left = false;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    readKept<T>(path, controller.signal)
      .then(
        (body) => {
          if (left) return;
          setRead({ route, body });
          setFailed(null);
        },
        () => {
          if (!left) setFailed(route);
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
  }, [path, refresh]);
  // Until this visit's own read lands, the answer this session last had.
  const body =
    read !== null && read.route === route
      ? read.body
      : path === null
        ? null
        : (kept<T>(path) ?? null);
  return { body, failed: body === null && failed !== null && failed === route };
}

export type Volumes = {
  hosts: Map<number, HoursBody>;
  // Every host asked for has answered or failed.
  settled: boolean;
  failed: boolean;
};

function hoursPath(id: number, hours: number): string {
  return `/api/sources/${String(id)}/hours?hours=${String(hours)}`;
}

// Each host's lines by the hour, a read for each, asked only while `hours`
// is given. A host whose read fails is left out, and the rest stand.
export function useVolumes(
  ids: number[],
  hours: number | null,
  refresh: unknown,
): Volumes {
  const key = hours === null ? "" : `${String(hours)}:${ids.join(",")}`;
  const [found, setFound] = useState<{
    key: string;
    hosts: Map<number, HoursBody>;
    failed: number;
  }>({ key: "", hosts: new Map(), failed: 0 });
  useEffect(() => {
    if (hours === null || ids.length === 0) return;
    const controller = new AbortController();
    let left = false;
    const timer = window.setTimeout(() => {
      controller.abort();
    }, READ_TIMEOUT_MS);
    const hosts = new Map<number, HoursBody>();
    let failed = 0;
    void Promise.all(
      ids.map((id) =>
        readKept<HoursBody>(hoursPath(id, hours), controller.signal).then(
          (body) => {
            hosts.set(id, body);
          },
          () => {
            failed += 1;
          },
        ),
      ),
    ).then(() => {
      window.clearTimeout(timer);
      if (!left) setFound({ key, hosts, failed });
    });
    return () => {
      left = true;
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [key, refresh]);
  const current = found.key === key && key !== "";
  if (!current && hours !== null) {
    // Drawn from what this session last read, while this visit's read is out.
    const from = new Map<number, HoursBody>();
    for (const id of ids) {
      const body = kept<HoursBody>(hoursPath(id, hours));
      if (body !== undefined) from.set(id, body);
    }
    if (from.size === ids.length && from.size > 0) {
      return { hosts: from, settled: true, failed: false };
    }
  }
  return {
    hosts: current ? found.hosts : new Map<number, HoursBody>(),
    settled: current,
    failed: current && found.failed > 0 && found.hosts.size === 0,
  };
}
