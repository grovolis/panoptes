import { count } from "../format";
import { Select } from "../fields";

export type Cap = "needs" | "error" | "warning";
export type Hour = {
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
// A share of the chart's height; an hour with lines is never shorter than a
// sliver, and one read and found quiet is a hairline.
const SLIVER = 5;
const QUIET = 2;
// A time under every third bar: eight of them across a day.
const EVERY = 3;

function two(n: number): string {
  return String(n).padStart(2, "0");
}

export function hourOf(ms: number): string {
  const at = new Date(ms);
  return `${two(at.getHours())}:${two(at.getMinutes())}`;
}

function label(hour: Hour, now: number): string {
  const end = Math.min(hour.hour_ms + HOUR, now);
  const span = `${hourOf(hour.hour_ms)} to ${hourOf(end)}`;
  if (!hour.read && hour.events === 0) return `${span}, not read`;
  const lines = `${span}, ${count(hour.events)} ${hour.events === 1 ? "line" : "lines"}`;
  return hour.cap ? `${lines}, ${CAP_WORDS[hour.cap]}` : lines;
}

// The stream's lines each hour as the reads stored them, each bar coloured by
// the worst the hour held. A bar chooses that hour and, pressed again, lets it
// go. An hour not read has no bar, since it says nothing of how busy it was.
// Each bar says its hour, its lines and what it held in its own name, which
// is the chart's text for a screen reader and what the pointer is shown.
export function HourBars(props: {
  hours: Hour[];
  chosen: number | null;
  now: number;
  onChoose: (hourMs: number | null) => void;
}) {
  const most = Math.max(1, ...props.hours.map((h) => h.events));
  return (
    <div class="inset logs-chart">
      <div class="logs-hours" role="group" aria-label="Lines each hour">
        {props.hours.map((hour) => {
          const height =
            hour.events > 0
              ? Math.max(SLIVER, Math.round((hour.events / most) * 100))
              : hour.read
                ? QUIET
                : 0;
          const pressed = props.chosen === hour.hour_ms;
          const words = label(hour, props.now);
          return (
            <button
              key={hour.hour_ms}
              type="button"
              class={hour.cap ? `cap-${hour.cap}` : undefined}
              aria-pressed={pressed}
              aria-label={words}
              data-tip={words}
              onClick={() => {
                props.onChoose(pressed ? null : hour.hour_ms);
              }}
            >
              {height > 0 && <i style={{ height: `${String(height)}%` }} />}
            </button>
          );
        })}
      </div>
      <div class="logs-axis" aria-hidden="true">
        {props.hours.map((hour, at) =>
          at % EVERY === 0 ? (
            <span key={hour.hour_ms}>{hourOf(hour.hour_ms)}</span>
          ) : null,
        )}
      </div>
      <div class="logs-legend">
        {/* Amber is explained only where a bar is amber, or its swatch would
            be the only amber on a day that has none. */}
        {props.hours.some((hour) => hour.cap === "needs") && (
          <span>
            <i class="cap-needs" aria-hidden="true" />
            An issue that needs you
          </span>
        )}
        <span>
          <i class="cap-error" aria-hidden="true" />
          An error
        </span>
        <span>
          <i class="cap-warning" aria-hidden="true" />A warning
        </span>
        <span>
          <i aria-hidden="true" />
          Nothing of note
        </span>
        <span>Choose a bar to read only that hour.</span>
      </div>
      {/* A bar is narrower than a fingertip, so a touch screen is given the
          same choice as a list. */}
      <label class="logs-hour">
        <span>Read only one hour</span>
        <Select
          value={props.chosen === null ? "" : String(props.chosen)}
          onChange={(event) => {
            const value = event.currentTarget.value;
            props.onChoose(value === "" ? null : Number(value));
          }}
        >
          <option value="">Every hour</option>
          {[...props.hours].reverse().map((hour) => (
            <option key={hour.hour_ms} value={String(hour.hour_ms)}>
              {label(hour, props.now)}
            </option>
          ))}
        </Select>
      </label>
    </div>
  );
}
