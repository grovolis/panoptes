import type { ComponentChildren, Ref } from "preact";
import { useEffect, useId, useRef } from "preact/hooks";

import { Button, ErrorAlert } from "../ui";

export type Named = { id: number; name: string };

export function Reading(props: { children: string }) {
  return (
    <p class="tu-note" role="status">
      {props.children}
    </p>
  );
}

export function Failed(props: { message: string; onRetry: () => void }) {
  return (
    <div class="tu-failed">
      <ErrorAlert message={props.message} />
      <Button onClick={props.onRetry}>Try again</Button>
    </div>
  );
}

// What a tab says when it has nothing: a few words that name the state and a
// sentence that says what would put something here. It takes the focus when
// the last row has just been removed.
export function Empty(props: {
  title: string;
  children: ComponentChildren;
  at?: Ref<HTMLParagraphElement>;
}) {
  return (
    <p class="tu-empty" tabIndex={-1} ref={props.at}>
      <b>{props.title}</b>
      <span>{props.children}</span>
    </p>
  );
}

// A button of a row. It is named for its row, takes the focus when the row
// before it has gone, and while the page is busy it stays in the tab order
// and does nothing.
export function Act(props: {
  children: string;
  label?: string;
  primary?: boolean;
  busy?: boolean;
  expanded?: boolean;
  onClick: () => void;
  at?: (el: HTMLButtonElement | null) => void;
}) {
  return (
    <button
      ref={props.at}
      type="button"
      class={props.primary === true ? "btn primary" : "btn"}
      aria-label={props.label}
      aria-disabled={props.busy === true ? "true" : undefined}
      aria-expanded={
        props.expanded === undefined
          ? undefined
          : props.expanded
            ? "true"
            : "false"
      }
      onClick={() => {
        if (props.busy !== true) props.onClick();
      }}
    >
      {props.children}
    </button>
  );
}

// A question under the row it is about. Its heading takes the focus, and
// Escape takes the question back.
export function Confirm(props: {
  title: string;
  children: string;
  action: string;
  busy: boolean;
  error: string | null;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      class="tu-confirm"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <h3 id={id} ref={heading} tabIndex={-1}>
        {props.title}
      </h3>
      <p>{props.children}</p>
      <ErrorAlert message={props.error} />
      <div class="tu-acts">
        <Button primary disabled={props.busy} onClick={props.onConfirm}>
          {props.action}
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

// A table that scrolls sideways within itself on a narrow screen, where the
// keyboard must be able to reach it to scroll.
export function Scroll(props: { label: string; children: ComponentChildren }) {
  return (
    <div class="tu-scroll" role="region" aria-label={props.label} tabIndex={0}>
      {props.children}
    </div>
  );
}

export function originWords(origin: string | null): string {
  return origin === "suggestion" ? "A suggestion you accepted" : "You";
}

// A stream is named with its host, since two hosts may each have one of the
// same name.
export function on(stream: string, host: string | null): string {
  return host === null || host === "" ? stream : `${stream} on ${host}`;
}

const DAY = 86_400_000;

// How long ago, in whole days: "today", "yesterday", "31 days ago".
export function daysAgo(ms: number, now: number): string {
  const days = Math.floor((now - ms) / DAY);
  if (days <= 0) return "today";
  return days === 1 ? "yesterday" : `${String(days)} days ago`;
}
