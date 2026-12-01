import { type ComponentChildren, Fragment } from "preact";
import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { count, dayAt } from "../format";
import { Link } from "../router";
import { usePhone } from "./phone";
import type { Bucket } from "./todo";

export type SinceCounts = { needs: number; new: number; stopped: number };

export type Jump = { bucket: Bucket; n: number; words: string };

function two(n: number): string {
  return String(n).padStart(2, "0");
}

// "today at 09:10", "yesterday at 18:04", or "on 17 November at 09:12".
function whenLooked(ms: number, now: number): string {
  const at = new Date(ms);
  const time = `${two(at.getHours())}:${two(at.getMinutes())}`;
  const today = new Date(now);
  if (at.toDateString() === today.toDateString()) return `today at ${time}`;
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (at.toDateString() === yesterday.toDateString()) {
    return `yesterday at ${time}`;
  }
  return `on ${dayAt(ms, now)}`;
}

function joined(parts: string[]): string {
  if (parts.length <= 1) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1] ?? ""}`;
}

export function sinceSentence(
  counts: SinceCounts,
  sinceMs: number,
  now: number,
): string {
  const parts = [
    counts.needs > 0
      ? `${count(counts.needs)} ${counts.needs === 1 ? "needs" : "need"} you`
      : "",
    counts.new > 0
      ? `${count(counts.new)} ${counts.new === 1 ? "is" : "are"} new`
      : "",
    counts.stopped > 0
      ? `${count(counts.stopped)} ${counts.stopped === 1 ? "has" : "have"} stopped`
      : "",
  ].filter((p) => p !== "");
  const changed = parts.length === 0 ? "nothing changed" : joined(parts);
  return `Since you last looked, ${whenLooked(sinceMs, now)}: ${changed}.`;
}

// Tells the hub the owner is looking, on arrival and whenever the tab is
// shown or focused again, so that "since" follows the hub's rule for a visit.
// `answered` turns true once the first look has been answered or has failed.
// How long the list's first read waits for the look to be recorded. A busy
// hub can take seconds to write it; the rows are read again once it lands.
export const LOOK_WAIT_MS = 1000;

export function useLook(): { since: number | null; answered: boolean } {
  const [state, setState] = useState<{
    since: number | null;
    answered: boolean;
  }>({ since: null, answered: false });
  useEffect(() => {
    // The window and document subscribed to, since the globals may be gone
    // by the time the cleanup runs.
    const win = window;
    const doc = document;
    let alive = true;
    let busy = false;
    async function look() {
      // A focus and a tab shown arrive together; one look answers both.
      if (busy) return;
      busy = true;
      try {
        const body = await api<{ since_ms: number | null }>(
          "POST",
          "/api/issues/looked",
        );
        if (alive) setState({ since: body.since_ms, answered: true });
      } catch {
        // Without an answer the line stays as it was.
        if (alive) setState((s) => (s.answered ? s : { ...s, answered: true }));
      } finally {
        busy = false;
      }
    }
    function again() {
      if (!doc.hidden) void look();
    }
    void look();
    const waited = win.setTimeout(() => {
      if (alive) setState((s) => (s.answered ? s : { ...s, answered: true }));
    }, LOOK_WAIT_MS);
    win.addEventListener("focus", again);
    doc.addEventListener("visibilitychange", again);
    return () => {
      alive = false;
      win.clearTimeout(waited);
      win.removeEventListener("focus", again);
      doc.removeEventListener("visibilitychange", again);
    };
  }, []);
  return state;
}

export function groupAnchor(bucket: Bucket): string {
  return `issues-${bucket}`;
}

function Jumps(props: { jumps: Jump[]; phone: boolean }) {
  return (
    <div class="ihead-jumps">
      {props.jumps.map((jump, i) => (
        <Fragment key={jump.bucket}>
          {/* Apart when read as text; the gap lays them out. */}
          {props.phone && i > 0 && " "}
          <a
            href={`#${groupAnchor(jump.bucket)}`}
            onClick={(event) => {
              // Kept out of the address, which holds the filters, even when
              // the group is not drawn yet because a read is being made.
              event.preventDefault();
              // Focus brings the heading into view.
              document
                .getElementById(groupAnchor(jump.bucket))
                ?.querySelector<HTMLElement>("h2")
                ?.focus();
            }}
          >
            <b>{count(jump.n)}</b>
            {/* On a phone the count's margin sets the words apart, and the
                space is kept for a screen reader alone. */}
            {props.phone ? <span class="sr"> </span> : " "}
            {jump.words}
          </a>
        </Fragment>
      ))}
    </div>
  );
}

// The page's head: the verdict, the groups as jump links, what changed since
// the last look, and the search at the right; on a phone the search goes on a
// line of its own under the head.
export function IssuesHead(props: {
  verdict: string;
  needs: boolean;
  jumps: Jump[];
  since: string | null;
  // A line under the title where no jump links are shown, as on the lists
  // not grouped by what to do.
  meta?: string;
  // Quiet lines under the since line, such as the maintenance of the last day.
  notes?: ComponentChildren;
  children: ComponentChildren;
}) {
  const phone = usePhone();
  const lines = (
    <>
      <h1>
        {props.needs && <span class="ihead-dot" aria-hidden="true" />}
        <span>{props.verdict}</span>
      </h1>
      {props.jumps.length > 0 && <Jumps jumps={props.jumps} phone={phone} />}
      {props.meta !== undefined && <p class="ihead-since">{props.meta}</p>}
      {props.since !== null && <p class="ihead-since">{props.since}</p>}
      {props.notes}
    </>
  );
  if (phone) {
    return (
      <>
        <div class="ihead">{lines}</div>
        <div class="ifind">{props.children}</div>
      </>
    );
  }
  return (
    <div class="ihead">
      <div class="ihead-main">{lines}</div>
      {props.children}
    </div>
  );
}

// Below 720 px the filter sentence and the type chips sit behind this
// button beside the search.
export function FiltersToggle(props: {
  open: boolean;
  controls: string;
  onToggle: () => void;
}) {
  const phone = usePhone();
  if (!phone) return null;
  return (
    <button
      type="button"
      class="filters-toggle"
      aria-expanded={props.open ? "true" : "false"}
      // Only what is on the page can be named as what it shows.
      aria-controls={props.open ? props.controls : undefined}
      onClick={props.onToggle}
    >
      Filters
    </button>
  );
}

export function SuggestBand(props: { n: number; href: string }) {
  const phone = usePhone();
  if (props.n <= 0) return null;
  const title =
    props.n === 1
      ? "1 suggestion is waiting."
      : `${count(props.n)} suggestions are waiting.`;
  // A phone has room for the title alone.
  if (phone) {
    return (
      <div class="surface suggest-band">
        <span class="suggest-band-title">{title}</span>
        <Link class="btn primary" href={props.href}>
          Review them
        </Link>
      </div>
    );
  }
  return (
    <div class="surface suggest-band">
      <p>
        <b>{title}</b>{" "}
        <span>
          Review takes them one at a time, and nothing is applied until you say
          so.
        </span>
      </p>
      <Link class="btn primary" href={props.href}>
        Review them
      </Link>
    </div>
  );
}

// Shows the stream and severity picks in the sentence, or hides them again
// while both are at their defaults; with either set it is not offered.
export function FilterAdder(props: {
  shown: boolean;
  set: boolean;
  onToggle: () => void;
}) {
  if (props.set) return null;
  return (
    <button
      type="button"
      class="add-filter"
      aria-expanded={props.shown ? "true" : "false"}
      onClick={props.onToggle}
    >
      {props.shown ? "Fewer filters" : "Add a filter"}
    </button>
  );
}
