import type { RefObject } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { firstChosen, type Mark } from "./lanes-model";
import { asRead, eventFor, keyOf, markFor } from "./link";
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
  // When the hub gave each read's answer, for which of the two is newer.
  listNow: number;
  lanesNow: number;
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
  const chosen =
    picked === undefined
      ? props.listed
        ? (firstChosen(marks)?.event ?? null)
        : null
      : picked;
  // Told as the newest read has it, and once it is out of both their sight, as
  // it was last seen.
  const seen = useRef<{ event: TimelineEvent; now: number } | null>(null);
  if (chosen === null) seen.current = null;
  else {
    const last = seen.current;
    const known =
      last !== null && keyOf(last.event) === keyOf(chosen)
        ? last
        : { event: chosen, now: 0 };
    seen.current =
      asRead(
        known.event,
        { events, now: props.listNow },
        { marks, now: props.lanesNow },
        known.now,
      ) ?? known;
  }
  const event = seen.current?.event ?? null;
  const mark = event === null ? null : markFor(event, marks);
  const key = event === null ? null : keyOf(event);
  const own = events.findIndex((e) => keyOf(e) === key);
  const row = own !== -1 ? own : mark === null ? null : eventFor(mark, events);
  const pickedKey = picked === undefined || picked === null ? null : key;

  // What the list is asked for changed, and may have left the choice behind,
  // which is known once both reads have answered.
  const asked = [choice.range, choice.kind, choice.host, choice.service].join();
  const kept = useRef(asked);
  // Until then it is not shown, unless one of them holds it already.
  const unsure = kept.current !== asked && row === null && mark === null;
  useEffect(() => {
    if (kept.current === asked || !props.listFresh || !props.lanesFresh) return;
    kept.current = asked;
    if (pickedKey !== null && row === null && mark === null) setPicked(null);
  });

  const done = useRef<{
    key: string | null;
    listed: boolean;
    placed: boolean;
    seen: boolean;
  }>({ key: null, listed: false, placed: false, seen: false });
  useEffect(() => {
    if (done.current.key !== pickedKey) {
      done.current = {
        key: pickedKey,
        listed: false,
        placed: false,
        seen: false,
      };
    }
    if (pickedKey !== null && !done.current.listed) {
      // The list may be read after the lanes, or be folded away.
      const line = page.current?.querySelector(
        '.tl-event[aria-current="true"]',
      );
      if (line) {
        done.current.listed = true;
        intoView(line);
      }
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
    event: unsure ? null : event,
    key,
    mark,
    row,
    from,
    choose: (chosen: TimelineEvent, by: "list" | "lanes") => {
      // Chosen out of what is asked for now.
      kept.current = asked;
      setPicked(chosen);
      setFrom(by);
    },
    drop: () => {
      setPicked(null);
    },
  };
}
