import { useLayoutEffect, useRef } from "preact/hooks";

import { count } from "../format";

export type Cap = "needs" | "error" | "warning";
export type VolumeHour = {
  hour_ms: number;
  events: number;
  read: boolean;
  // The worst issue of the stream seen in the hour, if any.
  cap?: Cap | null;
};

const CAP_WORDS: Record<Cap, string> = {
  needs: "the issue that needs you",
  error: "an error",
  warning: "a warning",
};

export const HOUR = 3_600_000;
// The tallest bar, in pixels; an hour with lines is never shorter than a sliver.
const TALL = 60;
const SLIVER = 3;
// Ticks at each sixth of the strip: every four hours of twenty-four.
const TICKS = [1, 2, 3, 4, 5];

function two(n: number): string {
  return String(n).padStart(2, "0");
}

export function hourOf(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

function label(hour: VolumeHour, now: number): string {
  const end = Math.min(hour.hour_ms + HOUR, now);
  const span = `${hourOf(hour.hour_ms)} to ${hourOf(end)}`;
  if (!hour.read && hour.events === 0) return `${span}, not read`;
  const lines = `${span}, ${count(hour.events)} ${hour.events === 1 ? "line" : "lines"}`;
  return hour.cap ? `${lines}, ${CAP_WORDS[hour.cap]}` : lines;
}

// The stream's lines each hour as the reads stored them; a bar chooses that
// hour. An hour not read has no bar, since it says nothing of how busy it was.
export function Volume(props: {
  hours: VolumeHour[];
  chosen: number | null;
  now: number;
  onChoose: (hourMs: number | null) => void;
}) {
  const ticks = useRef<HTMLDivElement>(null);
  const most = Math.max(1, ...props.hours.map((h) => h.events));

  // On a narrow screen the last ticks would lie under the time of now.
  useLayoutEffect(() => {
    const box = ticks.current;
    if (box === null) return;
    const tag = box.querySelector(".lg-now")?.getBoundingClientRect();
    if (tag === undefined) return;
    for (const tick of box.querySelectorAll<HTMLElement>(".lg-tick")) {
      tick.hidden = false;
      tick.hidden = tick.getBoundingClientRect().right > tag.left - 4;
    }
  });

  return (
    <div class="lg-vol">
      <div class="lg-vol-top">
        <span>
          Lines each hour. A coloured cap marks a warning or an error; amber is
          the issue that needs you.
        </span>
        <span>Choose a bar to read only that hour.</span>
      </div>
      <div class="lg-cols" role="group" aria-label="Lines each hour">
        {props.hours.map((hour) => {
          const height =
            hour.events > 0
              ? Math.max(SLIVER, Math.round((hour.events / most) * TALL))
              : hour.read
                ? 1
                : 0;
          const pressed = props.chosen === hour.hour_ms;
          return (
            <button
              key={hour.hour_ms}
              type="button"
              aria-pressed={pressed}
              aria-label={label(hour, props.now)}
              onClick={() => {
                props.onChoose(pressed ? null : hour.hour_ms);
              }}
            >
              {height > 0 && <i style={{ height: `${String(height)}px` }} />}
              {hour.cap && (
                <i
                  class={`lg-cap cap-${hour.cap}`}
                  style={{ bottom: `${String(height + 2)}px` }}
                />
              )}
            </button>
          );
        })}
      </div>
      <div class="lg-ticks" ref={ticks} aria-hidden="true">
        {props.hours.length === 24 &&
          TICKS.map((k) => (
            <span
              key={k}
              class="lg-tick"
              style={{ left: `calc(22px + (100% - 44px) * ${String(k / 6)})` }}
            >
              {hourOf(props.hours[k * 4]?.hour_ms ?? 0)}
            </span>
          ))}
        <span class="lg-now">{hourOf(props.now)}</span>
      </div>
    </div>
  );
}
