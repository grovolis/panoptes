import { api } from "../api";
import { kept, keptMark, written } from "../kept";
import { inTime, NoAnswer } from "../limit";
import { unanswered } from "../unsaved";
import {
  HEARTBEAT,
  MODEL,
  NOTIFICATIONS,
  PIPELINE,
  PREVIEW,
  SPEND,
  VOLUME,
} from "./paths";

// The reads whose answers a change under each address makes old: a setting is
// told by more pages than the one that changes it.
const MADE_OLD: [string, string[]][] = [
  [MODEL, [MODEL, SPEND, PREVIEW, NOTIFICATIONS]],
  [PIPELINE, [PIPELINE, VOLUME, PREVIEW]],
  [VOLUME, [PIPELINE, VOLUME, PREVIEW]],
  [NOTIFICATIONS, [NOTIFICATIONS]],
  [HEARTBEAT, [HEARTBEAT]],
];

function madeOld(changed: string): string[] {
  return MADE_OLD.filter(([under]) => changed.startsWith(under)).flatMap(
    ([, reads]) => reads,
  );
}

// By read, the settings in it that a change with no answer was to set: until
// the read is answered again, what the hub has of them is not known.
let doubts: { session: number; of: Map<string, Set<string>> } = {
  session: -1,
  of: new Map(),
};

// The settings of a read, by the hub's names, that a page cannot tell. A
// change lets go of what was kept, so an answer kept since came after it.
export function doubtsOf(read: string): Set<string> {
  if (doubts.session !== keptMark()) {
    doubts = { session: keptMark(), of: new Map() };
  }
  if (kept(read) !== undefined) doubts.of.delete(read);
  return doubts.of.get(read) ?? new Set();
}

// The changes on their way, each the reads it makes old and the settings in it.
const sending = new Set<{ reads: string[]; names: string[] }>();

// What a form compares its fields by: beside what is in doubt, what is being
// changed, since a value typed back meanwhile is not what the hub will have.
export function unsettledIn(read: string): Set<string> {
  const names = new Set(doubtsOf(read));
  for (const one of sending) {
    if (one.reads.includes(read)) for (const name of one.names) names.add(name);
  }
  return names;
}

function namesIn(body: unknown): string[] {
  return Object.keys(body ?? {});
}

// `known` tells whether the hub said what became of the change.
function letGo(changed: string, body: unknown, known: boolean) {
  const names = namesIn(body);
  for (const read of madeOld(changed)) {
    const doubted = new Set(doubtsOf(read));
    for (const name of names) {
      if (known) doubted.delete(name);
      else doubted.add(name);
    }
    doubts.of.set(read, doubted);
    written(read);
  }
}

// Changes a setting. What was kept of it goes once the hub has taken the
// change, so that a page opened again starts from the truth.
export async function change<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const answer = await api<T>(method, path, body, signal);
  letGo(path, body, true);
  return answer;
}

// What a form says of a change the hub never answered.
export const UNANSWERED =
  "The hub did not answer, so the change may not be saved. Try again.";

// A form's error, until the hub is found to have what it was about after all.
export function unlessSaved(
  error: string | null,
  unsaved: boolean,
): string | null {
  return error === UNANSWERED && !unsaved ? null : error;
}

// The same, for a change that takes its turn among the others, which one the
// hub never answers must not hold up.
export async function changeInTime<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  sentence: string = UNANSWERED,
): Promise<T> {
  const sent = { reads: madeOld(path), names: namesIn(body) };
  sending.add(sent);
  try {
    return await inTime(
      (signal) => change<T>(method, path, body, signal),
      sentence,
    );
  } catch (failed) {
    if (failed instanceof NoAnswer) {
      // The hub may have taken it all the same.
      letGo(path, body, false);
      unanswered();
    }
    throw failed;
  } finally {
    sending.delete(sent);
  }
}
