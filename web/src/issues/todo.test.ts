import { expect, test } from "vitest";

import { bucketLine, jumpsOf, verdictOf } from "./todo";

test("the verdict says how many need the owner, counting hosts and streams", () => {
  const none = { needs: 0, live: 10, wait: 32, stopped: 16, aside: 17 };
  expect(verdictOf(none, 0, 0)).toBe("Nothing needs you.");
  expect(verdictOf({ ...none, needs: 2 }, 0, 0)).toBe("2 issues need you.");
  expect(verdictOf({ ...none, needs: 1 }, 0, 0)).toBe("1 issue needs you.");
  // A stream not read or a host out of reach is not an issue.
  expect(verdictOf(none, 0, 1)).toBe("1 needs you.");
  expect(verdictOf({ ...none, needs: 1 }, 1, 1)).toBe("3 need you.");
});

test("the jumps are the groups that hold anything, in order, Needs you left out", () => {
  expect(jumpsOf({ needs: 2, live: 5, wait: 1, stopped: 0, aside: 3 })).toEqual(
    [
      { bucket: "live", n: 5, words: "still happening" },
      { bucket: "wait", n: 1, words: "can wait" },
      { bucket: "aside", n: 3, words: "set aside" },
    ],
  );
  expect(jumpsOf({ needs: 0, live: 0, wait: 0, stopped: 2, aside: 0 })).toEqual(
    [{ bucket: "stopped", n: 2, words: "stopped" }],
  );
  expect(jumpsOf({ needs: 4, live: 0, wait: 0, stopped: 0, aside: 0 })).toEqual(
    [],
  );
});

test("each group says what it means", () => {
  expect(bucketLine("needs", null)).toBe(
    "You were alerted about these, or they changed since they were assessed.",
  );
  expect(bucketLine("live", null)).toBe(
    "Seen in the last hour. The digest covers them.",
  );
  expect(bucketLine("wait", null)).toBe(
    "Seen today and quiet now. The digest covers them.",
  );
  // The digest is daily, so its time alone, even when it is tomorrow's.
  const tomorrow = new Date(2026, 10, 21, 8, 0).getTime();
  expect(bucketLine("live", tomorrow)).toBe(
    "Seen in the last hour. The digest at 08:00 covers them.",
  );
  expect(bucketLine("wait", tomorrow)).toBe(
    "Seen today and quiet now. The digest at 08:00 covers them.",
  );
  expect(bucketLine("stopped", null)).toBe(
    "Not seen for 12 hours or more. Any that come back will say so.",
  );
  expect(bucketLine("aside", null)).toBe(
    "Judged harmless, muted, or on a host you turned off. They never alert.",
  );
});
