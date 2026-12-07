import { expect, test } from "vitest";

import type { Made } from "./made";
import { runsOf, spanWords } from "./runs";

type Line = { n: number; pattern?: string; made?: Made };

const IGNORED: Made = { kind: "ignored", rule: 3 };
const KNOWN: Made = { kind: "known" };

function line(n: number, pattern?: string, made?: Made): Line {
  return { n, pattern, made };
}

function shape(rows: ReturnType<typeof runsOf<Line>>): (number | number[])[] {
  return rows.map((row) =>
    row.kind === "line" ? row.line.n : row.lines.map((l) => l.n),
  );
}

test("three or more lines in a row of one pattern and one outcome fold", () => {
  const rows = runsOf(
    [
      line(6, "a", IGNORED),
      line(5, "a", IGNORED),
      line(4, "a", IGNORED),
      line(3, "b", KNOWN),
      line(2, "a", IGNORED),
      line(1, "a", IGNORED),
    ],
    true,
  );
  // Two in a row are left as they are.
  expect(shape(rows)).toEqual([[6, 5, 4], 3, 2, 1]);
  // A run is known by its oldest line, which a live read never changes.
  expect(rows[0]).toMatchObject({ kind: "run", key: 4 });
});

test("lines of one pattern with different outcomes are not one run", () => {
  const other: Made = { kind: "ignored", rule: 4 };
  expect(
    shape(
      runsOf(
        [
          line(4, "a", IGNORED),
          line(3, "a", IGNORED),
          line(2, "a", other),
          line(1, "a", KNOWN),
        ],
        true,
      ),
    ),
  ).toEqual([4, 3, 2, 1]);
});

test("what is new or part of an issue always stands on its own", () => {
  for (const made of [
    { kind: "new" },
    { kind: "issue", issue: 7 },
    { kind: "harmless", issue: 8 },
  ] satisfies Made[]) {
    const rows = runsOf(
      [line(3, "a", made), line(2, "a", made), line(1, "a", made)],
      true,
    );
    expect(shape(rows)).toEqual([3, 2, 1]);
  }
});

test("a line without a pattern or an outcome never folds, and folding off folds nothing", () => {
  expect(shape(runsOf([line(3), line(2), line(1)], true))).toEqual([3, 2, 1]);
  expect(
    shape(runsOf([line(3, "a"), line(2, "a"), line(1, "a")], true)),
  ).toEqual([3, 2, 1]);
  const same = [line(3, "a", KNOWN), line(2, "a", KNOWN), line(1, "a", KNOWN)];
  expect(shape(runsOf(same, false))).toEqual([3, 2, 1]);
});

test("a run's span is said to the minute, and to the second within one", () => {
  const at = (h: number, m: number, s = 0) =>
    new Date(2026, 11, 7, h, m, s).getTime();
  expect(spanWords(at(22, 38, 5), at(22, 45, 59))).toBe("22:38 to 22:45");
  expect(spanWords(at(22, 38, 5), at(22, 38, 40))).toBe("22:38:05 to 22:38:40");
});
