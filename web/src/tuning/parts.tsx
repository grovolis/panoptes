import type { ComponentChildren, Ref } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { midnight } from "../format";
import { Button, Chip, ErrorAlert, Held } from "../ui";

export type Named = { id: number; name: string };

// A part's name and what it is for, on the ground over the part's panel, with
// what adds to the part or chooses its period at the right.
export function Head(props: {
  title: string;
  note?: ComponentChildren;
  // A count that belongs beside the name.
  count?: string | undefined;
  children?: ComponentChildren;
}) {
  return (
    <div class="tu-head">
      <div>
        <div class="tu-name">
          <h2>{props.title}</h2>
          {props.count !== undefined && <Chip>{props.count}</Chip>}
        </div>
        {props.note !== undefined && <p>{props.note}</p>}
      </div>
      {props.children}
    </div>
  );
}

// What a part lists, whether it is being read, could not be, is empty or is
// there: always in the one panel, so that nothing around it changes.
export function Panel(props: { children: ComponentChildren }) {
  return <div class="panel tu-panel">{props.children}</div>;
}

// A tab's list before its first answer: rows held at about a list's height.
export function Reading(props: { children: string }) {
  return <Held words={props.children} count={4} shape="row" class="tu-held" />;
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
  // One of a row's, which is lower than a form's or a card's.
  small?: boolean;
  busy?: boolean;
  expanded?: boolean;
  onClick: () => void;
  at?: (el: HTMLButtonElement | null) => void;
}) {
  return (
    <button
      ref={props.at}
      type="button"
      class={`btn${props.primary === true ? " primary" : ""}${props.small === true ? " sm" : ""}`}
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
      class="inset tu-confirm"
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

// A table, named for what it lists. Where it is wider than the page it
// scrolls sideways within its own box, which the keyboard must then be able
// to reach; where it fits, the box is no stop of its own.
export function Table(props: {
  label: string;
  class?: string;
  children: ComponentChildren;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [wide, setWide] = useState(false);
  useEffect(() => {
    const el = box.current;
    if (el === null) return;
    const measure = () => {
      setWide(el.scrollWidth > el.clientWidth);
    };
    measure();
    // Not every browser the tests stand in for watches sizes.
    if (typeof ResizeObserver !== "function") return;
    const watch = new ResizeObserver(measure);
    watch.observe(el);
    return () => {
      watch.disconnect();
    };
  }, []);
  return (
    <div
      ref={box}
      class="tu-scroll"
      {...(wide
        ? { role: "region", "aria-label": `${props.label} table`, tabIndex: 0 }
        : {})}
    >
      <table
        class={
          props.class === undefined ? "tu-table" : `tu-table ${props.class}`
        }
        aria-label={props.label}
      >
        {props.children}
      </table>
    </div>
  );
}

export function originWords(origin: string | null): string {
  if (origin === "trial") return "Panoptes, on trial";
  return origin === "suggestion" ? "A suggestion you accepted" : "You";
}

// A stream is named with its host, since two hosts may each have one of the
// same name.
export function on(stream: string, host: string | null): string {
  return host === null || host === "" ? stream : `${stream} on ${host}`;
}

const DAY = 86_400_000;

// How long ago by the calendar, as a day is spoken of: "today", "yesterday",
// "31 days ago". Rounded, since a day the clocks change is not 24 hours.
export function daysAgo(ms: number, now: number): string {
  const days = Math.round((midnight(now) - midnight(ms)) / DAY);
  if (days <= 0) return "today";
  return days === 1 ? "yesterday" : `${String(days)} days ago`;
}
