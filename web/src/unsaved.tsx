import { type ComponentChildren, createContext } from "preact";
import { useContext, useLayoutEffect, useRef, useState } from "preact/hooks";

import { useMedia } from "./media";
import { Button } from "./ui";

// The width under which the frame is a phone's.
const PHONE = "(max-width: 820px)";

type Entry = {
  changed: boolean;
  busy: boolean;
  save: () => void;
  discard: () => void;
};

type Page = {
  tell: (form: object, entry: Entry) => void;
  leave: (form: object) => void;
};

const PageContext = createContext<Page | null>(null);

// A form tells the page it has changes. Returns false when no page is
// listening.
export function useUnsaved(entry: Entry): boolean {
  const page = useContext(PageContext);
  const [form] = useState(() => ({}));
  // What the bar calls is always the form as last drawn, not as it was when
  // its first change was told.
  const latest = useRef(entry);
  latest.current = entry;
  const { changed, busy } = entry;
  useLayoutEffect(() => {
    page?.tell(form, {
      changed,
      busy,
      save: () => {
        latest.current.save();
      },
      discard: () => {
        latest.current.discard();
      },
    });
  }, [page, changed, busy]);
  useLayoutEffect(
    () => () => {
      page?.leave(form);
    },
    [page],
  );
  return page !== null;
}

function sentence(changed: number): string {
  return changed === 1
    ? "Changes are not saved yet"
    : `Changes in ${String(changed)} forms are not saved yet`;
}

function Bar(props: {
  changed: number;
  busy: boolean;
  onSave: () => void;
  onDiscard: () => void;
}) {
  const phone = useMedia(PHONE);
  const bar = useRef<HTMLElement>(null);
  // Where the focus was before it came to the bar, which goes from under it
  // once everything is saved or put back.
  const from = useRef<EventTarget | null>(null);
  useLayoutEffect(
    () => () => {
      const held = bar.current?.contains(document.activeElement) === true;
      if (held && from.current instanceof HTMLElement) from.current.focus();
    },
    [],
  );
  return (
    <section
      ref={bar}
      class={phone ? "glass actionbar unsaved" : "glass unsaved"}
      aria-label="Unsaved changes"
      onFocusIn={(event) => {
        const before = event.relatedTarget;
        if (before instanceof Node && bar.current?.contains(before) === true) {
          return;
        }
        from.current = before;
      }}
    >
      <span>{sentence(props.changed)}</span>
      <Button disabled={props.busy} onClick={props.onDiscard}>
        Discard
      </Button>
      <Button primary disabled={props.busy} onClick={props.onSave}>
        Save
      </Button>
    </section>
  );
}

// Holds the forms of the page inside it and draws one bar for them all.
export function UnsavedProvider(props: { children: ComponentChildren }) {
  const forms = useRef(new Map<object, Entry>());
  const [now, setNow] = useState({ changed: 0, busy: false });
  const [page] = useState<Page>(() => {
    function count() {
      const all = [...forms.current.values()];
      setNow({
        changed: all.filter((form) => form.changed).length,
        busy: all.some((form) => form.busy),
      });
    }
    return {
      tell: (form, entry) => {
        forms.current.set(form, entry);
        count();
      },
      leave: (form) => {
        forms.current.delete(form);
        count();
      },
    };
  });

  function each(act: (form: Entry) => void) {
    [...forms.current.values()].filter((form) => form.changed).forEach(act);
  }

  return (
    <PageContext.Provider value={page}>
      {props.children}
      {/* There before the bar, so that a screen reader hears it come. */}
      <div aria-live="polite">
        {now.changed > 0 && (
          <Bar
            changed={now.changed}
            busy={now.busy}
            onSave={() => {
              each((form) => {
                form.save();
              });
            }}
            onDiscard={() => {
              each((form) => {
                form.discard();
              });
            }}
          />
        )}
      </div>
    </PageContext.Provider>
  );
}
