import { expect, test } from "vitest";

import { clock } from "../format";
import {
  alertNames,
  type Change,
  changeRow,
  changesSince,
  firstHour,
  H,
  handledRows,
  hostCells,
  type IssueRow,
  linesByHour,
  lookedWords,
  type Need,
  needBlocks,
  needMarks,
  type Pipeline,
  type Problem,
  rateNow,
  sentence,
  sentShare,
  SIEVE_HEIGHT,
  sieveHeight,
  stagesOf,
  type Story,
  trendWords,
  type TroubleBody,
  type Verdict,
} from "./model";

const MIN = 60_000;
// A Thursday afternoon, in this machine's own zone.
const NOW = new Date(2026, 11, 3, 15, 30).getTime();
const FIRST = firstHour(NOW);

function verdict(overrides: Partial<Verdict> = {}): Verdict {
  return {
    state: "attention",
    needs: 1,
    streams: 1,
    sources: 1,
    last_run_ms: NOW,
    next_run_ms: NOW + 300_000,
    ...overrides,
  };
}

function need(overrides: Partial<Need> = {}): Need {
  return {
    reason: "new",
    title: "ERROR one",
    issue_id: 42,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    since_ms: NOW - 52 * MIN,
    count: 5,
    level: 40,
    error: null,
    muted: false,
    alert_sent_ms: null,
    summary: null,
    fold: null,
    folded: 1,
    topic: null,
    ...overrides,
  };
}

function row(overrides: Partial<IssueRow> = {}): IssueRow {
  return {
    id: 42,
    title: "ERROR one",
    topic: null,
    kind: "log",
    status: "new",
    hard_rule: false,
    first_seen_ms: NOW - 3 * H,
    last_seen_ms: NOW - 2 * MIN,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    alert_sent_ms: null,
    summary: null,
    ...overrides,
  };
}

function problem(lead: Partial<IssueRow> = {}, rest: Partial<Problem> = {}) {
  const made = row(lead);
  return {
    lead: made,
    ids: [made.id],
    members: 1,
    count: 5,
    last_day: Array.from({ length: 24 }, (_, i) => (i >= 21 ? 4 : 0)),
    baseline_per_hour: null,
    first_seen_ms: made.first_seen_ms,
    last_seen_ms: made.last_seen_ms,
    ...rest,
  } satisfies Problem;
}

function story(id: number, members: [number, boolean?][]): Story {
  return {
    id,
    title: "They began together",
    members: members.map(([issue, shown]) => ({
      issue_id: issue,
      title: `issue ${String(issue)}`,
      source: { id: 1, name: "nas" },
      stream: { id: 12, name: "db" },
      bucket: "live",
      shown: shown ?? true,
    })),
  };
}

test("the verdict counts things in words up to nine, then in figures", () => {
  expect(sentence(verdict({ state: "quiet", needs: 0 }))).toBe(
    "Nothing needs you.",
  );
  expect(sentence(verdict({ needs: 3, things: 1 }))).toBe(
    "One thing needs you.",
  );
  expect(sentence(verdict({ needs: 5, things: 2 }))).toBe(
    "Two things need you.",
  );
  expect(sentence(verdict({ needs: 30, things: 12 }))).toBe(
    "12 things need you.",
  );
  // A hub from before it counted things gives its needs.
  expect(sentence(verdict({ needs: 3 }))).toBe("Three things need you.");
  expect(sentence(verdict({ state: "reading" }))).toBe("Reading your hosts.");
  expect(sentence(verdict({ state: "empty" }))).toBe(
    "Not watching anything yet.",
  );
});

test("each problem that needs the owner is a block, with the reason the needs list gives it", () => {
  const blocks = needBlocks(
    [need({ reason: "worse", issue_id: 42, since_ms: NOW - 20 * MIN })],
    [
      problem(
        {
          id: 42,
          topic: "Disk nearly full",
          summary: "The disk is at 94 %.",
          alert_sent_ms: NOW - 5 * MIN,
        },
        { ids: [42, 43], members: 2, baseline_per_hour: 2 },
      ),
    ],
    [],
  );
  expect(blocks).toHaveLength(1);
  expect(blocks[0]).toMatchObject({
    key: "issue:42",
    kind: "issue",
    state: ["needs", "Worse"],
    serious: false,
    where: "app on nas",
    sinceMs: NOW - 20 * MIN,
    alertSentMs: NOW - 5 * MIN,
    name: "Disk nearly full",
    href: "/issues/42",
    issueId: 42,
    summary: "The disk is at 94 %.",
    ids: [42, 43],
    others: [],
    usual: 2,
  });
  expect(blocks[0]?.values).toHaveLength(24);
});

test("an issue the needs list did not reach takes its state from its own row", () => {
  const states = (lead: Partial<IssueRow>) =>
    needBlocks([], [problem(lead)], [])[0]?.state;
  expect(states({ hard_rule: true })).toEqual(["serious", "Serious"]);
  expect(states({ status: "returned" })).toEqual(["needs", "Came back"]);
  expect(states({ status: "untriaged" })).toEqual([
    "needs",
    "Not assessed yet",
  ]);
  expect(states({ status: "open" })).toEqual(["needs", "Needs you"]);
});

test("problems whose issues began together are one block, with the story's other issues under it", () => {
  const blocks = needBlocks(
    [need({ issue_id: 1 }), need({ issue_id: 5 }), need({ issue_id: 9 })],
    [
      problem({ id: 1, topic: "Postgres is refusing connections" }),
      problem({ id: 9, topic: "On its own" }),
      problem(
        { id: 5, topic: "Worker jobs are being retried" },
        { ids: [5, 6] },
      ),
    ],
    // Issue 6 is of the story, not its problem's lead; 7 is told with them
    // though it does not need the owner, and 8 was set aside.
    [story(3, [[1], [6], [7], [8, false]])],
  );
  expect(blocks.map((b) => b.key)).toEqual(["issue:1", "issue:9"]);
  expect(blocks[0]?.others).toEqual([
    { id: 5, name: "Worker jobs are being retried", where: "app on nas" },
    { id: 7, name: "issue 7", where: "db on nas" },
  ]);
  // Resolve and Mute act on every issue of the block.
  expect(blocks[0]?.ids).toEqual([1, 5, 6, 7]);
  expect(blocks[1]?.others).toEqual([]);
});

test("hosts lost together are told by the drop, with only what needs the owner under it", () => {
  const words = [
    "hub lost sight of nas and attic in the same minute.",
    "Look.",
  ];
  const drop = {
    ...story(3, [[1], [5], [7]]),
    title: "Two hosts dropped off the network at 17:25",
    hosts: ["nas", "attic"],
    began_ms: 5,
    drop: words,
  };
  const blocks = needBlocks(
    [need({ issue_id: 1 }), need({ issue_id: 5 })],
    [
      problem({ id: 1, topic: "Tunnel resets" }),
      problem({ id: 5, topic: "Adapter disconnected" }),
    ],
    [drop],
  );
  expect(blocks).toHaveLength(1);
  expect(blocks[0]).toMatchObject({
    key: "story:3",
    where: "nas, attic",
    sinceMs: 5,
    name: "Two hosts dropped off the network at 17:25",
    summary: words.join(" "),
    ids: [1, 5],
    lead: null,
    issueId: null,
  });
  expect(blocks[0]?.others.map((o) => o.name)).toEqual([
    "Tunnel resets",
    "Adapter disconnected",
  ]);
  // One thing left is still wrong with the network back, so it is told as itself.
  const [left] = needBlocks(
    [need({ issue_id: 5 })],
    [problem({ id: 5, topic: "Adapter disconnected" })],
    [drop],
  );
  expect(left).toMatchObject({ name: "Adapter disconnected", ids: [5] });
  expect(left?.others).toEqual([]);
  // A crash sharing a problem with one of its issues keeps a block of its own.
  const apart = needBlocks(
    [],
    [
      problem({ id: 1, topic: "Tunnel resets" }, { ids: [1] }),
      problem({ id: 5, topic: "Adapter disconnected" }),
      problem({ id: 9, topic: "Crashing", hard_rule: true }, { ids: [9, 7] }),
    ],
    [drop],
  );
  expect(apart.map((b) => [b.key, b.serious])).toEqual([
    ["issue:9", true],
    ["story:3", false],
  ]);
});

test("a block says the others may stop with it only where every story ties them to its own problem", () => {
  const tied = (stories: Story[], ids = [1]) =>
    needBlocks(
      [need({ issue_id: 1 })],
      [problem({ id: 1 }, { ids })],
      stories,
    )[0]?.tied;
  const caused = { link: "caused", cause_issue_id: 1 } as const;
  const one = story(3, [[1], [7]]);
  expect(tied([{ ...one, ...caused }])).toBe(true);
  // The cause may be another issue of the block's own problem.
  expect(tied([{ ...one, ...caused, cause_issue_id: 2 }], [1, 2])).toBe(true);
  expect(tied([{ ...one, link: "related", cause_issue_id: 1 }])).toBe(false);
  // The evidence points at another issue, which this one would not end.
  expect(tied([{ ...one, ...caused, cause_issue_id: 7 }])).toBe(false);
  // A hub from before it looked for evidence says nothing of it.
  expect(tied([one])).toBe(false);
  const other = story(4, [[1], [8]]);
  expect(tied([{ ...one, ...caused }, other])).toBe(false);
  expect(tied([])).toBe(false);
});

test("a host out of reach and a stream not read are blocks, the host first, and its own issue is not told twice", () => {
  const blocks = needBlocks(
    [
      need({
        reason: "unreachable",
        title: "The host cannot be reached",
        issue_id: 23,
        source: { id: 4, name: "store-1" },
        stream: null,
        error: "connection refused",
      }),
      need({
        reason: "unread",
        title: "The stream could not be read",
        issue_id: null,
        stream: { id: 12, name: "db" },
        error: "permission denied",
      }),
      need({ issue_id: 42, reason: "hard_rule" }),
    ],
    [
      problem({
        id: 23,
        kind: "observation",
        source: { id: 4, name: "store-1" },
        stream: null,
      }),
      problem({ id: 42, hard_rule: true }),
    ],
    [],
  );
  expect(blocks.map((b) => [b.kind, b.name, b.state[1]])).toEqual([
    ["host", "store-1 cannot be reached", "Out of reach"],
    // What is serious leads whatever the order it came in.
    ["issue", "ERROR one", "Serious"],
    ["stream", "db on nas could not be read", "Not read"],
  ]);
  const [host, , stream] = blocks;
  expect(host).toMatchObject({
    serious: true,
    href: "/hosts/4",
    summary: "connection refused",
    ids: [],
    issueId: 23,
  });
  expect(stream).toMatchObject({
    serious: false,
    href: "/hosts/1",
    where: "db on nas",
    summary: "permission denied",
    ids: [],
  });
});

test("until the problems are read the blocks are the needs as the dashboard lists them", () => {
  const blocks = needBlocks(
    [
      need({ topic: "Disk nearly full", summary: "At 94 %." }),
      need({
        reason: "new",
        title: "3 devices are offline",
        issue_id: null,
        stream: null,
        fold: "1:offline:new",
        folded: 3,
      }),
    ],
    null,
    [],
  );
  expect(blocks.map((b) => [b.kind, b.name, b.href, b.ids])).toEqual([
    ["issue", "Disk nearly full", "/issues/42", [42]],
    ["fold", "3 devices are offline", "/issues", []],
  ]);
  expect(blocks[0]?.summary).toBe("At 94 %.");
  expect(blocks[0]?.values).toBeNull();
});

test("a block's bars are marked with the stream's changes, the alert and a missed run, the newest three", () => {
  const [block] = needBlocks(
    [need({ since_ms: FIRST + 9 * H + 30 * MIN })],
    [
      problem({
        kind: "observation",
        title: "Backup was missed",
        alert_sent_ms: FIRST + 9 * H + 40 * MIN,
      }),
    ],
    [],
  );
  if (block === undefined) throw new Error("no block");
  const detail = {
    id: 42,
    assessment: null,
    changes: [
      { at_ms: FIRST + 3 * H + 5 * MIN, kind: "updated", detail: { to: "2" } },
      { at_ms: FIRST + 2 * H, kind: "image_changed", detail: {} },
      // Not a change to what runs.
      { at_ms: FIRST + 20 * H, kind: "checkpoint_reset", detail: {} },
      // Before the 24 hours.
      { at_ms: FIRST - H, kind: "created", detail: {} },
    ],
  };
  const time = (ms: number) => clock(ms, ms);
  expect(needMarks(block, detail, FIRST)).toEqual([
    { at: 9, words: `Alert, ${time(FIRST + 9 * H + 40 * MIN)}` },
    { at: 9, words: `Run missed, ${time(FIRST + 9 * H + 30 * MIN)}` },
    { at: 3, words: `Update, ${time(FIRST + 3 * H + 5 * MIN)}` },
  ]);
  expect(needMarks(block, null, FIRST)).toHaveLength(2);
});

function pipeline(overrides: Partial<Pipeline> = {}): Pipeline {
  return {
    events_read: 118_402,
    candidates: 4_310,
    patterns: 900,
    known_or_ignored: 850,
    new_issues: 12,
    runs: 200,
    triaged: 46,
    model_cost_usd: "0.140000",
    model_cost_known: true,
    digest_items: 13,
    alerts: 2,
    ignored_events: 2_604,
    known_events: 1_362,
    ...overrides,
  };
}

test("the day's lines are six stages, each with what fell away and where it leads", () => {
  const stages = stagesOf(pipeline(), "the digest at 08:00", [
    "Disk nearly full on db-1",
    "Certificate expires on web-1",
  ]);
  expect(stages.map((s) => [s.n, s.name, s.href])).toEqual([
    [118_402, "Lines read", "/logs"],
    [4_310, "Worth a look", "/tuning/rules"],
    [344, "New or changed", "/logs"],
    [46, "Patterns sent to the model", "/issues?tab=aside"],
    [15, "Worth telling you", "/issues?tab=ongoing"],
    [2, "Alerts sent", "/issues"],
  ]);
  expect(stages.map((s) => s.fell)).toEqual([
    "114,092 were routine: below the level Panoptes watches, and nothing that reads badly.",
    "2,604 matched one of your ignore rules. 1,362 were of patterns seen before with nothing new.",
    "Grouped by pattern into issues, 12 of them new today.",
    "What it judged harmless was set aside.",
    "13 can wait for the digest at 08:00.",
    "For Disk nearly full on db-1 and 1 more.",
  ]);
});

test("a day with nothing sent, kept or alerted says so at each stage", () => {
  const stages = stagesOf(
    pipeline({
      events_read: 0,
      candidates: 0,
      ignored_events: 0,
      known_events: 0,
      new_issues: 0,
      triaged: 0,
      digest_items: 0,
      alerts: 0,
    }),
    "the next digest",
    [],
  );
  expect(stages.map((s) => s.n)).toEqual([0, 0, 0, 0, 0, 0]);
  expect(stages[0]?.fell).toBe("No line has been read yet today.");
  expect(stages[3]?.fell).toBe("Nothing left your network.");
  expect(stages[4]?.fell).toBe("Nothing is waiting for the digest.");
  expect(stages[5]?.fell).toBe("Nothing needed an alert.");
});

test("a hub that counted no ignored or known lines, or more than there were, still gives a stage", () => {
  const old = pipeline();
  delete old.ignored_events;
  delete old.known_events;
  expect(stagesOf(old, "the next digest", [])[2]?.n).toBe(4_310);
  const over = pipeline({ ignored_events: 4_000, known_events: 4_000 });
  expect(stagesOf(over, "the next digest", [])[2]?.n).toBe(0);
  const one = pipeline({ triaged: 1, alerts: 1, known_events: 1 });
  const stages = stagesOf(one, "the next digest", ["Disk nearly full on db-1"]);
  expect(stages[1]?.fell).toContain("1 was of patterns seen before");
  expect(stages[3]?.name).toBe("Pattern sent to the model");
  expect(stages[5]).toMatchObject({
    name: "Alert sent",
    fell: "For Disk nearly full on db-1.",
  });
  expect(stagesOf(one, "the next digest", [])[5]?.fell).toBe(
    "Each is on the issue it was about.",
  );
});

test("the stages are drawn on a cube-root scale, so that the alerts still show", () => {
  // A band across the page: its shape is the same most days, so it takes
  // little of it.
  expect(SIEVE_HEIGHT).toBe(34);
  expect(sieveHeight(118_402, 118_402)).toBe(34);
  expect(sieveHeight(118_402 / 8, 118_402)).toBeCloseTo(17);
  // Two alerts beside a hundred thousand lines are still drawn.
  expect(sieveHeight(2, 118_402)).toBe(2.5);
  expect(sieveHeight(1, 10_000_000)).toBe(2.5);
  expect(sieveHeight(0, 118_402)).toBe(0);
  expect(sieveHeight(5, 0)).toBe(0);
  // Never taller than the lines read, whatever the counts say.
  expect(sieveHeight(200, 100)).toBe(34);
  expect(sentShare(0, 500)).toBe(0);
  expect(sentShare(5, 0)).toBe(0);
  expect(sentShare(125, 1000)).toBe(50);
  expect(sentShare(2000, 1000)).toBe(100);
});

function window(overrides: Record<string, unknown> = {}) {
  const at = NOW - 10 * H;
  return {
    id: 7,
    start_ms: at - 4 * MIN,
    end_ms: at + 14 * MIN,
    holds_until_ms: at + 60 * MIN,
    settled: true,
    events: [
      {
        kind: "ha_updated",
        words: "Home Assistant Core updated",
        source_id: 1,
        host: "nas",
        at_ms: at,
      },
    ],
    more_events: 0,
    began: 123,
    stopped: 123,
    still: 0,
    words: "Home Assistant Core updated",
    ...overrides,
  };
}

function alerted(overrides: Record<string, unknown> = {}) {
  return {
    id: 7,
    title: "certificate expires in <n> days",
    topic: "Certificate for mail.example.org expires in 3 days",
    status: "resolved",
    resolved_ms: NOW - 2 * H,
    source: { id: 2, name: "web-1" },
    stream: { id: 5, name: "caddy" },
    ...overrides,
  };
}

test("handled lists the windows and the alerts whose issues all resolved, newest first, each with where it leads", () => {
  const body = {
    first_hour_ms: FIRST,
    hours: 24,
    windows: [
      window(),
      window({
        id: 8,
        start_ms: NOW - 30 * MIN,
        events: [
          {
            kind: "container_recreated",
            words: "runner-2 recreated",
            source_id: 3,
            host: "build-1",
            at_ms: NOW - 30 * MIN,
          },
        ],
        settled: false,
        holds_until_ms: NOW + 20 * MIN,
        words: "runner-2 recreated on build-1",
      }),
      window({ id: 9, start_ms: NOW - 20 * H, events: [], still: 2 }),
    ],
    alerts: [
      { id: 1, at_ms: NOW - 3 * H, sent_ms: NOW - 3 * H, issues: [alerted()] },
      // Still open, so it is among what needs the owner, not here.
      {
        id: 2,
        at_ms: NOW - H,
        sent_ms: NOW - H,
        issues: [alerted({ id: 8, status: "open", resolved_ms: null })],
      },
      {
        id: 3,
        at_ms: NOW - 5 * H,
        sent_ms: null,
        issues: [
          alerted({ id: 9, topic: null, resolved_ms: NOW - 4 * H }),
          alerted({ id: 10, resolved_ms: NOW - 26 * H }),
        ],
      },
      { id: 4, at_ms: NOW - H, sent_ms: NOW - H, issues: [] },
    ],
  };
  const rows = handledRows(body, NOW);
  expect(rows.map((r) => [r.key, r.href])).toEqual([
    ["window:8", "/issues?maintenance=8"],
    ["alert:1", "/issues/7"],
    ["alert:3", "/issues/9"],
    ["window:7", "/issues?maintenance=7"],
    ["window:9", "/issues?maintenance=9"],
  ]);
  // What each is drawn with: a container's window apart from a host's.
  expect(rows.map((r) => r.about)).toEqual([
    "container",
    "alert",
    "alert",
    "change",
    "change",
  ]);
  expect(rows[0]).toMatchObject({
    time: clock(NOW - 30 * MIN, NOW),
    title: "runner-2 recreated on build-1",
    note: `Holding alerts until ${clock(NOW + 20 * MIN, NOW)}.`,
  });
  expect(rows[1]).toMatchObject({
    title: "Alert sent: certificate for mail.example.org expires in 3 days",
    note: `Resolved ${clock(NOW - 2 * H, NOW)}.`,
  });
  expect(rows[2]).toMatchObject({
    title: "Alert not delivered: certificate expires in <n> days and 1 more",
    note: `All resolved by ${clock(NOW - 4 * H, NOW)}.`,
  });
  expect(rows[3]?.note).toBe("123 issues began and stopped with it. No alert.");
  expect(rows[4]?.note).toBe("123 issues began with it, 2 still going.");
  // What the day's alerts were about, for the funnel's last stage.
  expect(alertNames(body, NOW - 4 * H)).toEqual([
    "Certificate for mail.example.org expires in 3 days on web-1",
    "Certificate for mail.example.org expires in 3 days on web-1",
  ]);
  expect(alertNames(null, 0)).toEqual([]);
});

function change(overrides: Partial<Change> = {}): Change {
  return {
    kind: "issue_new",
    at_ms: NOW - H,
    source: { id: 1, name: "nas" },
    stream: { id: 11, name: "app" },
    issue_id: 42,
    title: "ERROR one",
    topic: null,
    bucket: "live",
    reason: null,
    image: null,
    from: null,
    to: null,
    since_ms: null,
    ...overrides,
  };
}

test("each kind of change is a row with its state, its words and where it leads", () => {
  const told = (overrides: Partial<Change>) => {
    const found = changeRow(change(overrides), 0);
    return found === null
      ? null
      : [found.kind, found.word, found.text, found.href];
  };
  expect(told({ topic: "Disk nearly full", bucket: "needs" })).toEqual([
    "needs",
    "New",
    "Disk nearly full, app on nas",
    "/issues/42",
  ]);
  expect(told({ kind: "issue_worse" })).toEqual([
    "ongoing",
    "Worse",
    "ERROR one, app on nas",
    "/issues/42",
  ]);
  expect(told({ kind: "issue_returned", stream: null })?.slice(0, 3)).toEqual([
    "ongoing",
    "Came back",
    "ERROR one, nas",
  ]);
  // Stopped or resolved is never amber, whatever group the hub names.
  expect(told({ kind: "issue_stopped", bucket: "needs" })?.[0]).toBe("quiet");
  expect(told({ kind: "issue_resolved", bucket: null })?.slice(0, 2)).toEqual([
    "resolved",
    "Resolved",
  ]);
  const service = { issue_id: null, title: null };
  expect(told({ ...service, kind: "service_new" })).toEqual([
    "ongoing",
    "New service",
    "app appeared on nas",
    "/hosts/1/services/11",
  ]);
  expect(told({ ...service, kind: "service_gone" })).toEqual([
    "aside",
    "Gone",
    "app is no longer on nas",
    "/hosts/1",
  ]);
  expect(told({ ...service, kind: "service_updated", to: "2.4.1" })).toEqual([
    "ongoing",
    "Updated",
    "app on nas moved to 2.4.1",
    "/hosts/1/services/11",
  ]);
  expect(told({ ...service, kind: "service_updated" })?.[2]).toBe(
    "app on nas was updated",
  );
  expect(told({ ...service, kind: "service_silent" })?.slice(1, 3)).toEqual([
    "Silent",
    "app on nas has gone silent",
  ]);
  expect(told({ ...service, kind: "host_unreachable", stream: null })).toEqual([
    "serious",
    "Out of reach",
    "nas stopped answering",
    "/hosts/1",
  ]);
  expect(told({ ...service, kind: "host_back", stream: null })).toEqual([
    "ok",
    "Back",
    "nas answers again",
    "/hosts/1",
  ]);
  // A kind the hub added after this page was built is left out.
  expect(told({ kind: "host_renamed" })).toBeNull();
});

test("the changes are asked from the last look, never later than the 24 hours and never past what the hub allows", () => {
  expect(changesSince(null, NOW)).toBe(FIRST);
  expect(changesSince(NOW - 5 * MIN, NOW)).toBe(FIRST);
  expect(changesSince(NOW - 3 * 24 * H, NOW)).toBe(NOW - 3 * 24 * H);
  const far = changesSince(NOW - 30 * 24 * H, NOW);
  expect(far).toBeGreaterThan(NOW - 8 * 24 * H);
  expect(far).toBeLessThan(NOW - 7.9 * 24 * H);
});

test("when the owner last looked is said by the day", () => {
  const at = (day: number, hour: number) =>
    new Date(2026, 11, day, hour, 14).getTime();
  expect(lookedWords(at(3, 9), NOW)).toBe("Today at 09:14");
  expect(lookedWords(at(2, 22), NOW)).toBe("Yesterday at 22:14");
  expect(lookedWords(at(1, 22), NOW)).toBe("1 December at 22:14");
});

test("a known problem is told against its usual rate, or by when it was last seen", () => {
  const at = (last: number[], rest: Partial<Problem> = {}) =>
    trendWords(
      problem(
        {},
        { last_day: [...Array<number>(22).fill(0), ...last], ...rest },
      ),
      NOW,
    );
  expect(rateNow([0, 0, 7, 2])).toBe(7);
  expect(rateNow([0, 0, 2, 9])).toBe(9);
  expect(rateNow([])).toBe(0);
  expect(at([10, 4], { baseline_per_hour: 8 })).toBe("As usual");
  expect(at([21, 4], { baseline_per_hour: 8 })).toBe(
    "2.6 times its usual rate",
  );
  expect(at([400, 4], { baseline_per_hour: 8 })).toBe(
    "50 times its usual rate",
  );
  expect(at([3, 1])).toBe("3 an hour, with no usual rate yet");
  expect(at([0, 0], { last_seen_ms: NOW - 5 * H })).toBe(
    `Last seen ${clock(NOW - 5 * H, NOW)}`,
  );
  expect(
    trendWords(
      problem({ kind: "observation" }, { first_seen_ms: NOW - 2 * H }),
      NOW,
    ),
  ).toBe(`Since ${clock(NOW - 2 * H, NOW)}`);
});

function trouble(issues: TroubleBody["issues"]): TroubleBody {
  return {
    first_hour_ms: FIRST,
    hours: 24,
    issues,
    maintenance: [
      {
        id: 3,
        words: "Docker was upgraded on nas",
        source: { id: 1, name: "nas" },
        seen: [9],
      },
      {
        id: 4,
        words: "Elsewhere",
        source: { id: 2, name: "pi" },
        seen: [10],
      },
    ],
  };
}

test("a host's cell is the darkest of its issues, amber once one needed the owner, with what else the hour held", () => {
  const body = trouble([
    {
      id: 1,
      title: "ERROR chatty",
      topic: "Chatty but usual",
      source: { id: 1, name: "nas" },
      stream: { id: 11, name: "app" },
      // At its usual rate, then nine times it.
      seen: [2, 3, 20],
      counts: [10, 90, 10],
      baseline_per_hour: 10,
      needs_from_ms: null,
    },
    {
      id: 2,
      title: "ERROR new",
      topic: null,
      source: { id: 1, name: "nas" },
      stream: null,
      // No usual rate: once, then thirty times.
      seen: [3, 20, 21],
      counts: [1, 30, 30],
      baseline_per_hour: null,
      // From half past the twentieth hour.
      needs_from_ms: FIRST + 20 * H + 30 * MIN,
    },
    {
      id: 3,
      title: "ERROR elsewhere",
      topic: null,
      source: { id: 2, name: "pi" },
      stream: null,
      seen: [5],
      counts: [500],
    },
  ]);
  const cells = hostCells(1, {
    trouble: body,
    lane: {
      source_id: 1,
      events: [],
      marks: Array.from({ length: 24 }, (_, i) =>
        i === 12 ? "down" : i === 13 ? "maintenance" : null,
      ),
    },
    changes: [
      change({
        kind: "service_updated",
        at_ms: FIRST + 14 * H + 5 * MIN,
        to: "2.4.1",
      }),
      change({
        kind: "service_updated",
        at_ms: FIRST + 15 * H,
        source: { id: 2, name: "pi" },
      }),
      change({ kind: "issue_new", at_ms: FIRST + 16 * H }),
    ],
    first: FIRST,
  });
  const hour = (at: number) => clock(FIRST + at * H, FIRST + at * H);
  expect(cells).toHaveLength(24);
  expect(cells[0]).toEqual({ level: 0, tip: `${hour(0)}. Nothing seen` });
  expect(cells[2]).toEqual({ level: 1, tip: `${hour(2)}. Chatty but usual` });
  // Nine times its usual rate outranks a single sighting of another.
  expect(cells[3]).toEqual({
    level: 4,
    tip: `${hour(3)}. Chatty but usual; ERROR new`,
  });
  // Not the other host's.
  expect(cells[5]?.level).toBe(0);
  expect(cells[9]).toEqual({
    level: 0,
    maint: true,
    tip: `${hour(9)}. Maintenance: Docker was upgraded on nas`,
  });
  expect(cells[12]).toEqual({
    level: 0,
    down: true,
    tip: `${hour(12)}. Out of reach`,
  });
  expect(cells[13]).toEqual({
    level: 0,
    maint: true,
    tip: `${hour(13)}. Maintenance`,
  });
  expect(cells[14]).toEqual({
    level: 0,
    changed: true,
    tip: `${hour(14)}. app moved to 2.4.1`,
  });
  expect(cells[15]?.changed).toBeUndefined();
  // Amber from the hour the issue began to need the owner.
  expect(cells[20]).toEqual({
    level: 4,
    amber: true,
    tip: `${hour(20)}. Chatty but usual; ERROR new`,
  });
  expect(cells[21]).toMatchObject({ level: 4, amber: true });
  // Nothing read of the trouble leaves the reach and the updates.
  const bare = hostCells(1, {
    trouble: null,
    lane: undefined,
    changes: [],
    first: FIRST,
  });
  expect(bare.every((cell) => cell.level === 0)).toBe(true);
});

test("the lines read each hour are summed over the hosts that are watched", () => {
  const lanes = [
    { source_id: 1, events: [1, 2, null, 4], marks: [] },
    { source_id: 2, events: [10, 20, 30, 40], marks: [] },
    { source_id: 3, events: [100, 100, 100, 100], marks: [] },
  ];
  const lines = linesByHour(lanes, new Set([1, 2]));
  expect(lines).toHaveLength(24);
  expect(lines.slice(0, 5)).toEqual([11, 22, 30, 44, 0]);
});
