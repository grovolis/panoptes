import type { ComponentChildren } from "preact";
import { useEffect, useRef } from "preact/hooks";

import { CloseIcon, FoldIcon } from "./icons";
import { matches } from "./media";
import { Emblem, RoundButton } from "./ui";

// The width under which the stylesheet lays the pane over the list.
const OVER = "(max-width: 1180px)";

// The right-hand pane of a split view: one issue, host or service, beside the
// list it was chosen in. Its head (the emblem, the state and title, Close and
// whatever the page puts under them) stays in view while the body scrolls. Escape closes
// it, unless something nearer took the key or a dialog is open over it.
export function Pane(props: {
  label: string;
  title: string;
  onClose: () => void;
  // Shown as a button beside Close when given.
  onFold?: () => void;
  // An icon, or the mark of the state when the pane is of something that needs
  // the owner.
  emblem?: ComponentChildren;
  emblemTone?: "amber" | "red";
  state?: ComponentChildren;
  // Over the title, such as the way back to what the pane was opened from.
  above?: ComponentChildren;
  // Under the title, such as where the thing is.
  where?: ComponentChildren;
  head?: ComponentChildren;
  // First on the body's ground, such as the actions: it scrolls away with the
  // body, but is never laid out anew with it, so that what is open or holds
  // the focus there stays.
  lead?: ComponentChildren;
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
    <aside class="panel pane" aria-label={props.label} tabIndex={-1} ref={pane}>
      <header class="top">
        <div class="pane-bar">
          {props.emblem !== undefined && (
            <Emblem tone={props.emblemTone}>{props.emblem}</Emblem>
          )}
          <div class="pane-name">
            {props.state}
            {props.above}
            <h2 class="title">{props.title}</h2>
            {props.where}
          </div>
          {props.onFold !== undefined && (
            <RoundButton label="Fold the pane" onClick={props.onFold}>
              <FoldIcon />
            </RoundButton>
          )}
          <RoundButton label="Close" keys="Escape" onClick={props.onClose}>
            <CloseIcon />
          </RoundButton>
        </div>
        {props.head}
      </header>
      {props.lead !== undefined && <div class="pane-lead">{props.lead}</div>}
      <div class="body" key={props.holds}>
        {props.children}
      </div>
    </aside>
  );
}
