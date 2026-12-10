import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/preact";
import { beforeEach, expect, test, vi } from "vitest";

import { stubApi } from "../test-helpers";
import type { Conversation, Subject, Thread } from "./conversation";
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
