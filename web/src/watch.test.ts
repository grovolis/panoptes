import { expect, test } from "vitest";

import {
  cadencesFor,
  fromNow,
  NEW_CHOICE,
  oftenWords,
  waitWords,
  withCadence,
  withLoud,
} from "./watch";

test("a wait is said in its largest whole unit", () => {
  expect([15, 60, 120, 1440, 2880].map(waitWords)).toEqual([
    "15 minutes",
    "1 hour",
    "2 hours",
    "1 day",
    "2 days",
  ]);
});

test("a timed cadence brings its own wait, and the digest keeps only what needs no alert", () => {
  const again = withCadence(NEW_CHOICE, "again");
  expect(again.every_minutes).toBe(360);
  expect(withCadence(again, "back").every_minutes).toBeNull();
  const quiet = withLoud({ ...again, through_quiet: true }, "digest");
  expect(quiet).toEqual({ ...NEW_CHOICE, loud: "digest", cadence: "once" });
  expect(cadencesFor("digest")).toEqual(["once", "back"]);
});

test("the sentence says what will happen from now on", () => {
  const choice = {
    ...withCadence(NEW_CHOICE, "escalate"),
    through_quiet: true,
  };
  expect(fromNow("stream", "backup", "db-1", "backup", choice)).toBe(
    "From now on, anything backup logs goes in your digest, then alerts you if it is still open after 2 hours, quiet hours included.",
  );
  expect(
    fromNow(
      "topic",
      "Disk space",
      "db-1",
      null,
      withCadence(NEW_CHOICE, "lasts"),
    ),
  ).toBe(
    "From now on, anything about “Disk space”, on any host, alerts you once it has gone on for 30 minutes.",
  );
  expect(
    oftenWords({ cadence: "again", every_minutes: 720, through_quiet: false }),
  ).toBe("Again every 12 hours while it goes on");
});
