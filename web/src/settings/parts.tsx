import type { ComponentChildren } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { Button, ErrorAlert, messageOf } from "../ui";
import { NO_ANSWER } from "../limit";
import { useReadAfterChanges } from "../unsaved";

// A part of a settings page: a panel with its heading, and with what the heading
// carries at its right: a state, or what a chart's figures are in.
export function Section(props: {
  title: string;
  aside?: ComponentChildren;
  children: ComponentChildren;
}) {
  const id = useId();
  return (
    <section class="panel set-section" aria-labelledby={id}>
      <header>
        <h2 id={id}>{props.title}</h2>
        {props.aside !== undefined && (
          <div class="set-aside">{props.aside}</div>
        )}
      </header>
      {props.children}
    </section>
  );
}

// What a page shows before the hub has answered, and when it could not: the
// sentence that it is reading, or the hub's own with a way to ask again.
export function Waiting(props: {
  words: string;
  error: string | null;
  onRetry: () => void;
}) {
  if (props.error === null) {
    return (
      <p role="status" class="set-note">
        {props.words}
      </p>
    );
  }
  return (
    <div class="set-failed">
      <ErrorAlert message={props.error} />
      <Button onClick={props.onRetry}>Try again</Button>
    </div>
  );
}

// A page's first read: made on arrival, and again when Try again asks. A
// slower answer to an earlier try never replaces a later one's. What this
// session last read, `had`, is drawn before the first paint while the read
// is made, and an answer the same as it is not taken again. A page opened
// while changes are still waiting reads once more when they are made.
export function useRead<T>(
  // Given a signal only where the read must have an end.
  read: (signal?: AbortSignal) => Promise<T>,
  take: (found: T) => void,
  had?: () => T | undefined,
): { error: string | null; again: () => void } {
  const [error, setError] = useState<string | null>(null);
  const [tries, setTries] = useState(0);
  const drawn = useRef<string | null>(null);
  const asked = useRef(0);
  const answered = useRef(0);
  const [, redraw] = useState(0);
  const shown = useRef(false);
  function show(found: T) {
    shown.current = true;
    take(found);
  }
  useLayoutEffect(() => {
    const found = had?.();
    if (found === undefined) return;
    drawn.current = JSON.stringify(found);
    show(found);
  }, []);
  function ask(signal?: AbortSignal): Promise<void> {
    const mine = ++asked.current;
    setError(null);
    return read(signal).then(
      (found) => {
        // One asked for since may have failed, and this is then the newest.
        if (mine < answered.current) return;
        answered.current = mine;
        setError(null);
        const same = drawn.current === JSON.stringify(found);
        drawn.current = null;
        if (!same) show(found);
        // What the page could not tell it now can, though nothing changed.
        else redraw((n) => n + 1);
      },
      (failed: unknown) => {
        if (mine !== asked.current) return;
        setError(signal?.aborted === true ? NO_ANSWER : messageOf(failed));
        // For what is waiting on this read to know that it failed.
        if (signal !== undefined) throw failed;
      },
    );
  }
  useEffect(() => {
    void ask();
    return () => {
      asked.current += 1;
      answered.current = asked.current;
    };
  }, [tries]);
  useReadAfterChanges(ask, () => shown.current);
  return {
    error,
    again: () => {
      setTries((n) => n + 1);
    },
  };
}

// A fact about a row, such as its kind: a few quiet words, with no mark.
export function Tag(props: { children: string }) {
  return <span class="set-tag">{props.children}</span>;
}

// A table that scrolls sideways within itself on a narrow screen, where the
// keyboard must be able to reach it to scroll it.
export function Scroll(props: { label: string; children: ComponentChildren }) {
  return (
    <div class="set-scroll" role="region" aria-label={props.label} tabIndex={0}>
      {props.children}
    </div>
  );
}

// A figure drawn beside itself as a small bar, against the largest of its
// column. The figure says it, so the bar is hidden from a screen reader.
export function MiniBar(props: { value: number; most: number }) {
  const share =
    props.most > 0 ? Math.min(1, Math.max(0, props.value / props.most)) : 0;
  return (
    <span class="set-bar" aria-hidden="true">
      <i style={{ width: `${String(Math.round(share * 100))}%` }} />
    </span>
  );
}
