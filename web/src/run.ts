import { useEffect, useState } from "preact/hooks";

// When the hub last read its hosts and when it will next, as the overview
// reports them, with the setting that spaces the reads.
export type RunTiming = {
  lastMs: number | null;
  nextMs: number | null;
  intervalS: number | null;
};

export function isReading(t: RunTiming | null, now: number): boolean {
  return t !== null && t.nextMs !== null && now >= t.nextMs;
}

export function nextReadLabel(t: RunTiming | null, now: number): string | null {
  if (t === null || t.nextMs === null) return null;
  if (isReading(t, now)) return "Reading your hosts";
  // Rounded up so that the count never shows 0:00 before the read begins.
  const left = Math.ceil((t.nextMs - now) / 1000);
  const seconds = String(left % 60).padStart(2, "0");
  return `Next read in ${String(Math.floor(left / 60))}:${seconds}`;
}

// The share of the interval gone, from 0 to 1. The gap between the two runs
// stands in for a setting that has not been read.
export function ringProgress(t: RunTiming | null, now: number): number {
  if (t === null || t.nextMs === null) return 0;
  const span =
    t.intervalS !== null
      ? t.intervalS * 1000
      : t.lastMs !== null
        ? t.nextMs - t.lastMs
        : 0;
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
