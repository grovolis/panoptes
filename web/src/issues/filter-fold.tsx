import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

const PANEL = "iss-filters";

// The filters folded into one button, where the search and every choice
// would not fit on one line: a line that wrapped pushed the tabs and the
// rows down as a pane opened beside the list. The choices open under the
// button, over the rows, so that opening them moves nothing either.
export function FilterFold(props: {
  // How many of the choices narrow the list.
  set: number;
  children: ComponentChildren;
}) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const fold = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onDown(event: PointerEvent) {
      if (!fold.current?.contains(event.target as Node)) setOpen(false);
    }
    document.addEventListener("pointerdown", onDown);
    return () => {
      document.removeEventListener("pointerdown", onDown);
    };
  }, [open]);

  return (
    <div
      class="iss-fold"
      ref={fold}
      onKeyDown={(event) => {
        if (event.key !== "Escape" || !open) return;
        // Taken here, so that a pane beside the list stays open.
        event.preventDefault();
        event.stopPropagation();
        setOpen(false);
        button.current?.focus();
      }}
    >
      <button
        ref={button}
        type="button"
        class="btn"
        aria-expanded={open ? "true" : "false"}
        aria-controls={open ? PANEL : undefined}
        aria-label={
          props.set > 0 ? `Filters, ${String(props.set)} set` : "Filters"
        }
        onClick={() => {
          setOpen(!open);
        }}
      >
        Filters
        {props.set > 0 && (
          <span class="n" aria-hidden="true">
            {props.set}
          </span>
        )}
      </button>
      {open && (
        <div
          id={PANEL}
          class="iss-fold-panel"
          role="group"
          aria-label="Filters"
        >
          {props.children}
        </div>
      )}
    </div>
  );
}
