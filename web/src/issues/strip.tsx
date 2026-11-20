import { count } from "../format";

type Activity = { hours: number[]; present: boolean[] | null };

// A cell's shade in thirds of the row's busiest hour, as the lanes shade
// theirs, or the band of an observation whose condition held then.
function shade(n: number, peak: number): string {
  if (n === 0) return "h";
  const share = n / peak;
  if (share <= 1 / 3) return "h s1";
  return share <= 2 / 3 ? "h s2" : "h s3";
}

export function Strip(props: {
  hours: number[];
  present: boolean[] | null;
  live: boolean;
}) {
  const { hours, present } = props;
  const peak = Math.max(1, ...hours);
  const words =
    present === null
      ? `${count(hours.reduce((a, b) => a + b, 0))} in the last 24 hours`
      : `present in ${String(present.filter(Boolean).length)} of the last 24 hours`;
  return (
    <>
      <span class={props.live ? "strip live" : "strip"} aria-hidden="true">
        {(present ?? hours).map((_, i) => (
          <i
            // The hours are a fixed row, oldest first.
            key={i}
            class={
              present === null
                ? shade(hours[i] ?? 0, peak)
                : present[i] === true
                  ? "h band"
                  : "h"
            }
          />
        ))}
      </span>
      <span class="sr">{words}</span>
    </>
  );
}

// A fold's activity: its members' counts added hour by hour, and their
// presence when every member is an observation.
export function sumHours(rows: Activity[]): Activity {
  const hours = Array<number>(24).fill(0);
  for (const row of rows) {
    row.hours.forEach((n, i) => {
      hours[i] = (hours[i] ?? 0) + n;
    });
  }
  const observed = rows.length > 0 && rows.every((r) => r.present !== null);
  const present = observed
    ? hours.map((_, i) => rows.some((r) => r.present?.[i] === true))
    : null;
  return { hours, present };
}
