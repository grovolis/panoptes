import { api } from "./api";

// The last good answer of each read a page makes, so that a page opened again
// draws at once while it reads afresh. In memory only: answers hold names and
// log text, which no browser store may keep. Only reads that go through
// `readKept` come in, never an action's answer, and `api` empties it whenever
// the session ends or another one begins.
const answers = new Map<string, unknown>();
// Turned by each forgetting, so that a read begun in the session before
// cannot put its answer back.
let era = 0;

// The caller names the type of the answer it kept, as it does with `api`.
// eslint-disable-next-line @typescript-eslint/no-unnecessary-type-parameters
export function kept<T>(key: string): T | undefined {
  return answers.get(key) as T | undefined;
}

// Which session's reads are being kept: an answer read under an earlier mark
// is not kept.
export function keptMark(): number {
  return era;
}

export function keep(key: string, answer: unknown, mark: number = era): void {
  if (mark === era) answers.set(key, answer);
}

export function forgetKept(): void {
  answers.clear();
  era += 1;
}

// A GET of the hub's whose answer is kept by its address; a failure keeps the
// answer before it.
export async function readKept<T>(
  path: string,
  signal?: AbortSignal,
): Promise<T> {
  const began = era;
  const body = await api<T>("GET", path, undefined, signal);
  keep(path, body, began);
  return body;
}
