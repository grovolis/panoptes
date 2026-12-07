import { type Made, worth } from "./made";

// Fewer than this in a row would save no room for the row that folds them.
export const MIN_RUN = 3;

type Foldable = { n: number; pattern?: string; made?: Made };

export type Row<T> =
  | { kind: "line"; line: T }
  // Newest first, as shown; known by its oldest line's number, which a live
  // read, adding newer lines, leaves as it was.
  | { kind: "run"; key: number; lines: T[] };

// What a line folds by: its pattern and what became of it, or nothing for a
// line that must stand on its own, since what is new or part of an issue is
// what the page is read for.
function foldKey(line: Foldable): string | null {
  const { pattern, made } = line;
  if (pattern === undefined || made === undefined || worth(made)) return null;
  return [pattern, made.kind, made.rule ?? "", made.issue ?? ""].join("|");
}

export function runsOf<T extends Foldable>(newest: T[], on: boolean): Row<T>[] {
  if (!on) return newest.map((line) => ({ kind: "line", line }));
  const rows: Row<T>[] = [];
  let at = 0;
  while (at < newest.length) {
    const first = newest[at] as T;
    const key = foldKey(first);
    let end = at + 1;
    while (
      key !== null &&
      end < newest.length &&
      foldKey(newest[end] as T) === key
    ) {
      end += 1;
    }
    if (end - at >= MIN_RUN) {
      const lines = newest.slice(at, end);
      rows.push({ kind: "run", key: (lines.at(-1) as T).n, lines });
    } else {
      for (const line of newest.slice(at, end))
        rows.push({ kind: "line", line });
    }
    at = end;
  }
  return rows;
}

function two(n: number): string {
  return String(n).padStart(2, "0");
}

function clock(ms: number, seconds: boolean): string {
  const at = new Date(ms);
  const minute = `${two(at.getHours())}:${two(at.getMinutes())}`;
  return seconds ? `${minute}:${two(at.getSeconds())}` : minute;
}

// From the oldest line's time to the newest's; within one minute the minutes
// alone would say nothing.
export function spanWords(oldest: number, newest: number): string {
  const seconds = clock(oldest, false) === clock(newest, false);
  return `${clock(oldest, seconds)} to ${clock(newest, seconds)}`;
}
