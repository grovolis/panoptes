import type { ComponentChildren } from "preact";
import { useEffect, useRef } from "preact/hooks";

import { matches } from "./media";

// The width under which the stylesheet lays the pane over the list.
const OVER = "(max-width: 1180px)";

// The right-hand pane of a split view: one issue, host or service, beside the
// list it was chosen in. Its head (the state, Close, the title and whatever
// the page puts under it) stays in view while the body scrolls. Escape closes
// it, unless something nearer took the key or a dialog is open over it.
export function Pane(props: {
  label: string;
  title: string;
  onClose: () => void;
  state?: ComponentChildren;
  // Over the title, such as the way back to what the pane was opened from.
  above?: ComponentChildren;
  head?: ComponentChildren;
  // What the body holds, such as the places it waits in or what landed in
  // them: each is laid out anew, so that what replaces the places is not
  // taken for the places moving.
  holds?: string;
  children: ComponentChildren;
}) {
  const pane = useRef<HTMLElement>(null);
  // The listener is set once and calls whatever the page gave last.
  const close = useRef(props.onClose);
  close.current = props.onClose;

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      if (event.key !== "Escape" || event.defaultPrevented) return;
      if (document.querySelector('[aria-modal="true"]') !== null) return;
      event.preventDefault();
      close.current();
    }
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  // Laid over the page, the pane is all there is to see, so the keyboard
  // starts in it. Beside the list the focus stays in the list, whose keys
  // move from row to row.
  useEffect(() => {
    if (matches(OVER)) pane.current?.focus();
  }, []);

  return (
    <aside class="pane" aria-label={props.label} tabIndex={-1} ref={pane}>
      <header class="top">
        <div class="pane-bar">
          {props.state ?? <span />}
          <button
            type="button"
            class="close"
            aria-keyshortcuts="Escape"
            onClick={props.onClose}
          >
            Close{" "}
            <span class="key" aria-hidden="true">
              Esc
            </span>
          </button>
        </div>
        {props.above}
        <h2 class="title">{props.title}</h2>
        {props.head}
      </header>
      <div class="body" key={props.holds}>
        {props.children}
      </div>
    </aside>
  );
}
