import { useContext, useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { RunContext } from "../tab";
import { messageOf } from "../ui";

// Counts up after each of the hub's reads and whenever the window comes back,
// so that a page left open stays true. The first time the hub's last read is
// known is no new read, and counts nothing.
export function useLive(): number {
  const run = useContext(RunContext);
  const lastRun = run?.lastMs ?? null;
  const seen = useRef(lastRun);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    const before = seen.current;
    seen.current = lastRun;
    if (before !== null && lastRun !== null && before !== lastRun) {
      setTick((n) => n + 1);
    }
  }, [lastRun]);
  useEffect(() => {
    function back() {
      if (document.visibilityState !== "hidden") setTick((n) => n + 1);
    }
    window.addEventListener("focus", back);
    return () => {
      window.removeEventListener("focus", back);
    };
  }, []);
  return tick;
}

export type Read<T> =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; data: T };

// How a read shows itself: the first says that it is reading and that it
// failed; one after the owner's own change swaps the list in, or says the
// list may be out of date; one the page makes by itself keeps what is shown
// when it fails.
type Mode = "first" | "after" | "live";

// One of the page's lists: read on arrival, again after each of the hub's
// reads and when the window comes back, but never under the owner's hand
// (`hold`), where it waits until the hand is lifted.
export function useRead<T>(path: string, hold = false) {
  const [shown, setShown] = useState<Read<T>>({ kind: "loading" });
  const [stale, setStale] = useState(false);
  const live = useRef(true);
  // Only the latest read may show its list: one that began before another, or
  // before a change made here, holds what the page has since moved past.
  const latest = useRef(0);
  const pathNow = useRef(path);
  pathNow.current = path;
  const shownNow = useRef(shown);
  shownNow.current = shown;
  const waiting = useRef(false);

  async function load(mode: Mode = "first") {
    const call = ++latest.current;
    if (mode === "first") setShown({ kind: "loading" });
    try {
      const data = await api<T>("GET", pathNow.current);
      if (!live.current || call !== latest.current) return;
      setShown({ kind: "shown", data });
      setStale(false);
    } catch (caught) {
      if (!live.current || call !== latest.current) return;
      if (mode === "first") {
        setShown({ kind: "failed", message: messageOf(caught) });
      } else if (mode === "after") {
        setStale(true);
      }
    }
  }

  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, [path]);

  const tick = useLive();
  useEffect(() => {
    if (tick === 0 || shownNow.current.kind !== "shown") return;
    if (hold) waiting.current = true;
    else void load("live");
  }, [tick]);
  useEffect(() => {
    if (hold || !waiting.current) return;
    waiting.current = false;
    void load("live");
  }, [hold]);

  // A change the owner made here, shown at once; a read still on its way
  // would put back what was there before it.
  function change(update: (data: T) => T) {
    latest.current++;
    setShown((was) =>
      was.kind === "shown" ? { kind: "shown", data: update(was.data) } : was,
    );
  }

  return { shown, stale, load, change };
}
