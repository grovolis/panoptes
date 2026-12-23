import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/preact";
import { beforeEach, expect, test, vi } from "vitest";

import { held, stubApi } from "../test-helpers";
import type { ListAction } from "./list-actions";
import type { Conversation, Subject, Thread, Turn } from "./conversation";
import { leftWords, paragraphs, sentWords, subjectWords } from "./conversation";
import { ConversationPart } from "./conversation-part";

const NOW = new Date(2026, 11, 10, 21, 0).getTime();
const ISSUE: Subject = { kind: "issue", id: 7 };
const STORY: Subject = { kind: "story", id: 3, members: 3 };
const TOPIC: Subject = {
  kind: "topic",
  source: 2,
  topic: "Disk full",
  members: 4,
};
const PATH = "/api/issues/7/conversation";
const LIMITS = { questions: 12, question_chars: 2000, calls_per_hour: 30 };
const SENT = JSON.stringify({
  facts: ["Backups run at night."],
  groups: [
    { id: "g1", samples: [{}, {}, {}], before: { episodes: 2 } },
    { id: "g2", role: "context", samples: [{}] },
  ],
});

function thread(extra: Partial<Thread> = {}): Thread {
  return {
    id: 1,
    model: "synthetic-model",
    privacy: "standard",
    member_ids: [7],
    created_ms: NOW - 60_000,
    updated_ms: NOW - 60_000,
    closed_ms: null,
    questions_used: 1,
    questions_left: 11,
    cost_micro: 1_200,
    sent: SENT,
    turns: [
      { id: 1, role: "owner", text: "Why?", at_ms: NOW - 60_000 },
      {
        id: 2,
        role: "model",
        text: "Probably the backup.\n\n<b>Check</b> the disk.",
        at_ms: NOW - 60_000,
      },
    ],
    ...extra,
  };
}

function read(found: Thread | null, earlier: Thread[] = []): Conversation {
  return { thread: found, earlier, limits: LIMITS };
}

beforeEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function draw(subjects: Subject[] = [ISSUE], focus = 0) {
  return render(
    <ConversationPart subjects={subjects} now={NOW} focus={focus} />,
  );
}

test("what was sent is told from the data itself", () => {
  expect(sentWords(SENT)).toBe(
    "Sent to the model: this issue with its 3 newest lines, the 1 issue that began with it, 1 fact and 2 earlier times on record.",
  );
  expect(sentWords("not json")).toBe("Sent to the model when this began.");
  expect(leftWords(null, 12)).toBe("12 questions left.");
  expect(leftWords(thread(), 12)).toBe("11 questions left, $0.0012 so far.");
  expect(paragraphs("One.\n\n \n\nTwo.")).toEqual(["One.", "Two."]);
  expect(subjectWords(TOPIC)).toBe("The 4 about Disk full");
});

test("with no thread the box asks, and Enter sends the question", async () => {
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(null) },
    [`POST ${PATH}`]: { body: read(thread()) },
  });
  draw();
  const box = await screen.findByRole("textbox", { name: "Your question" });
  expect(
    screen.getByText(/Your first question sends it what triage sends/),
  ).toBeInTheDocument();
  fireEvent.input(box, { target: { value: "Why?" } });
  fireEvent.keyDown(box, { key: "Enter" });
  await screen.findByText("Probably the backup.");
  expect(fetched.to(`POST ${PATH}`)[0]?.body).toEqual({ text: "Why?" });
  expect(box).toHaveValue("");
  // The model's words are text, never markup.
  expect(screen.getByText("<b>Check</b> the disk.")).toBeInTheDocument();
  expect(document.querySelector(".chat b")).toBeNull();
  expect(
    screen.getByText(/11 questions left, \$0\.0012 so far\./),
  ).toBeInTheDocument();
});

test("Shift and Enter breaks the line rather than sending", async () => {
  const fetched = stubApi({ [`GET ${PATH}`]: { body: read(null) } });
  draw();
  const box = await screen.findByRole("textbox", { name: "Your question" });
  fireEvent.input(box, { target: { value: "Why" } });
  fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
  expect(fetched.to(`POST ${PATH}`)).toHaveLength(0);
});

test("a refusal is said, and the question stays to be sent again", async () => {
  stubApi({
    [`GET ${PATH}`]: { body: read(null) },
    [`POST ${PATH}`]: {
      status: 422,
      body: { detail: "Dry run is on, so nothing was sent to the model." },
    },
  });
  draw();
  const box = await screen.findByRole("textbox", { name: "Your question" });
  fireEvent.input(box, { target: { value: "Why?" } });
  fireEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Dry run is on, so nothing was sent to the model.",
  );
  expect(box).toHaveValue("Why?");
});

test("what was sent can be seen exactly", async () => {
  stubApi({ [`GET ${PATH}`]: { body: read(thread()) } });
  draw();
  const see = await screen.findByRole("button", {
    name: "See exactly what was sent",
  });
  fireEvent.click(see);
  expect(document.querySelector(".chat-data")).toHaveTextContent(
    '"Backups run at night."',
  );
  expect(
    screen.getByRole("button", { name: "Hide what was sent" }),
  ).toHaveAttribute("aria-expanded", "true");
});

test("the switch reads each subject's own thread", async () => {
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(thread()) },
    "GET /api/stories/3/conversation": { body: read(null) },
    "GET /api/topics/conversation": { body: read(null) },
  });
  draw([ISSUE, STORY, TOPIC]);
  await screen.findByText("Probably the backup.");
  expect(screen.getByRole("button", { name: "This issue" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "The 3 that began together" }),
  );
  await screen.findByText(/these issues together/);
  expect(screen.getByText("Kept with the story")).toBeInTheDocument();
  fireEvent.click(
    screen.getByRole("button", { name: "The 4 about Disk full" }),
  );
  await waitFor(() => {
    expect(fetched.to("GET /api/topics/conversation")).toHaveLength(1);
  });
  expect(fetched.to("GET /api/topics/conversation")[0]?.path).toBe(
    "/api/topics/conversation?source=2&topic=Disk+full",
  );
});

test("a spent thread offers only Start again, which keeps the old one", async () => {
  const spent = thread({ questions_used: 12, questions_left: 0 });
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(spent) },
    [`POST ${PATH}/restart`]: {
      body: read(null, [{ ...spent, closed_ms: NOW }]),
    },
  });
  draw();
  await screen.findByText(/has had its questions/);
  expect(screen.queryByRole("textbox")).toBeNull();
  fireEvent.click(screen.getByRole("button", { name: "Start again" }));
  await screen.findByRole("textbox", { name: "Your question" });
  expect(fetched.to(`POST ${PATH}/restart`)).toHaveLength(1);
  expect(screen.getByText("An earlier conversation")).toBeInTheDocument();
});

test("asking to talk focuses the box", async () => {
  stubApi({ [`GET ${PATH}`]: { body: read(null) } });
  const drawn = draw([ISSUE], 0);
  const box = await screen.findByRole("textbox", { name: "Your question" });
  drawn.rerender(<ConversationPart subjects={[ISSUE]} now={NOW} focus={1} />);
  expect(box).toHaveFocus();
});

function offered(offer: Turn["offer"]): Thread {
  const base = thread();
  return {
    ...base,
    turns: base.turns.map((turn) =>
      turn.role === "model" ? { ...turn, offer } : turn,
    ),
  };
}

const FACT = {
  kind: "fact" as const,
  text: "The monthly backup fills the disk.",
  why: "So the next assessment knows.",
  source_id: 2,
  stream_id: 11,
  state: "open" as const,
  stale: null,
};

test("a fact offered can be edited and added through the facts route", async () => {
  const fetched = stubApi({
    [`GET ${PATH}`]: [
      { body: read(offered(FACT)) },
      { body: read(offered({ ...FACT, state: "accepted" })) },
    ],
    "POST /api/facts": { status: 201, body: { id: 5 } },
    "POST /api/conversations/turns/2/decide": {
      body: { id: 2, state: "accepted" },
    },
  });
  const changed = vi.fn();
  render(
    <ConversationPart
      subjects={[ISSUE]}
      now={NOW}
      focus={0}
      onChanged={changed}
    />,
  );
  const fact = await screen.findByRole("textbox", { name: "The fact" });
  expect(
    screen.getByText(/assessment of this service from now on/),
  ).toBeInTheDocument();
  fireEvent.input(fact, { target: { value: "The monthly backup fills it." } });
  fireEvent.click(screen.getByRole("button", { name: "Add fact" }));
  await screen.findByText("Fact added.");
  await waitFor(() => {
    expect(changed).toHaveBeenCalled();
  });
  expect(fetched.to("POST /api/facts")[0]?.body).toEqual({
    text: "The monthly backup fills it.",
    source_id: 2,
    stream_id: 11,
  });
  expect(fetched.to("POST /api/conversations/turns/2/decide")[0]?.body).toEqual(
    { state: "accepted" },
  );
  expect(changed).toHaveBeenCalled();
  await screen.findByText(/Offered: Add this fact\. You took it\./);
});

test("an action offered for all is taken on all in one request that names the turn", async () => {
  const offer = {
    kind: "action" as const,
    action: "mute_day",
    issue_ids: [7, 8],
    why: "Expected until the backup ends.",
    state: "open" as const,
    stale: null,
  };
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(offered(offer)) },
    "POST /api/issues/actions": {
      body: {
        results: [
          { id: 7, outcome: "done", issue: { id: 7 } },
          { id: 8, outcome: "done", issue: { id: 8 } },
        ],
      },
    },
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  draw();
  fireEvent.click(
    await screen.findByRole("button", { name: "Mute all 2 for a day" }),
  );
  await screen.findByText("Done.");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/actions")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/issues/actions")[0]?.body).toEqual({
    action: "mute",
    ids: [7, 8],
    for_minutes: 1440,
    conversation_turn: 2,
  });
  expect(fetched.to("POST /api/issues/7/mute")).toEqual([]);
});

test("an offer one of whose issues the hub refuses says so and is not recorded as taken", async () => {
  const offer = {
    kind: "action" as const,
    action: "ignore_pattern",
    issue_ids: [7, 8],
    why: "Noise.",
    state: "open" as const,
    stale: null,
  };
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(offered(offer)) },
    "POST /api/issues/actions": {
      body: {
        results: [
          { id: 7, outcome: "done", issue: { id: 7 } },
          {
            id: 8,
            outcome: "failed",
            detail:
              "Only a log pattern can be ignored. Mute this issue instead.",
          },
        ],
      },
    },
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  draw();
  fireEvent.click(await screen.findByRole("button", { name: /Ignore/ }));
  await screen.findByText(/Only a log pattern can be ignored/);
  expect(fetched.to("POST /api/conversations/turns/2/decide")).toEqual([]);
});

test("Not now declines, and a stale offer says why with no button", async () => {
  const offer = {
    kind: "action" as const,
    action: "resolve",
    issue_ids: [7],
    why: "It stopped.",
    state: "open" as const,
    stale: null,
  };
  const fetched = stubApi({
    [`GET ${PATH}`]: [
      { body: read(offered(offer)) },
      {
        body: read(
          offered({
            ...offer,
            state: "stale",
            stale: "It has been resolved since.",
          }),
        ),
      },
    ],
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  draw();
  fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
  await screen.findByText("Offered: Resolve. It has been resolved since.");
  expect(fetched.to("POST /api/conversations/turns/2/decide")[0]?.body).toEqual(
    { state: "declined" },
  );
  expect(screen.queryByRole("button", { name: "Resolve" })).toBeNull();
});

test("the logs around it are sent once, and shown as Panoptes's own line", async () => {
  const lines =
    "Lines Panoptes sent on the owner's word: 2 of app.\n2026-12-10T20:58:00Z one\n2026-12-10T20:59:00Z two";
  const sent = thread();
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(sent) },
    [`POST ${PATH}/logs`]: {
      body: read({
        ...sent,
        turns: [
          ...sent.turns,
          { id: 3, role: "context", text: lines, at_ms: NOW },
        ],
      }),
    },
  });
  draw();
  fireEvent.click(
    await screen.findByRole("button", {
      name: "Send it the 10 minutes of logs around this",
    }),
  );
  await screen.findByText(/Panoptes sent 2 lines of the logs around this/);
  expect(fetched.to(`POST ${PATH}/logs`)).toHaveLength(1);
  expect(
    screen.queryByRole("button", {
      name: "Send it the 10 minutes of logs around this",
    }),
  ).toBeNull();
});

test("asking about the story switches to its thread and focuses the box", async () => {
  stubApi({
    [`GET ${PATH}`]: { body: read(thread()) },
    "GET /api/stories/3/conversation": { body: read(null) },
  });
  const drawn = render(
    <ConversationPart subjects={[ISSUE, STORY]} now={NOW} focus={0} />,
  );
  await screen.findByText("Probably the backup.");
  drawn.rerender(
    <ConversationPart
      subjects={[ISSUE, STORY]}
      now={NOW}
      focus={1}
      about="story"
    />,
  );
  await screen.findByText(/these issues together/);
  expect(
    screen.getByRole("button", { name: "The 3 that began together" }),
  ).toHaveAttribute("aria-pressed", "true");
  await waitFor(() => {
    expect(
      screen.getByRole("textbox", { name: "Your question" }),
    ).toHaveFocus();
  });
});

test("an action taken from an offer names its turn to each route", async () => {
  const offer = {
    kind: "action" as const,
    action: "resolve",
    issue_ids: [7],
    why: "It stopped.",
    state: "open" as const,
    stale: null,
  };
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(offered(offer)) },
    "POST /api/issues/7/resolve": { body: {} },
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  draw();
  fireEvent.click(await screen.findByRole("button", { name: "Resolve" }));
  await screen.findByText("Done.");
  await waitFor(() => {
    expect(fetched.to("POST /api/issues/7/resolve")).toHaveLength(1);
  });
  expect(fetched.to("POST /api/issues/7/resolve")[0]?.body).toEqual({
    conversation_turn: 2,
  });
});

const MUTE_BOTH = {
  kind: "action" as const,
  action: "mute_day",
  issue_ids: [7, 8],
  why: "Expected until the backup ends.",
  state: "open" as const,
  stale: null,
};

test("an offer taken shows as taken at once, before the hub answers", async () => {
  const mute = held({ body: {} });
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(offered(MUTE_BOTH)) },
    "POST /api/issues/7/mute": mute.reply,
    "POST /api/issues/8/mute": { body: {} },
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  draw();
  fireEvent.click(
    await screen.findByRole("button", { name: "Mute all 2 for a day" }),
  );
  expect(
    screen.getByText("Offered: Mute all 2 for a day. You took it."),
  ).toBeInTheDocument();
  expect(screen.getByText("Done.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Not now" })).toBeNull();
  mute.release();
  await waitFor(() => {
    expect(fetched.to("POST /api/conversations/turns/2/decide")).toHaveLength(
      1,
    );
  });
});

test("an offer the hub refuses comes back with the hub's sentence", async () => {
  stubApi({
    [`GET ${PATH}`]: { body: read(offered(MUTE_BOTH)) },
    "POST /api/issues/7/mute": {
      status: 409,
      body: { detail: "The issue changed while you looked." },
    },
  });
  draw();
  fireEvent.click(
    await screen.findByRole("button", { name: "Mute all 2 for a day" }),
  );
  expect(screen.getByText("Done.")).toBeInTheDocument();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "The issue changed while you looked.",
  );
  expect(
    screen.getByRole("button", { name: "Mute all 2 for a day" }),
  ).toBeInTheDocument();
  expect(screen.queryByText("Done.")).toBeNull();
});

test("Not now shows as left at once, before the hub answers", async () => {
  const decide = held({ body: {} });
  stubApi({
    [`GET ${PATH}`]: { body: read(offered(MUTE_BOTH)) },
    "POST /api/conversations/turns/2/decide": decide.reply,
  });
  draw();
  fireEvent.click(await screen.findByRole("button", { name: "Not now" }));
  expect(
    screen.getByText("Offered: Mute all 2 for a day. You left it."),
  ).toBeInTheDocument();
  decide.release();
});

test("an action offered is drawn through the page, which is given its issues and action", async () => {
  const fetched = stubApi({
    [`GET ${PATH}`]: { body: read(offered(MUTE_BOTH)) },
    "POST /api/issues/7/mute": { body: { id: 7 } },
    "POST /api/issues/8/mute": { body: { id: 8 } },
    "POST /api/conversations/turns/2/decide": { body: {} },
  });
  const onOffer = vi.fn(
    (_ids: number[], _action: ListAction, work: () => Promise<unknown>) =>
      work(),
  );
  render(
    <ConversationPart
      subjects={[ISSUE]}
      now={NOW}
      focus={0}
      onOffer={onOffer}
    />,
  );
  fireEvent.click(
    await screen.findByRole("button", { name: "Mute all 2 for a day" }),
  );
  expect(onOffer).toHaveBeenCalledTimes(1);
  expect(onOffer.mock.calls[0]?.[0]).toEqual([7, 8]);
  expect(onOffer.mock.calls[0]?.[1]).toMatchObject({
    kind: "mute",
    minutes: 1440,
  });
  await waitFor(() => {
    expect(fetched.to("POST /api/conversations/turns/2/decide")).toHaveLength(
      1,
    );
  });
});

test("an issue's thread read again never lands under another subject's tab", async () => {
  const again = held({
    body: read(thread({ turns: [turnOf("The issue's answer.")] })),
  });
  stubApi({
    "GET /api/issues/42/conversation": [{ body: read(null) }, again.reply],
    "GET /api/stories/7/conversation": {
      body: read(thread({ turns: [turnOf("The story's answer.")] })),
    },
  });
  const subjects: Subject[] = [
    { kind: "issue", id: 42 },
    { kind: "story", id: 7, members: 3 },
  ];
  const part = (n: number) => (
    <ConversationPart
      subjects={subjects}
      now={Date.now()}
      focus={0}
      again={n}
    />
  );
  const { rerender } = render(part(0));
  await screen.findByText(/^Ask the model about this issue\./);
  rerender(part(1));
  fireEvent.click(
    screen.getByRole("button", { name: "The 3 that began together" }),
  );
  await screen.findByText("The story's answer.");
  again.release();
  await new Promise((resolve) => setTimeout(resolve, 50));
  expect(screen.getByText("The story's answer.")).toBeInTheDocument();
  expect(screen.queryByText("The issue's answer.")).toBeNull();
});

function turnOf(text: string): Turn {
  return { id: 9, role: "model", text, at_ms: 1 };
}
