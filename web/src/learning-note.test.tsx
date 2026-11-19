import { expect, test } from "vitest";

import { clock } from "./format";
import { learningGroups } from "./learning-note";

test("sources ending at the same minute share a group, in end order", () => {
  const now = Date.parse("2026-11-19T22:46:00");
  const sat10 = Date.parse("2026-11-21T10:00:20");
  const sat2230 = Date.parse("2026-11-21T22:30:00");
  expect(
    learningGroups(
      [
        { source_id: 3, name: "daedalus", until_ms: sat2230 },
        { source_id: 1, name: "argus", until_ms: sat10 },
        { source_id: 2, name: "Home Assistant", until_ms: sat10 + 10_000 },
      ],
      now,
    ),
  ).toEqual([
    { until: clock(sat10, now), names: ["argus", "Home Assistant"] },
    { until: clock(sat2230, now), names: ["daedalus"] },
  ]);
});

test("no sources make no groups", () => {
  expect(learningGroups([], Date.now())).toEqual([]);
});
