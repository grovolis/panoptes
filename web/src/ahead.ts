import { prefetch, readingAhead } from "./kept";

// Reading a page ahead of the click that opens it, so that its first visit
// draws as fast as a revisit: the page draws what is kept and reads afresh.

// One of a page's first reads: an address, the page's own read ahead for one
// that keeps what it draws from several answers under a key of its own, or
// reads that only the page's code can name, which loading it gives.
export type Ahead =
  string | (() => Promise<void>) | { from: () => Promise<Ahead[]> };

// How long a pointer rests on a link before its page is read, so that a sweep
// across a list does not read every row it crosses.
export const HOVER_MS = 60;

// The pages the warm-up reads after sign-in, in the order the owner most
// often opens them.
export const WARMED = ["/", "/issues", "/hosts", "/logs", "/tuning"];

// Which reads each page makes first, by its address. The table is declared
// beside the router (`first-reads.ts`) and given here when the app starts,
// so that this module, which every link uses, imports no page.
let readsOf: (href: string) => Ahead[] = () => [];

export function firstReads(table: (href: string) => Ahead[]): void {
  readsOf = table;
}

// Each page's code, built apart from the frame, by its address; given when
// the app starts, as the reads are.
let codeOf: (href: string) => (() => Promise<unknown>) | null = () => null;

export function pageCode(
  table: (href: string) => (() => Promise<unknown>) | null,
): void {
  codeOf = table;
}

// A page read ahead loads its code as well, so that the click that opens it
// waits on neither.
function aheadOf(href: string): Ahead[] {
  const load = codeOf(href);
  const code: Ahead[] =
    load === null ? [] : [() => load().then(() => undefined)];
  return [...code, ...readsOf(href)];
}

function read(ahead: Ahead): Promise<void> {
  if (!readingAhead()) return Promise.resolve();
  if (typeof ahead === "string") return prefetch(ahead);
  if (typeof ahead === "function") return ahead().catch(() => undefined);
  return ahead.from().then(
    (reads) => Promise.all(reads.map(read)).then(() => undefined),
    () => undefined,
  );
}

// The reads of a page at once, as the page itself would make them.
export function readPageAhead(href: string): void {
  if (!readingAhead()) return;
  for (const ahead of aheadOf(href)) void read(ahead);
}

// One pointer rests on one link at a time, so one wait is enough.
let resting: { href: string; timer: number } | null = null;

function settle(): void {
  if (resting !== null) window.clearTimeout(resting.timer);
  resting = null;
}

// What a link or a row that opens a page or a pane listens with. A mouse
// that rests on it reads the page after a moment, and leaving first reads
// nothing; a finger reads as it goes down, a little before its click; the
// keyboard reads as it arrives.
export function aheadOn(href: string) {
  return {
    onPointerEnter: (event: PointerEvent) => {
      if (event.pointerType !== "mouse") return;
      settle();
      const timer = window.setTimeout(() => {
        resting = null;
        readPageAhead(href);
      }, HOVER_MS);
      resting = { href, timer };
    },
    onPointerLeave: () => {
      if (resting?.href === href) settle();
    },
    onPointerDown: (event: PointerEvent) => {
      if (event.pointerType !== "mouse") readPageAhead(href);
    },
    onFocus: () => {
      readPageAhead(href);
    },
  };
}

function idle(then: () => void): void {
  if (typeof window.requestIdleCallback === "function") {
    window.requestIdleCallback(then, { timeout: 2_000 });
  } else {
    window.setTimeout(then, 50);
  }
}

// The warm-up under way, which a newer one or a sign-out stops.
let warming: { stopped: boolean } | null = null;

export function stopWarming(): void {
  if (warming !== null) warming.stopped = true;
  warming = null;
}

// Reads the first reads of the main pages while the browser is idle, one
// read at a time, since the hub answers one request at a time and the owner's
// own clicks must not wait behind a queue of reads ahead. Begun again after
// each of the hub's passes; a hidden tab reads nothing.
export function warmUp(): void {
  stopWarming();
  const turn = { stopped: false };
  warming = turn;
  const queue = WARMED.flatMap((href) => aheadOf(href));
  const next = () => {
    if (turn.stopped || !readingAhead()) return;
    if (document.visibilityState === "hidden") {
      stopWarming();
      return;
    }
    const ahead = queue.shift();
    if (ahead === undefined) {
      if (warming === turn) warming = null;
      return;
    }
    // Reads that the page's code names join the front of the queue, to be
    // read one at a time as the rest are.
    const done =
      typeof ahead === "object"
        ? ahead.from().then(
            (reads) => {
              queue.unshift(...reads);
            },
            () => undefined,
          )
        : read(ahead);
    void done.then(() => {
      idle(next);
    });
  };
  idle(next);
}

// What a table row that opens a page or a pane listens with: its link reads
// as it is focused, so the row needs only the pointer's part.
export function rowAhead(href: string) {
  const { onPointerEnter, onPointerLeave, onPointerDown } = aheadOn(href);
  return { onPointerEnter, onPointerLeave, onPointerDown };
}
