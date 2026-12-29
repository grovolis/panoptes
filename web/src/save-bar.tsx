import { useLayoutEffect, useRef } from "preact/hooks";

import { useUnsaved } from "./unsaved";

// The foot of a form on a page with one bar for all its forms: it tells the
// page of the form's changes, and says when they are saved. "Changed" is
// against what the hub last said.
export function SaveBar(props: {
  changed: boolean;
  busy: boolean;
  saved: boolean;
  // Sends the form's changes; settles once the hub has answered.
  onSave: () => Promise<void>;
  // Puts the form's fields back to what the hub last said.
  onDiscard: () => void;
}) {
  const { changed, busy, saved } = props;
  const line = useRef<HTMLParagraphElement>(null);
  const ask = useUnsaved({
    changed,
    busy,
    save: props.onSave,
    discard: props.onDiscard,
  });
  const latest = useRef(ask);
  latest.current = ask;
  // Heard here and not by each form, so that none can be sent out of turn.
  useLayoutEffect(() => {
    const form = line.current?.closest("form");
    const submitted = (event: Event) => {
      event.preventDefault();
      latest.current();
    };
    form?.addEventListener("submit", submitted);
    return () => {
      form?.removeEventListener("submit", submitted);
    };
  }, []);
  return (
    <>
      <p ref={line} role="status" aria-live="polite" class="save-said">
        {saved && !changed ? "Saved." : null}
      </p>
      {/* Enter submits a form of several fields only if it has a button that
          would. */}
      <button type="submit" hidden disabled={busy || !changed} />
    </>
  );
}
