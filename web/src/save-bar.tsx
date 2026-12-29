// Apart from the shared pieces, since only forms have one and those pieces
// are in every first load.
import { useRef } from "preact/hooks";

import { Button } from "./ui";
import { useUnsaved } from "./unsaved";

// The foot of a form. On a page that listens, the page's one bar saves and
// discards for it, and only the line that says it is saved stands here;
// anywhere else it is the form's own Save. "Changed" is against what the hub
// last said, so the sentence turns back once a save has taken.
export function SaveBar(props: {
  changed: boolean;
  busy: boolean;
  saved: boolean;
  label?: string;
  // Puts the form's fields back to what the hub last said.
  onDiscard: () => void;
}) {
  const { changed, busy, saved } = props;
  const line = useRef<HTMLParagraphElement>(null);
  const listening = useUnsaved({
    changed,
    busy,
    save: () => {
      line.current?.closest("form")?.requestSubmit();
    },
    discard: props.onDiscard,
  });
  if (listening) {
    return (
      <>
        <p ref={line} role="status" aria-live="polite" class="save-said">
          {saved && !changed ? "Saved." : null}
        </p>
        {/* Enter submits a form of several fields only if it has a button
            that would. */}
        <button type="submit" hidden disabled={busy || !changed} />
      </>
    );
  }
  const sentence = changed
    ? "You have unsaved changes."
    : saved
      ? "Saved."
      : "Nothing has changed yet.";
  return (
    <div class="save-bar">
      <Button type="submit" primary disabled={busy}>
        {props.label ?? "Save changes"}
      </Button>
      <p role="status" aria-live="polite">
        {sentence}
      </p>
    </div>
  );
}
