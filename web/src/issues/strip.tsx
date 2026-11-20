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
  // Only the latest hours, as a phone's row has room for; shaded by the
  // whole day's busiest hour all the same.
  last?: number;
  // Set inside a line of text, as a phone's row and fold member set it.
  inline?: boolean;
}) {
  const { hours, present } = props;
  const peak = Math.max(1, ...hours);
  const all = present ?? hours;
  const from =
    props.last === undefined ? 0 : Math.max(0, all.length - props.last);
  const Box = props.inline === true ? "span" : "div";
  // Hidden from a screen reader: the rate beside it says the same in words.
  return (
    <Box class={props.live ? "strip live" : "strip"} aria-hidden="true">
      {all.slice(from).map((_, at) => {
        const i = from + at;
        return (
          <span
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
        );
      })}
    </Box>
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
