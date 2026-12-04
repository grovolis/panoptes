import { createContext } from "preact";
import { useState } from "preact/hooks";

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

// A modal dialog owns the keys while it is open: nothing behind it is moved
// or changed.
export function modalOpen(target: EventTarget | null): boolean {
  if (target instanceof Element && target.closest('[aria-modal="true"]')) {
    return true;
  }
  return document.querySelector('[aria-modal="true"]') !== null;
}
