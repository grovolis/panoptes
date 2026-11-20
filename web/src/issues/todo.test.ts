import { expect, test } from "vitest";

import { bucketLine, titleSentence } from "./todo";

test("the title sentence says whether anything needs the owner, then the rest", () => {
  expect(
    titleSentence({ needs: 0, live: 10, wait: 32, stopped: 16, aside: 17 }, 0),
  ).toBe(
    "Nothing needs you. 10 are still happening, 32 can wait for the digest, 16 have stopped and 17 are set aside.",
  );
  expect(
    titleSentence({ needs: 2, live: 0, wait: 1, stopped: 0, aside: 0 }, 0),
  ).toBe("2 issues need you. 1 can wait for the digest.");
  expect(
    titleSentence({ needs: 0, live: 1, wait: 0, stopped: 1, aside: 0 }, 1),
  ).toBe("1 needs you. 1 is still happening and 1 has stopped.");
  expect(
    titleSentence({ needs: 1, live: 0, wait: 0, stopped: 0, aside: 0 }, 0, 1),
  ).toBe("2 need you.");
  expect(
    titleSentence({ needs: 0, live: 0, wait: 0, stopped: 0, aside: 0 }, 0),
  ).toBe("Nothing needs you.");
});

test("each group says what it means", () => {
  expect(bucketLine("needs", null)).toBe(
    "You were alerted about these, or they changed since triage.",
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
