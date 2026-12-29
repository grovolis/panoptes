import { ApiError } from "./api";
import { readKept } from "./kept";

// How long a settings save waits for the hub. Those after it wait their turn,
// so one that is never answered would hold them all.
const LIMIT_MS = 30_000;

// The hub said nothing in time, so what became of the request is not known.
export class NoAnswer extends ApiError {
  constructor(sentence: string) {
    super(0, sentence);
    this.name = "NoAnswer";
  }
}

// What a page with nothing to show says of a read that was not answered.
export const NO_ANSWER = "The hub did not answer.";
// What a page says when a read behind a change was not answered.
export const UNREAD =
  "The hub did not answer, so this page may be out of date.";
// The same, of a read that failed in any other way.
export const UNREADABLE =
  "This page could not be read again, so it may be out of date.";

// Gives up on a request the hub has not answered by the limit, with `sentence`
// for the owner. It does not count on the request to fail as it is aborted,
// since a body cut short reads as an empty one, which would pass for a yes.
export async function inTime<T>(
  ask: (signal: AbortSignal) => Promise<T>,
  sentence: string,
): Promise<T> {
  const controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  const late = new Promise<never>((_, reject) => {
    timer = setTimeout(() => {
      reject(new NoAnswer(sentence));
      controller.abort();
    }, LIMIT_MS);
  });
  try {
    return await Promise.race([ask(controller.signal), late]);
  } finally {
    clearTimeout(timer);
  }
}

// A page's read, made on its own when it has an end: shared with one that has
// none, it could not be ended, and would be joined again by the next try.
export function readWithin<T>(path: string, signal?: AbortSignal): Promise<T> {
  return readKept<T>(path, signal, { afresh: signal !== undefined });
}
