// Asking the hub to read every host now, from an issue's page, and saying
// what it found of that issue.

import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock } from "../format";
import { messageOf } from "../ui";
import type { IssueRow } from "./issue";

export interface Check {
  state: "waiting" | "seen" | "not_seen" | "not_read";
  ended_ms: number | null;
  // Every sighting so far.
  count: number;
}

export const ASK_EVERY_MS = 2_000;
// A pass over many hosts, with a model to ask, can take minutes.
export const WAIT_MS = 120_000;
export const STILL =
  "Panoptes is still reading your hosts. This page is read again once it has finished.";

// `before` is the count when the check was asked for, null where it could
// not be read.
export function checkWords(
  issue: Pick<IssueRow, "kind" | "stream" | "source">,
  found: Check,
  before: number | null,
  now: number,
): string {
  const at = `Checked at ${clock(found.ended_ms ?? now, now)}.`;
  const log = issue.kind === "log";
  if (found.state === "not_read") {
    const name = issue.stream?.name ?? issue.source.name;
    return `${at} ${name} could not be read in full, so this says nothing about the issue.`;
  }
  if (found.state === "not_seen") {
    // A pass asked for never counts a health check as clear.
    return log
      ? `${at} Not seen again.`
      : `${at} The problem was not found. Panoptes resolves the issue once its scheduled reads agree.`;
  }
  if (!log) return `${at} The problem is still there.`;
  const more = before === null ? 0 : found.count - before;
  if (more <= 0) return `${at} Seen again.`;
  // Lines logged since the read before, which may be older than a fix.
  return `${at} Seen ${String(more)} more ${more === 1 ? "time" : "times"} since the last read.`;
}

export function useCheck(
  issue: IssueRow | null,
  now: number,
  reload: () => Promise<void> | undefined,
): { checking: boolean; said: string | null; check: () => void } {
  const id = issue?.id ?? null;
  // Each kept with the issue it is about, so that nothing is said on another.
  const [asked, setAsked] = useState<number | null>(null);
  const [said, setSaid] = useState<{ id: number; words: string } | null>(null);
  const latest = useRef({ id, now, reload });
  latest.current = { id, now, reload };
  const running = useRef<AbortController | null>(null);

  // Leaving the issue stops the asking; the pass goes on by itself.
  useEffect(
    () => () => {
      running.current?.abort();
      running.current = null;
      setAsked(null);
      setSaid(null);
    },
    [id],
  );

  async function follow(about: IssueRow, signal: AbortSignal): Promise<string> {
    const path = `/api/issues/${String(about.id)}/check?since_ms=`;
    const read = (since: number) =>
      api<Check>("GET", `${path}${String(since)}`, undefined, signal);
    // The page's own count may be older than the last pass. Without one, the
    // words only say less.
    const before = await read(0).then(
      (found) => found.count,
      () => null,
    );
    signal.throwIfAborted();
    const { at_ms } = await api<{ at_ms: number }>(
      "POST",
      "/api/passes",
      undefined,
      signal,
    );
    for (let waited = 0; waited < WAIT_MS; waited += ASK_EVERY_MS) {
      await new Promise((done) => setTimeout(done, ASK_EVERY_MS));
      signal.throwIfAborted();
      // One read that fails is asked again.
      const found = await read(at_ms).catch(() => null);
      signal.throwIfAborted();
      if (found === null || found.state === "waiting") continue;
      await latest.current.reload();
      return checkWords(about, found, before, latest.current.now);
    }
    return STILL;
  }

  function check() {
    if (issue === null || running.current !== null) return;
    const about = issue;
    const mine = new AbortController();
    running.current = mine;
    setAsked(about.id);
    setSaid(null);
    void follow(about, mine.signal)
      .catch((caught: unknown) => messageOf(caught))
      .then((words) => {
        if (running.current !== mine) return;
        running.current = null;
        setAsked(null);
        setSaid({ id: about.id, words });
      });
  }

  return {
    checking: id !== null && asked === id,
    said: said !== null && said.id === id ? said.words : null,
    check,
  };
}
