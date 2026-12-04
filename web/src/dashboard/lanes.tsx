import { clock } from "../format";
import type { Lane, LaneMark, LanesBody } from "./hosts";

type Shade = 0 | 1 | 2 | 3 | null;

const H = 3_600_000;
// The most cells a lane shows; the stylesheet hides the oldest on narrower
// screens, so every width reads the same request.
const LANE_HOURS = 72;
const WIDTHS = [72, 48, 24] as const;

// Thirds of the host's own busiest hour, so that a quiet host still shows its
// rhythm; null is an hour before the host was watched.
export function shades(events: (number | null)[]): Shade[] {
  const busiest = Math.max(0, ...events.map((v) => v ?? 0));
  return events.map((v) => {
    if (v === null) return null;
    if (v <= 0 || busiest === 0) return 0;
    return Math.min(3, Math.max(1, Math.ceil((3 * v) / busiest))) as Shade;
  });
}

function cellClass(shade: Shade, mark: LaneMark | null): string {
  if (mark !== null) return mark;
  return shade === null ? "none" : `s${String(shade)}`;
}

// A lane's hours as cells, the newest last, padded at the start where the
// lane is shorter than the cells shown.
export function Cells(props: { lane: Lane }) {
  const events = props.lane.events.slice(-LANE_HOURS);
  const marks = props.lane.marks.slice(-LANE_HOURS);
  const padding = LANE_HOURS - events.length;
  return (
    <span class="cells" aria-hidden="true">
      {Array.from({ length: padding }, (_, i) => (
        <i key={`pad-${String(i)}`} class="none" />
      ))}
      {shades(events).map((shade, i) => (
        <i key={i} class={cellClass(shade, marks[i] ?? null)} />
      ))}
    </span>
  );
}

// The first hour each width shows, from the hub's own hours once they are
// read so that the label and the cells agree.
// With the time of the last read, the end of the strip is a tag with it.
export function Ticks(props: {
  lanes: LanesBody | null;
  now: number;
  read?: number | null;
}) {
  const { lanes, now, read } = props;
  const last =
    lanes === null || lanes.hours === 0
      ? Math.floor(now / H) * H
      : lanes.first_hour_ms + (lanes.hours - 1) * H;
  return (
    <span class="ticks">
      {WIDTHS.map((n) => (
        <span key={n} class={`from-${String(n)}`}>
          {clock(last - (n - 1) * H, now)}
        </span>
      ))}
      {read == null ? (
        <span>now</span>
      ) : (
        <span class="read-tag">{clock(read, now)}</span>
      )}
    </span>
  );
}

function Swatch(props: { kind: string }) {
  return <i class={props.kind} />;
}

// What the cells' shades and colours say, for every lane on a page.
export function LaneKey() {
  return (
    <div class="lane-key" aria-hidden="true">
      <span>
        <Swatch kind="s1" />
        <Swatch kind="s2" />
        <Swatch kind="s3" />
        Activity, low to high
      </span>
      <span>
        <Swatch kind="now" />
        Needs you now
      </span>
      <span>
        <Swatch kind="earlier" />
        Open earlier
      </span>
      <span>
        <Swatch kind="alerted" />
        Alert sent, since resolved
      </span>
      <span>
        <Swatch kind="maintenance" />
        Maintenance
      </span>
      <span>
        <Swatch kind="down" />
        Unreachable
      </span>
    </div>
  );
}
