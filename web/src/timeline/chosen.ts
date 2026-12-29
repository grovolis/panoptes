import type { RefObject } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { firstChosen, type Mark } from "./lanes-model";
import { eventFor, keyOf, markFor } from "./link";
import type { Choice, TimelineEvent } from "./model";

// jsdom has no layout, and so nothing to scroll.
function intoView(element: Element) {
  if (typeof element.scrollIntoView === "function")
    element.scrollIntoView({ block: "nearest" });
}

// What is chosen, in the list or on the lanes, and what choosing it does once:
// it is brought to where it is drawn, and into view. A redraw is no choice, so
// each is remembered as done.
export function useChosen(props: {
  choice: Choice;
  events: TimelineEvent[];
  listed: boolean;
  marks: Mark[];
  // Whether each read has answered what is asked of it now.
  listFresh: boolean;
  lanesFresh: boolean;
  // Whether the lanes draw the window that is asked for.
  drawn: boolean;
  page: RefObject<HTMLDivElement | null>;
  onPlace: (mark: Mark) => void;
}) {
  const { choice, events, marks, page } = props;
  // An event rather than a mark, since the marks are other ones once the
  // window moves. Undefined until the owner chooses or closes something, while
  // the page opens on what needs them.
  const [picked, setPicked] = useState<TimelineEvent | null | undefined>();
  const [from, setFrom] = useState<"list" | "lanes">("lanes");

  // With nothing in the list the page opens on nothing.
  const event =
    picked === undefined
      ? props.listed
        ? (firstChosen(marks)?.event ?? null)
        : null
      : picked;
  const mark = event === null ? null : markFor(event, marks);
  const key = event === null ? null : keyOf(event);
  const own = events.findIndex((e) => keyOf(e) === key);
  const row = own !== -1 ? own : mark === null ? null : eventFor(mark, events);
  const pickedKey = picked === undefined || picked === null ? null : key;

  // What the list is asked for changed, and may have left the choice behind,
  // which is known once both reads have answered.
  const asked = [choice.range, choice.kind, choice.host, choice.service].join();
  const kept = useRef(asked);
  useEffect(() => {
    if (kept.current === asked || !props.listFresh || !props.lanesFresh) return;
    kept.current = asked;
    if (pickedKey !== null && row === null && mark === null) setPicked(null);
  });

  const done = useRef<{ key: string | null; placed: boolean; seen: boolean }>({
    key: null,
    placed: false,
    seen: false,
  });
  useEffect(() => {
    if (done.current.key !== pickedKey) {
      done.current = { key: pickedKey, placed: false, seen: false };
      const line = page.current?.querySelector(
        '.tl-event[aria-current="true"]',
      );
      if (pickedKey !== null && line) intoView(line);
    }
    if (pickedKey === null || mark === null || !props.drawn) return;
    if (!done.current.placed) {
      done.current.placed = true;
      props.onPlace(mark);
    }
    if (done.current.seen) return;
    const bar = page.current?.querySelector('.tl-mark[aria-pressed="true"]');
    // A mark on a service's lane is drawn once its host has opened to it.
    if (!bar) return;
    done.current.seen = true;
    intoView(bar);
  });

  return {
    event,
    key,
    mark,
    row,
    from,
    choose: (chosen: TimelineEvent, by: "list" | "lanes") => {
      setPicked(chosen);
      setFrom(by);
    },
    drop: () => {
      setPicked(null);
    },
  };
}
