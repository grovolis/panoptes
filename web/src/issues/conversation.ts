import { api } from "../api";
import { count, plural, usd } from "../format";

// What a conversation is about: the issue, the issues that began with it, or
// the issues of its host that share its topic.
export type Subject =
  | { kind: "issue"; id: number }
  | { kind: "story"; id: number; members: number }
  | { kind: "topic"; source: number; topic: string; members: number };

export type Turn = {
  id: number;
  role: "owner" | "model" | "context";
  text: string;
  at_ms: number;
};

export type Thread = {
  id: number;
  model: string;
  privacy: string;
  member_ids: number[];
  created_ms: number;
  updated_ms: number;
  closed_ms: number | null;
  questions_used: number;
  questions_left: number;
  cost_micro: number;
  // The data section as it was sent, a JSON document.
  sent: string;
  turns: Turn[];
};

export type Conversation = {
  thread: Thread | null;
  earlier: Thread[];
  limits: { questions: number; question_chars: number; calls_per_hour: number };
};

export function pathOf(subject: Subject): string {
  switch (subject.kind) {
    case "issue":
      return `/api/issues/${String(subject.id)}/conversation`;
    case "story":
      return `/api/stories/${String(subject.id)}/conversation`;
    case "topic":
      return "/api/topics/conversation";
  }
}

function withQuery(subject: Subject, path: string): string {
  if (subject.kind !== "topic") return path;
  const query = new URLSearchParams({
    source: String(subject.source),
    topic: subject.topic,
  });
  return `${path}?${query.toString()}`;
}

export function readConversation(
  subject: Subject,
  signal?: AbortSignal,
): Promise<Conversation> {
  return api<Conversation>(
    "GET",
    withQuery(subject, pathOf(subject)),
    undefined,
    signal,
  );
}

export function askAbout(
  subject: Subject,
  text: string,
): Promise<Conversation> {
  return api<Conversation>("POST", withQuery(subject, pathOf(subject)), {
    text,
  });
}

export function startAgain(subject: Subject): Promise<Conversation> {
  return api<Conversation>(
    "POST",
    withQuery(subject, `${pathOf(subject)}/restart`),
  );
}

// The choice's words, on the switch between a story's and a topic's threads.
export function subjectWords(subject: Subject): string {
  switch (subject.kind) {
    case "issue":
      return "This issue";
    case "story":
      return `The ${count(subject.members)} that began together`;
    case "topic":
      return `The ${count(subject.members)} about ${subject.topic}`;
  }
}

export function keptWords(subject: Subject): string {
  return subject.kind === "story"
    ? "Kept with the story"
    : subject.kind === "topic"
      ? "Kept with the topic"
      : "Kept with the issue";
}

export function sameSubject(a: Subject, b: Subject): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

// One sentence of what the thread's data held, read from the data itself, so
// that it says what was sent and not what there is now.
export function sentWords(sent: string): string {
  let data: unknown;
  try {
    data = JSON.parse(sent);
  } catch {
    return "Sent to the model when this began.";
  }
  if (!isRecord(data) || !Array.isArray(data.groups)) {
    return "Sent to the model when this began.";
  }
  const groups = data.groups.filter(isRecord);
  const asked = groups.filter((group) => group.role !== "context");
  const beside = groups.length - asked.length;
  const lines = asked.reduce(
    (sum, group) =>
      sum + (Array.isArray(group.samples) ? group.samples.length : 0),
    0,
  );
  const facts = Array.isArray(data.facts) ? data.facts.length : 0;
  const earlier = asked.reduce(
    (sum, group) =>
      sum +
      (isRecord(group.before) && typeof group.before.episodes === "number"
        ? group.before.episodes
        : 0),
    0,
  );
  const parts = [
    asked.length === 1
      ? `this issue with its ${plural(lines, "newest line")}`
      : `${count(asked.length)} issues with ${plural(lines, "line")} between them`,
  ];
  if (beside > 0) {
    parts.push(`the ${plural(beside, "issue")} that began with it`);
  }
  if (facts > 0) parts.push(plural(facts, "fact"));
  if (earlier > 0) parts.push(`${plural(earlier, "earlier time")} on record`);
  const listed =
    parts.length === 1
      ? parts[0]
      : `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1] ?? ""}`;
  return `Sent to the model: ${listed ?? ""}.`;
}

export function costWords(micro: number): string {
  return usd((micro / 1_000_000).toFixed(6));
}

export function leftWords(thread: Thread | null, questions: number): string {
  const left = thread === null ? questions : thread.questions_left;
  const spent =
    thread === null || thread.cost_micro === 0
      ? ""
      : `, ${costWords(thread.cost_micro)} so far`;
  return `${plural(left, "question")} left${spent}.`;
}

export const NO_TOOLS =
  "The model has no tools: it reads only what Panoptes sent it, and nothing it says changes anything.";

// A reply's paragraphs, which the hub keeps separated by a blank line.
export function paragraphs(text: string): string[] {
  return text.split(/\n\s*\n/).filter((part) => part.trim() !== "");
}
