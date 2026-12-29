import { api } from "./api";

// The last good answer of each read a page makes, so that a page opened again
// draws at once while it reads afresh. In memory only: answers hold names and
// log text, which no browser store may keep. Only reads that go through
// `readKept` come in, never an action's answer, and `api` empties it whenever
// the session ends or another one begins.
const answers = new Map<string, unknown>();
// When each answer was kept, so that a read ahead skips one that is fresh.
const keptAt = new Map<string, number>();
// Turned by each forgetting, so that a read begun in the session before
// cannot put its answer back.
let era = 0;
// Whether a session is open for reading ahead: the frame says so once it is
// drawn signed in, and no read ahead is made before or after.
let open = false;

// A read on its way, shared by every caller of the same address, so that a
// page opened while its read ahead is out waits for that one instead of
// sending its own. The hub answers one request at a time, so a second would
// only queue behind the first.
type Flight = {
  era: number;
  answer: Promise<unknown>;
  controller: AbortController;
  // Callers that may still give up, with a signal, and whether one that
  // never gives up is waiting too.
  waiting: number;
  held: boolean;
  // Begun before a change to what it reads, so that its answer may be old.
  overtaken: boolean;
};
const flights = new Map<string, Flight>();
// The latest read begun for each address: only its answer is kept, so that a
// read afresh is never overwritten by an older one landing after it.
const latest = new Map<string, Flight>();

// How long an answer counts as fresh for a read ahead.
export const FRESH_MS = 10_000;

// The caller names the type of the answer it kept, as it does with `api`.
// eslint-disable-next-line @typescript-eslint/no-unnecessary-type-parameters
export function kept<T>(key: string): T | undefined {
  return answers.get(key) as T | undefined;
}

// When the answer under `key` was kept, if one is.
export function keptWhen(key: string): number | undefined {
  return keptAt.get(key);
}

// Which session's reads are being kept: an answer read under an earlier mark
// is not kept.
export function keptMark(): number {
  return era;
}

export function keep(key: string, answer: unknown, mark: number = era): void {
  if (mark !== era) return;
  answers.set(key, answer);
  keptAt.set(key, Date.now());
}

// The owner changed what these addresses read: their answers are let go, and
// a read of one still on its way is made again when it lands.
export function written(...paths: string[]): void {
  for (const path of paths) {
    answers.delete(path);
    keptAt.delete(path);
    const flight = latest.get(path);
    if (flight !== undefined) flight.overtaken = true;
    flights.delete(path);
    latest.delete(path);
  }
}

export function forgetKept(): void {
  answers.clear();
  keptAt.clear();
  era += 1;
  // A read of the session before is no longer one to join, and one that only
  // reads ahead is no longer wanted at all.
  for (const flight of flights.values()) {
    if (flight.waiting === 0 && !flight.held) flight.controller.abort();
  }
  flights.clear();
  latest.clear();
}

// Whether reads ahead may be made: only while the frame is drawn signed in.
export function readAhead(on: boolean): void {
  open = on;
}

export function readingAhead(): boolean {
  return open;
}

function fly(
  path: string,
  read: (signal: AbortSignal) => Promise<unknown> = (signal) =>
    api<unknown>("GET", path, undefined, signal),
  afresh = false,
): Flight {
  const had = flights.get(path);
  if (!afresh && had !== undefined && had.era === era) return had;
  const began = era;
  const controller = new AbortController();
  const flight: Flight = {
    era: began,
    controller,
    waiting: 0,
    held: false,
    overtaken: false,
    answer: Promise.resolve(),
  };
  latest.set(path, flight);
  flight.answer = read(controller.signal).then((body) => {
    if (flight.overtaken && began === era) {
      const again = fly(path, read);
      again.held = true;
      return again.answer;
    }
    if (latest.get(path) === flight) keep(path, body, began);
    return body;
  });
  const landed = () => {
    if (flights.get(path) === flight) flights.delete(path);
    if (latest.get(path) === flight) latest.delete(path);
  };
  flight.answer.then(landed, landed);
  flights.set(path, flight);
  return flight;
}

function aborted(): DOMException {
  return new DOMException("The request was aborted.", "AbortError");
}

// A GET of the hub's whose answer is kept by its address; a failure keeps the
// answer before it. A caller that gives up stops waiting at once, and the
// read itself stops when no one is left waiting for it. `afresh` joins no
// read already on its way, as after the owner changed what it reads.
export function readKept<T>(
  path: string,
  signal?: AbortSignal,
  options: { afresh?: boolean } = {},
): Promise<T> {
  if (signal?.aborted === true) return Promise.reject(aborted());
  const flight = fly(path, undefined, options.afresh === true);
  if (signal === undefined) {
    flight.held = true;
    return flight.answer as Promise<T>;
  }
  flight.waiting += 1;
  return new Promise<T>((resolve, reject) => {
    let done = false;
    const leave = () => {
      if (done) return;
      done = true;
      flight.waiting -= 1;
      reject(aborted());
      if (flight.waiting === 0 && !flight.held) {
        if (flights.get(path) === flight) flights.delete(path);
        flight.controller.abort();
      }
    };
    signal.addEventListener("abort", leave, { once: true });
    flight.answer.then(
      (body) => {
        if (done) return;
        done = true;
        flight.waiting -= 1;
        signal.removeEventListener("abort", leave);
        resolve(body as T);
      },
      (failed: unknown) => {
        if (done) return;
        done = true;
        flight.waiting -= 1;
        signal.removeEventListener("abort", leave);
        reject(failed instanceof Error ? failed : new Error(String(failed)));
      },
    );
  });
}

// Reads `path` ahead of a page that will want it, so that the page draws its
// answer at once. Made only while signed in, never twice at once, and not at
// all for an answer kept in the last few seconds; a failure says nothing,
// since the page reads for itself. Settles when the read has, either way.
export function prefetch(path: string): Promise<void> {
  return readAheadAs(path);
}

// A read ahead whose answer a page keeps under its own key, made by `read`,
// as a page does that draws from several of the hub's answers at once.
export function readAheadAs(
  path: string,
  read?: (signal: AbortSignal) => Promise<unknown>,
): Promise<void> {
  if (!open) return Promise.resolve();
  const flying = flights.get(path);
  if (flying !== undefined && flying.era === era) {
    return flying.answer.then(
      () => undefined,
      () => undefined,
    );
  }
  const at = keptAt.get(path);
  if (at !== undefined && Date.now() - at < FRESH_MS) return Promise.resolve();
  return fly(path, read).answer.then(
    () => undefined,
    () => undefined,
  );
}
