import { describe, expect, test } from "vitest";

import {
  changeWords,
  type HostChange,
  hostCounts,
  hostState,
  lastOutage,
  reachFrame,
  reachOf,
  saysNothing,
  serviceShown,
  serviceState,
  sortServices,
  updateWords,
  weekParts,
  weekTime,
  wentThisWeek,
} from "./model";
import type { HostReach, StreamView } from "./views";

const H = 3_600_000;
const DAY = 24 * H;
// Thursday 3 December 2026 at 22:47, on the browser's own clock.
const NOW = new Date(2026, 11, 3, 22, 47).getTime();
// A day of this week: up to the 3rd in December, from the 27th in November.
const at = (day: number, hour: number, minute = 0) =>
  new Date(2026, day <= 3 ? 11 : 10, day, hour, minute).getTime();
// The host was first read on 14 October.
const HOST_FIRST = new Date(2026, 9, 14, 10, 10).getTime();

function stream(overrides: Partial<StreamView> = {}): StreamView {
  return {
    id: 1,
    name: "app",
    key: "name:app",
    state: "reading",
    gone: false,
    events_per_hour: 10,
    last_event_ms: NOW - 60_000,
    open_issues: 0,
    no_logs: null,
    error: null,
    pin: null,
    pin_origin: null,
    image: "example/app:1",
    version: null,
    first_seen_ms: HOST_FIRST,
    last_listed_ms: NOW,
    ...overrides,
  };
}

function change(overrides: Partial<HostChange> = {}): HostChange {
  return {
    at_ms: at(3, 2, 14),
    kind: "created",
    first: false,
    stream: { id: 1, name: "app" },
    image: "example/app:1",
    from: null,
    to: null,
    ...overrides,
  };
}

describe("a service's state", () => {
  test("logs as usual", () => {
    expect(serviceState(stream(), HOST_FIRST, false, NOW)).toEqual({
      word: "Logging",
      look: "log",
    });
  });

  test("is gone since the day it was last listed, whatever else the hub says of it", () => {
    const gone = (ms: number | undefined, state = "gone") =>
      serviceState(
        stream({ state, gone: true, last_listed_ms: ms }),
        HOST_FIRST,
        false,
        NOW,
      );
    expect(gone(at(1, 16, 45))).toEqual({
      word: "Gone since Tuesday",
      look: "gone",
    });
    expect(gone(at(3, 9)).word).toBe("Gone since today");
    expect(gone(at(2, 9)).word).toBe("Gone since yesterday");
    // Further back than the week a weekday would be taken for this week's.
    expect(gone(new Date(2026, 10, 12, 8).getTime()).word).toBe(
      "Gone since 12 Nov",
    );
    expect(gone(at(1, 16, 45), "no_logs").look).toBe("gone");
    expect(gone(undefined).word).toBe("Gone");
  });

  test("is silent for as long as since its last line", () => {
    const silent = (ms: number | null) =>
      serviceState(
        stream({ state: "silent", last_event_ms: ms }),
        HOST_FIRST,
        false,
        NOW,
      ).word;
    expect(silent(at(27, 21, 2))).toBe("Silent for 6 days");
    expect(silent(NOW - 5 * H)).toBe("Silent for 5 hours");
    expect(silent(NOW - 10 * 60_000)).toBe("Silent for under an hour");
    expect(silent(null)).toBe("Silent");
  });

  test("is new since the day it appeared this week, after its host's first read", () => {
    const seen = (ms: number) =>
      serviceState(stream({ first_seen_ms: ms }), HOST_FIRST, false, NOW);
    expect(seen(at(30, 11, 20))).toEqual({
      word: "New since Monday",
      look: "new",
    });
    expect(seen(at(3, 9))).toEqual({ word: "New today", look: "new" });
    expect(seen(at(2, 9)).word).toBe("New since yesterday");
    // Over a week ago, or found on the host's first read, it is not new.
    expect(seen(NOW - 8 * DAY).look).toBe("log");
    expect(
      serviceState(
        stream({ first_seen_ms: HOST_FIRST + 10 * 60_000 }),
        HOST_FIRST,
        false,
        NOW,
      ).look,
    ).toBe("log");
  });

  test("says that it was updated today, unless more is true of it", () => {
    expect(serviceState(stream(), HOST_FIRST, true, NOW)).toEqual({
      word: "Updated today",
      look: "new",
    });
    expect(
      serviceState(stream({ state: "silent" }), HOST_FIRST, true, NOW).look,
    ).toBe("silent");
  });

  test("otherwise says how it is read", () => {
    const word = (state: string) =>
      serviceState(stream({ state }), HOST_FIRST, false, NOW).word;
    expect(word("attention")).toBe("Logging");
    expect(word("unread")).toBe("Not read");
    expect(word("ignored")).toBe("Ignored");
    expect(word("something_new")).toBe("something_new");
  });
});

test("a host counts what is new, silent and gone this week", () => {
  const gone = { state: "gone", gone: true };
  const streams = [
    stream({ id: 1 }),
    stream({ id: 2, first_seen_ms: at(30, 11, 20) }),
    stream({ id: 3, state: "silent" }),
    stream({
      ...gone,
      id: 4,
      first_seen_ms: at(30, 11),
      last_listed_ms: at(1, 16, 45),
    }),
    // Gone before the week began: no part of its drift.
    stream({ ...gone, id: 5, last_listed_ms: NOW - 21 * DAY }),
  ];
  expect(hostCounts(streams, NOW)).toEqual({ new: 1, silent: 1, gone: 1 });
  expect(hostCounts([], NOW)).toEqual({ new: 0, silent: 0, gone: 0 });
});

test("a service went this week when it was last listed within seven days", () => {
  const went = (overrides: Partial<StreamView>) =>
    wentThisWeek(stream({ state: "gone", gone: true, ...overrides }), NOW);
  expect(went({ last_listed_ms: NOW - 7 * DAY + H })).toBe(true);
  expect(went({ last_listed_ms: NOW - 7 * DAY - H })).toBe(false);
  expect(went({ last_listed_ms: undefined })).toBe(false);
  expect(went({ gone: false, state: "reading" })).toBe(false);
  // One the owner chose not to watch is no news when it goes.
  expect(went({ state: "ignored", last_listed_ms: NOW - H })).toBe(false);
});

test("the page's sentence names each count once, the first with what it counts", () => {
  expect(weekParts({ new: 2, silent: 1, gone: 1 })).toEqual([
    ["2 services are new", " this week, "],
    ["1 is silent", " and "],
    ["1 is gone", "."],
  ]);
  expect(weekParts({ new: 0, silent: 1, gone: 3 })).toEqual([
    ["1 service is silent", " and "],
    ["3 are gone", "."],
  ]);
  expect(weekParts({ new: 1, silent: 0, gone: 0 })).toEqual([
    ["1 service is new", " this week."],
  ]);
  expect(weekParts({ new: 0, silent: 0, gone: 0 })).toEqual([]);
});

describe("a host's reach over the week", () => {
  // Friday 27 November at midnight to the midnight after Thursday.
  const FROM = at(27, 0);
  const TO = new Date(2026, 11, 4).getTime();
  function host(
    outages: HostReach["outages"],
    maintenance: HostReach["maintenance"] = [],
  ): HostReach {
    return { source_id: 1, outages, maintenance };
  }

  test("is the week from midnight six days back", () => {
    expect(reachFrame(NOW)).toEqual({ from: FROM, to: TO });
    expect(reachOf(host([]), NOW)).toEqual({
      words: "In reach all week",
      maintenance: false,
    });
    expect(reachOf(undefined, NOW).words).toBe("In reach all week");
  });

  test("names the last period out of reach, and says there was maintenance", () => {
    const reach = reachOf(
      host(
        [{ start_ms: at(30, 9, 20), end_ms: at(30, 10) }],
        [{ start_ms: at(29, 3), end_ms: at(29, 4) }],
      ),
      NOW,
    );
    expect(reach).toEqual({
      words: "Out of reach for 40 minutes on Monday",
      maintenance: true,
    });
    expect(
      lastOutage(host([{ start_ms: at(30, 9, 20), end_ms: at(30, 10) }]), NOW),
    ).toEqual({
      lasted: "40 minutes",
      day: "on Monday",
    });
  });

  test("leaves out what ended before the week", () => {
    const reach = reachOf(
      host(
        [{ start_ms: at(20, 0), end_ms: at(21, 0) }],
        [{ start_ms: at(20, 0), end_ms: at(20, 1) }],
      ),
      NOW,
    );
    expect(reach).toEqual({ words: "In reach all week", maintenance: false });
  });

  test("says when a host is out of reach now, was today, or was more than once", () => {
    expect(
      reachOf(host([{ start_ms: NOW - H, end_ms: null }]), NOW).words,
    ).toBe("Out of reach now");
    expect(
      lastOutage(host([{ start_ms: NOW - H, end_ms: null }]), NOW),
    ).toBeNull();
    expect(
      reachOf(host([{ start_ms: at(3, 8), end_ms: at(3, 11) }]), NOW).words,
    ).toBe("Out of reach for about 3 hours today");
    expect(
      reachOf(
        host([
          { start_ms: at(28, 8), end_ms: at(28, 8, 5) },
          { start_ms: at(2, 8), end_ms: at(2, 8, 1) },
        ]),
        NOW,
      ).words,
    ).toBe("Out of reach 2 times this week, last for 1 minute yesterday");
  });
});

describe("a host's state", () => {
  const healthy = { enabled: true, state: "healthy", learning_until_ms: 0 };
  const none = { waiting: false, needs: false, canWait: 0 };

  test("is quiet when nothing asks for the owner, with what can wait", () => {
    expect(hostState(healthy, none, NOW)).toEqual({
      kind: "quiet",
      word: "Quiet",
    });
    expect(hostState(healthy, { ...none, canWait: 3 }, NOW).word).toBe(
      "Quiet, 3 can wait",
    );
  });

  test("is out of reach before anything else that is true of it", () => {
    expect(
      hostState(
        { ...healthy, state: "unreachable" },
        { ...none, needs: true },
        NOW,
      ),
    ).toEqual({ kind: "serious", word: "Out of reach" });
  });

  test("needs the owner when an issue of its own does", () => {
    expect(hostState(healthy, { ...none, needs: true }, NOW)).toEqual({
      kind: "needs",
      word: "Needs you",
    });
    expect(hostState({ ...healthy, state: "attention" }, none, NOW).kind).toBe(
      "needs",
    );
  });

  test("says why it is not read, and until when it learns", () => {
    expect(hostState(healthy, { ...none, waiting: true }, NOW)).toEqual({
      kind: "quiet",
      word: "Waiting for pairing",
    });
    expect(
      hostState({ ...healthy, enabled: false, state: "off" }, none, NOW),
    ).toEqual({ kind: "aside", word: "Not watched" });
    expect(hostState({ ...healthy, state: "not_read" }, none, NOW).word).toBe(
      "Not read yet",
    );
    expect(
      hostState({ ...healthy, learning_until_ms: at(3, 23, 30) }, none, NOW)
        .word,
    ).toBe("Learning until 23:30");
    // A state the hub added later still shows, in its own word.
    expect(hostState({ ...healthy, state: "paused" }, none, NOW).word).toBe(
      "paused",
    );
  });
});

describe("how a service's state is shown", () => {
  const quiet = { kind: "quiet" as const, word: "Quiet" };
  const down = { kind: "serious" as const, word: "Out of reach" };
  const logging = { word: "Logging", look: "log" as const };

  test("a service that just logs has a word and no mark", () => {
    expect(serviceShown(logging, quiet, false)).toEqual({
      kind: null,
      word: "Logging",
    });
  });

  test("only plain logging is the filler a phone leaves out", () => {
    const shown = (state: { word: string; look: "log" }, read: string) =>
      saysNothing(serviceShown(state, quiet, false, read), read);
    expect(shown(logging, "reading")).toBe(true);
    expect(shown({ word: "Ignored", look: "log" }, "ignored")).toBe(false);
    expect(shown({ word: "No logs", look: "log" }, "no_logs")).toBe(false);
    expect(shown({ word: "Not read yet", look: "log" }, "not_read")).toBe(
      false,
    );
    expect(shown(logging, "attention")).toBe(false);
    expect(
      saysNothing(
        serviceShown({ word: "Updated today", look: "new" }, quiet, false),
        "reading",
      ),
    ).toBe(false);
  });

  test("what needs the owner says so before what else is true", () => {
    expect(
      serviceShown({ word: "New today", look: "new" }, quiet, true),
    ).toEqual({ kind: "needs", word: "Needs you" });
  });

  test("a service of a host out of reach is not read, unless it is gone", () => {
    expect(serviceShown(logging, down, true)).toEqual({
      kind: "quiet",
      word: "Not read",
    });
    expect(
      serviceShown({ word: "Gone since Tuesday", look: "gone" }, down, false),
    ).toEqual({
      kind: "aside",
      word: "Gone since Tuesday",
    });
  });

  test("a stream the hub says needs the owner, or cannot read, says so", () => {
    expect(serviceShown(logging, quiet, false, "attention")).toEqual({
      kind: "needs",
      word: "Needs you",
    });
    expect(
      serviceShown({ word: "Not read", look: "log" }, quiet, false, "unread"),
    ).toEqual({ kind: "needs", word: "Not read" });
  });

  test("silence is ongoing, and what is new or updated is fine", () => {
    expect(
      serviceShown({ word: "Silent for 6 days", look: "silent" }, quiet, false)
        .kind,
    ).toBe("ongoing");
    expect(
      serviceShown({ word: "Updated today", look: "new" }, quiet, false).kind,
    ).toBe("ok");
  });
});

test("an update names the versions it moved between, where the hub knows them", () => {
  const stream = { name: "app" };
  expect(updateWords({ stream, from: "2.4.0", to: "2.4.1" })).toBe(
    "app updated 2.4.0 to 2.4.1",
  );
  expect(updateWords({ stream, from: null, to: "2.4.1" })).toBe(
    "app updated to 2.4.1",
  );
  expect(updateWords({ stream, from: null, to: null })).toBe("app was updated");
});

test("a change is told in words", () => {
  expect(
    changeWords(change({ first: true, at_ms: at(30, 11, 20) }), NOW),
  ).toEqual({
    when: "Mon 11:20",
    what: "app appeared",
    more: "A new container, watched from its first line.",
  });
  expect(changeWords(change(), NOW)).toEqual({
    when: "Today 02:14",
    what: "app was recreated",
    more: "A new container in its place, from example/app:1.",
  });
  expect(changeWords(change({ image: null }), NOW).more).toBe(
    "A new container in its place.",
  );
  expect(
    changeWords(change({ kind: "image_changed", image: "pg:17.7" }), NOW),
  ).toMatchObject({
    what: "app moved to another image",
    more: "Now pg:17.7.",
  });
  expect(
    changeWords(change({ kind: "image_changed", image: null }), NOW).more,
  ).toBe("");
  expect(
    changeWords(
      change({ kind: "updated", from: "2026.11.0", to: "2026.12.0" }),
      NOW,
    ).what,
  ).toBe("app updated 2026.11.0 to 2026.12.0");
  expect(changeWords(change({ kind: "updated" }), NOW).what).toBe(
    "app updated",
  );
  expect(
    changeWords(change({ kind: "gone", at_ms: at(1, 16, 45) }), NOW),
  ).toEqual({
    when: "Tue 16:45",
    what: "app is gone",
    more: "Its container, from example/app:1, is no longer on the host.",
  });
  expect(changeWords(change({ kind: "gone", image: null }), NOW).more).toBe(
    "Its container is no longer on the host.",
  );
  expect(changeWords(change({ kind: "other" }), NOW).what).toBe("app changed");
});

test("a time this week is told by its day, an older one by its date", () => {
  expect(weekTime(at(3, 22, 46), NOW)).toBe("22:46");
  expect(weekTime(at(27, 21, 2), NOW)).toBe("Fri 21:02");
  expect(weekTime(new Date(2026, 9, 14, 10, 5).getTime(), NOW)).toBe(
    "14 Oct 10:05",
  );
});

test("the services are ordered by what to look at, or by a column", () => {
  const rows = [
    {
      stream: stream({ id: 1, name: "b", open_issues: 2, events_per_hour: 5 }),
      state: { word: "Logging", look: "log" as const },
    },
    {
      stream: stream({ id: 2, name: "a", open_issues: 0, events_per_hour: 50 }),
      state: { word: "Logging", look: "log" as const },
    },
    {
      stream: stream({ id: 3, name: "c", open_issues: 0, events_per_hour: 0 }),
      state: { word: "Gone", look: "gone" as const },
    },
  ];
  const names = (
    key: Parameters<typeof sortServices>[1]["key"],
    dir: 1 | -1 = 1,
  ) => sortServices(rows, { key, dir }).map((r) => r.stream.name);
  expect(names("look")).toEqual(["c", "b", "a"]);
  expect(names("name")).toEqual(["a", "b", "c"]);
  expect(names("name", -1)).toEqual(["c", "b", "a"]);
  expect(names("rate", -1)).toEqual(["a", "b", "c"]);
  expect(names("issues", -1)).toEqual(["b", "a", "c"]);
  expect(names("state")).toEqual(["c", "a", "b"]);
  // What needs the owner comes before what changed.
  const needing = [
    ...rows,
    {
      stream: stream({ id: 4, name: "d" }),
      state: { word: "Logging", look: "log" as const },
      needs: true,
    },
  ];
  const first = (key: "look" | "state") =>
    sortServices(needing, { key, dir: 1 })[0]?.stream.name;
  expect(first("look")).toBe("d");
  expect(first("state")).toBe("d");
});
