import { api, ApiError } from "../api";
import { count, plural, usd } from "../format";
import type { IssueRow, Pin } from "./issue";
import type { ListAction } from "./list-actions";
import { share } from "./shared";

// What a conversation is about: the issue, the issues that began with it, or
// the issues of its host that share its topic.
export type Subject =
  | { kind: "issue"; id: number }
  | { kind: "story"; id: number; members: number }
  | { kind: "topic"; source: number; topic: string; members: number };

type OfferState = {
  state: "open" | "accepted" | "declined" | "stale";
  // Why a stale offer can no longer be taken, in the hub's words.
  stale: string | null;
  why: string;
};

export type Offer =
  | (OfferState & {
      kind: "fact";
      text: string;
      source_id: number;
      stream_id: number | null;
    })
  | (OfferState & { kind: "action"; action: string; issue_ids: number[] });

export type Turn = {
  id: number;
  role: "owner" | "model" | "context";
  text: string;
  at_ms: number;
  offer?: Offer | null;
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
  // What became of the lines a question was to take with it.
  logs?: "sent" | "sent_before" | "none";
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

// Where a subject's conversation is read, which is also where it is kept.
export function conversationPath(subject: Subject): string {
  return withQuery(subject, pathOf(subject));
}

// Shared with the pane, which starts the read as it opens; `force` reads
// afresh, as after an offer was taken.
export function readConversation(
  subject: Subject,
  force = false,
): Promise<Conversation> {
  return share<Conversation>(conversationPath(subject), { force });
}

export function askAbout(
  subject: Subject,
  text: string,
  // An issue's question may take the lines around it along.
  withLogs = false,
): Promise<Conversation> {
  return api<Conversation>("POST", withQuery(subject, pathOf(subject)), {
    text,
    ...(withLogs ? { with_logs: true } : {}),
  });
}

export function sendLogs(subject: Subject): Promise<Conversation> {
  return api<Conversation>(
    "POST",
    withQuery(subject, `${pathOf(subject)}/logs`),
  );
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
  "The model has no tools: it reads only what Panoptes sent it, and changes nothing unless you take what it offers.";

// A reply's paragraphs, which the hub keeps separated by a blank line.
export function paragraphs(text: string): string[] {
  return text.split(/\n\s*\n/).filter((part) => part.trim() !== "");
}

const MUTES: Record<string, number> = {
  mute_hour: 60,
  mute_day: 24 * 60,
  mute_week: 7 * 24 * 60,
};

// The button an action offer is taken with, as the issue's page words it.
export function actionWords(action: string, issues: number): string {
  const all = issues > 1 ? ` all ${count(issues)}` : "";
  switch (action) {
    case "mute_hour":
      return `Mute${all} for an hour`;
    case "mute_day":
      return `Mute${all} for a day`;
    case "mute_week":
      return `Mute${all} for a week`;
    case "resolve":
      return issues > 1 ? `Resolve all ${count(issues)}` : "Resolve";
    case "pin_digest":
      return "Pin to digest only";
    case "pin_alert":
      return "Pin to always alert";
    case "pin_ignore":
      return "Pin as noise";
    case "ignore_pattern":
      return "Ignore this pattern";
    default:
      return action;
  }
}

// The page's own action an offered one is, so that the page can draw it as
// it draws its own; null for one it has no words for.
export function offerAction(action: string): ListAction | null {
  const minutes = MUTES[action];
  if (minutes !== undefined) {
    return { kind: "mute", minutes, label: muteLabels[action] ?? "" };
  }
  if (action === "resolve") return { kind: "resolve" };
  if (action === "ignore_pattern") return { kind: "ignore" };
  if (action.startsWith("pin_")) {
    const pin = action.slice(4);
    if (pin === "alert" || pin === "digest" || pin === "ignore") {
      return { kind: "pin", pin, label: pinLabels[pin] };
    }
  }
  return null;
}

const muteLabels: Record<string, string> = {
  mute_hour: "an hour",
  mute_day: "a day",
  mute_week: "a week",
};

const pinLabels: Record<Pin, string> = {
  alert: "Always alert",
  digest: "Digest only",
  ignore: "Noise",
};

// Takes an offer through the owner's own routes, as the page's buttons do,
// then records it with the turn. Answers the issues as the hub left them.
export async function takeOffer(
  turn: number,
  offer: Offer,
  text: string,
): Promise<IssueRow[]> {
  const rows: IssueRow[] = [];
  if (offer.kind === "fact") {
    await api("POST", "/api/facts", {
      text,
      source_id: offer.source_id,
      stream_id: offer.stream_id,
    });
  } else if (offer.issue_ids.length > 1) {
    rows.push(...(await takeOnMany(turn, offer.action, offer.issue_ids)));
  } else {
    for (const id of offer.issue_ids) {
      const issue = `/api/issues/${String(id)}`;
      const minutes = MUTES[offer.action];
      // Named on each, so that the issue's history says it came of a conversation.
      const from = { conversation_turn: turn };
      let row: IssueRow | null = null;
      if (minutes !== undefined) {
        row = await api("POST", `${issue}/mute`, {
          for_minutes: minutes,
          ...from,
        });
      } else if (offer.action === "resolve") {
        row = await api("POST", `${issue}/resolve`, from);
      } else if (offer.action === "ignore_pattern") {
        row = await api("POST", `${issue}/ignore`, from);
      } else if (offer.action.startsWith("pin_")) {
        row = await api("POST", `${issue}/pin`, {
          pin: offer.action.slice(4),
          ...from,
        });
      }
      if (row !== null) rows.push(row);
    }
  }
  await decideOffer(turn, "accepted");
  return rows;
}

type ManyResult =
  | { id: number; outcome: "done" | "skipped"; issue: IssueRow }
  | { id: number; outcome: "failed"; detail: string };

// An offer for several issues in one request, which names the turn so that
// each issue's history says it came of the conversation, as its own route
// would. A failure of any is the hub's sentence, and the offer is not taken.
async function takeOnMany(
  turn: number,
  action: string,
  ids: number[],
): Promise<IssueRow[]> {
  const minutes = MUTES[action];
  const body: Record<string, unknown> = { conversation_turn: turn };
  if (minutes !== undefined) {
    body.action = "mute";
    body.for_minutes = minutes;
  } else if (action === "resolve") {
    body.action = "resolve";
  } else if (action === "ignore_pattern") {
    body.action = "ignore";
  } else if (action.startsWith("pin_")) {
    body.action = "pin";
    body.pin = action.slice(4);
  } else {
    return [];
  }
  const { results } = await api<{ results: ManyResult[] }>(
    "POST",
    "/api/issues/actions",
    { action: body.action, ids, ...body },
  );
  const failed = results.find(
    (result): result is Extract<ManyResult, { outcome: "failed" }> =>
      result.outcome === "failed",
  );
  if (failed !== undefined) throw new ApiError(409, failed.detail);
  return results.flatMap((result) =>
    result.outcome === "failed" ? [] : [result.issue],
  );
}

export function decideOffer(
  turn: number,
  state: "accepted" | "declined",
): Promise<unknown> {
  return api("POST", `/api/conversations/turns/${String(turn)}/decide`, {
    state,
  });
}

// The lines a context turn carries, after its first line of Panoptes's words.
export function contextLines(text: string): number {
  return Math.max(text.split("\n").length - 1, 0);
}
