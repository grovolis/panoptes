import { createContext } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

// Where the choice to turn the keys off is kept in the browser.
export const KEYS = "panoptes.keys";

// A key meant for text or for the browser is left alone. A tick box or a
// radio takes no letters, so the keys go on from one.
export function typing(target: EventTarget | null): boolean {
  if (!(target instanceof Element)) return false;
  return (
    target.closest(
      'input:not([type="checkbox"]):not([type="radio"]), select, textarea, [contenteditable]:not([contenteditable="false"])',
    ) !== null
  );
}

function readSetting(): boolean {
  try {
    return window.localStorage.getItem(KEYS) !== "off";
  } catch {
    return true;
  }
}

function writeSetting(on: boolean) {
  try {
    if (on) window.localStorage.removeItem(KEYS);
    else window.localStorage.setItem(KEYS, "off");
  } catch {
    // Kept for this visit only, where the browser keeps nothing.
  }
}

// Whether the keys are on, and the way to turn them off or on again.
export function useKeysSetting(): [boolean, () => void] {
  const [on, setOn] = useState(readSetting);
  return [
    on,
    () => {
      writeSetting(!on);
      setOn(!on);
    },
  ];
}

// A touch screen has no keys to offer. Read once: a page does not change its
// pointer while it is open, and a listener for it would be one more per list.
export function useFinePointer(): boolean {
  const [fine] = useState(
    () =>
      typeof window.matchMedia !== "function" ||
      !window.matchMedia("(pointer: coarse)").matches,
  );
  return fine;
}

// What a key asks of one row that the row's own state holds: its Mute menu
// or Ignore confirm opened, or whichever menu is open closed. The one that
// does it settles the ask, so that it is never done twice.
export type Ask = { id: number; what: "mute" | "ignore" } | { what: "close" };

export const KeyAsk = createContext<{
  ask: Ask | null;
  settle: () => void;
}>({ ask: null, settle: () => {} });

export type KeyHandlers = {
  accept(id: number): void;
  resolve(id: number): void;
  mute(id: number): void;
  ignore(id: number): void;
  tick(id: number): void;
  // Whether there was a change to take back.
  undo(): boolean;
  close(): void;
  // Lets go of a row's menu still asked for and not yet opened.
  drop(): void;
};

function rows(): HTMLElement[] {
  return Array.from(document.querySelectorAll<HTMLElement>("li.lrow"));
}

function wordsOf(item: HTMLElement): HTMLElement | null {
  return item.querySelector<HTMLElement>(":scope > .lrow-main > .lrow-words");
}

// The next or previous row from the focus: from inside a row, its neighbour;
// from elsewhere on the page, the first row after or the last row before it.
function moveFocus(step: 1 | -1): boolean {
  const items = rows();
  const active = document.activeElement;
  const here =
    active instanceof Element ? active.closest<HTMLElement>("li.lrow") : null;
  let target: HTMLElement | undefined;
  if (here !== null && items.includes(here)) {
    target = items[items.indexOf(here) + step];
  } else if (active === null || active === document.body) {
    target = step === 1 ? items[0] : undefined;
  } else {
    const after = (item: HTMLElement) =>
      (active.compareDocumentPosition(item) &
        Node.DOCUMENT_POSITION_FOLLOWING) !==
      0;
    target =
      step === 1 ? items.find(after) : items.filter((i) => !after(i)).at(-1);
  }
  const words = target === undefined ? null : wordsOf(target);
  if (words === null) return false;
  words.focus();
  return true;
}

// The issue of the row that holds the focus; a fold is no one issue.
function focusedIssue(): number | null {
  const active = document.activeElement;
  if (!(active instanceof Element)) return null;
  const id = active.closest<HTMLElement>("li.lrow[data-issue]")?.dataset.issue;
  return id === undefined ? null : Number(id);
}

// A modal dialog, such as the shell's Menu sheet, owns the keys while it is
// open: nothing behind it is moved or changed.
export function modalOpen(target: EventTarget | null): boolean {
  if (target instanceof Element && target.closest('[aria-modal="true"]')) {
    return true;
  }
  return document.querySelector('[aria-modal="true"]') !== null;
}

// Read from the page rather than the list's state, which hears of a menu
// only once it has been drawn.
export function menuOpen(): boolean {
  return (
    document.querySelector(".issue-list .menu, .issue-list .confirm") !== null
  );
}

// The list's keys, on one listener for the whole page while `on` holds.
export function useListKeys(handlers: KeyHandlers, on: boolean): void {
  // The latest handlers, so that the listener is not added again each render.
  const latest = useRef(handlers);
  latest.current = handlers;
  useEffect(() => {
    if (!on) return;
    function down(event: KeyboardEvent) {
      if (event.defaultPrevented || event.repeat) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (typing(event.target) || modalOpen(event.target)) return;
      const act = latest.current;
      // Any key lets go of what an earlier one asked of a row and is still
      // waiting to be done.
      act.drop();
      if (event.key === "Escape") {
        act.close();
        return;
      }
      if (menuOpen()) return;
      const name = event.key.toLowerCase();
      if (name === "j" || name === "k") {
        if (moveFocus(name === "j" ? 1 : -1)) event.preventDefault();
        return;
      }
      if (name === "z") {
        if (act.undo()) event.preventDefault();
        return;
      }
      if (!["a", "e", "m", "i", "x"].includes(name)) return;
      const id = focusedIssue();
      if (id === null) return;
      event.preventDefault();
      if (name === "a") act.accept(id);
      else if (name === "e") act.resolve(id);
      else if (name === "m") act.mute(id);
      else if (name === "i") act.ignore(id);
      else act.tick(id);
    }
    document.addEventListener("keydown", down);
    return () => {
      document.removeEventListener("keydown", down);
    };
  }, [on]);
}

function Key(props: { children: string }) {
  return <kbd>{props.children}</kbd>;
}

// The keys at the foot of the list, and the way to turn them off; off, only
// the way to turn them on again.
export function KeysHint(props: { on: boolean; onToggle: () => void }) {
  const toggle = (
    <button type="button" class="keys-toggle" onClick={props.onToggle}>
      {props.on ? "Turn the shortcuts off" : "Turn the shortcuts on"}
    </button>
  );
  if (!props.on) return <p class="keys-hint">{toggle}</p>;
  return (
    <p class="keys-hint">
      <span>
        <Key>J</Key> <Key>K</Key> move
      </span>{" "}
      <span>
        <Key>Enter</Key> open in place
      </span>{" "}
      <span>
        <Key>A</Key> accept the suggestion
      </span>{" "}
      <span>
        <Key>E</Key> resolve
      </span>{" "}
      <span>
        <Key>M</Key> mute
      </span>{" "}
      <span>
        <Key>I</Key> ignore
      </span>{" "}
      <span>
        <Key>X</Key> tick
      </span>{" "}
      <span>
        <Key>Z</Key> undo
      </span>{" "}
      <span>
        <Key>Esc</Key> close
      </span>{" "}
      {toggle}
    </p>
  );
}
