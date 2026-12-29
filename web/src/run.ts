import { useEffect, useState } from "preact/hooks";

// When the hub last read its hosts and when it will next, as Today
// reports them, with the setting that spaces the reads.
export type RunTiming = {
  lastMs: number | null;
  nextMs: number | null;
  intervalS: number | null;
};

// The interval the timing spans. The gap between the two runs stands in for a
// setting that has not been read.
function spanOf(t: RunTiming): number {
  if (t.intervalS !== null) return t.intervalS * 1000;
  if (t.lastMs !== null && t.nextMs !== null) return t.nextMs - t.lastMs;
  return 0;
}

// The hub's next read is only written once a pass finishes, so a time more
// than an interval past due says nothing about when the next read will be.
function isStale(t: RunTiming, now: number): boolean {
  const span = spanOf(t);
  return t.nextMs !== null && span > 0 && now - t.nextMs > span;
}

export function isReading(t: RunTiming | null, now: number): boolean {
  return t !== null && t.nextMs !== null && now >= t.nextMs && !isStale(t, now);
}

// The minutes and seconds left before the next read, or null while the hub
// reads and where there is no next read to count down to.
export function timeToRead(t: RunTiming | null, now: number): string | null {
  if (t === null || t.nextMs === null || now >= t.nextMs) return null;
  // Rounded up so that the count never shows 0:00 before the read begins.
  const left = Math.ceil((t.nextMs - now) / 1000);
  const seconds = String(left % 60).padStart(2, "0");
  return `${String(Math.floor(left / 60))}:${seconds}`;
}

// The share of the interval gone, from 0 to 1.
export function ringProgress(t: RunTiming | null, now: number): number {
  if (t === null || t.nextMs === null || isStale(t, now)) return 0;
  const span = spanOf(t);
  if (span <= 0) return 0;
  return Math.min(1, Math.max(0, 1 - (t.nextMs - now) / span));
}

// The clock the bar counts by. It ticks only while a next read is known, so a
// page with nothing to count down to sets no timer.
export function useNow(t: RunTiming | null | undefined): number {
  const [now, setNow] = useState(Date.now);
  const counting = t !== undefined && t !== null && t.nextMs !== null;
  useEffect(() => {
    if (!counting) return;
    setNow(Date.now());
    const timer = window.setInterval(() => {
      setNow(Date.now());
    }, 1000);
    return () => {
      window.clearInterval(timer);
    };
  }, [counting]);
  return now;
}
