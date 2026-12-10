import { expect, test } from "vitest";

import {
  doneWords,
  type Group,
  ignoreWords,
  type Member,
  muteWords,
  placeWords,
  resolvedWords,
  resolveWords,
  scopeOf,
} from "./group";

function member(id: number, extra: Partial<Member> = {}): Member {
  return {
    id,
    title: `pattern ${String(id)}`,
    kind: "log",
    status: "open",
    hard_rule: false,
    level: 40,
    count: 1,
    first_seen_ms: 0,
    last_seen_ms: 0,
    source: { id: 1, name: "web-1" },
    stream: { id: 11, name: "app" },
    muted_until_ms: null,
    muted: false,
    pin: null,
    severity: null,
    stream_pin: null,
    stream_pin_origin: null,
    flapping: false,
    baseline: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    topic: "Retries",
    related: 0,
    resolved_ms: null,
    resolved_by: null,
    ...extra,
  };
}

function group(members: Member[]): Group {
  const resolved = members.filter((m) => m.status === "resolved").length;
  return {
    source: { id: 1, name: "web-1" },
    topic: "Retries",
    began_ms: 0,
    open: members.length - resolved,
    resolved,
    members,
  };
}

const DONE = {
  status: "resolved",
  resolved_ms: 0,
  resolved_by: "owner",
} as const;

test("the buttons count what they act on, and say the other once some are resolved", () => {
  const fresh = scopeOf(group([member(1), member(2), member(3)]));
  expect(resolveWords(fresh)).toBe("Resolve all 3");
  expect(muteWords(fresh)).toBe("Mute all 3 for a day");
  const begun = scopeOf(group([member(1), member(2), member(3, DONE)]));
  expect(resolveWords(begun)).toBe("Resolve the other 2");
  expect(muteWords(begun)).toBe("Mute all 2 for a day");
  const last = scopeOf(group([member(1), member(2, DONE)]));
  expect(resolveWords(last)).toBe("Resolve the last one");
  expect(muteWords(last)).toBe("Mute the last one for a day");
});

test("ignoring counts only the open log patterns of a stream", () => {
  const scope = scopeOf(
    group([
      member(1),
      member(2, { kind: "observation" }),
      member(3, { stream: null }),
      member(4, DONE),
    ]),
  );
  expect(scope.ignorable).toBe(1);
  expect(ignoreWords(scope)).toBe("Ignore this pattern…");
  expect(ignoreWords(scopeOf(group([member(1), member(2)])))).toBe(
    "Ignore these patterns…",
  );
});

test("the group is muted as one only when every open issue is", () => {
  expect(scopeOf(group([member(1, { muted: true }), member(2)])).muted).toBe(
    false,
  );
  expect(
    scopeOf(group([member(1, { muted: true }), member(2, DONE)])).muted,
  ).toBe(true);
});

test("the place names each service once, then the host", () => {
  expect(
    placeWords(
      group([
        member(1),
        member(2, { stream: { id: 12, name: "worker" } }),
        member(3),
      ]),
    ),
  ).toBe("app and worker on web-1");
  expect(placeWords(group([member(1, { stream: null })]))).toBe("web-1");
});

test("what was resolved says by whom", () => {
  const at = (ms: number) => `t${String(ms)}`;
  expect(resolvedWords(member(1, { ...DONE, resolved_ms: 5 }), at)).toBe(
    "Resolved t5 by you.",
  );
  expect(
    resolvedWords(
      member(1, { ...DONE, resolved_by: "hub", resolved_ms: 5 }),
      at,
    ),
  ).toBe("Resolved t5, as it stopped.");
  expect(resolvedWords(member(1), at)).toBe("");
  expect(doneWords(group([member(1), member(2, DONE)]))).toBe(
    "1 of 2 resolved",
  );
});
