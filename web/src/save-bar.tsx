// Apart from the shared pieces, since only forms have one and those pieces
// are in every first load.
import { Button } from "./ui";

// The foot of a settings form. "Changed" is against what the hub last said,
// so the sentence turns back once a save has taken.
export function SaveBar(props: {
  changed: boolean;
  busy: boolean;
  saved: boolean;
  label?: string;
}) {
  const sentence = props.changed
    ? "You have unsaved changes."
    : props.saved
      ? "Saved."
      : "Nothing has changed yet.";
  return (
    <div class="save-bar">
      <Button type="submit" primary disabled={props.busy}>
        {props.label ?? "Save changes"}
      </Button>
      <p role="status" aria-live="polite">
        {sentence}
      </p>
    </div>
  );
}
