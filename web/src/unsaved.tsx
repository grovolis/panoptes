import { type ComponentChildren, createContext } from "preact";
import { useContext, useLayoutEffect, useRef, useState } from "preact/hooks";

import { keptMark } from "./kept";
import { useMedia } from "./media";
import { Button } from "./ui";

// The width under which the frame is a phone's.
const PHONE = "(max-width: 820px)";

type Entry = {
  changed: boolean;
  busy: boolean;
  // Settles once the hub has taken the form's changes or refused them.
  save: () => Promise<void>;
  discard: () => void;
};

type Page = {
  tell: (form: object, entry: Entry) => void;
  leave: (form: object) => void;
  save: (form: object) => void;
};

const PageContext = createContext<Page | null>(null);

// A form tells the page it has changes. Returns how the form asks to be saved,
// which the page does in its turn.
export function useUnsaved(entry: Entry): () => void {
  const page = useContext(PageContext);
  if (page === null) throw new Error("No page is listening for this form.");
  const [form] = useState(() => ({}));
  // What the page calls is always the form as last drawn, not as it was when
  // its first change was told.
  const latest = useRef(entry);
  latest.current = entry;
  const { changed, busy } = entry;
  useLayoutEffect(() => {
    page.tell(form, {
      changed,
      busy,
      save: () => latest.current.save(),
      discard: () => {
        latest.current.discard();
      },
    });
  }, [page, changed, busy]);
  useLayoutEffect(
    () => () => {
      page.leave(form);
    },
    [page],
  );
  return () => {
    page.save(form);
  };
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

// One change at a time, whichever page asked for it: two settings can be parts
// of one row of the hub's, which it reads and writes back whole, so that of two
// changes on their way together one would undo the other. The queue outlives
// the page, since a change still waiting as its page is left must not land
// after one asked for later, and ends with the session.
type Turn = {
  form: object | null;
  work: () => Promise<unknown>;
  // Told as the turn ends, or as the session does before it came.
  over: () => void;
};
let queue: { session: number; turns: Turn[] } = { session: -1, turns: [] };

// First here is the one under way.
function turnsNow(): Turn[] {
  if (queue.session !== keptMark()) {
    queue = { session: keptMark(), turns: [] };
  }
  return queue.turns;
}

function next(turns: Turn[]) {
  if (turns !== turnsNow()) {
    for (const turn of turns.splice(0)) turn.over();
    return;
  }
  const [turn] = turns;
  if (turn === undefined) return;
  const ended = () => {
    turns.shift();
    turn.over();
    next(turns);
  };
  turn.work().then(ended, ended);
}

function join(turn: Turn) {
  const turns = turnsNow();
  turns.push(turn);
  if (turns.length === 1) next(turns);
}

// Makes a change that no form of the page holds, after those still waiting.
export function inTurn<T>(work: () => Promise<T>): Promise<T> {
  return new Promise((resolve, reject) => {
    join({
      form: null,
      work: () => {
        const done = work();
        done.then(resolve, reject);
        return done;
      },
      // Settled already, unless the session ended before its turn.
      over: () => {
        reject(new DOMException("The session has ended.", "AbortError"));
      },
    });
  });
}

// For a page opened while changes are still waiting, which it was read too
// early to show: `read` reads it again once they are made, and before any
// change asked for on it since.
export function useReadAfterChanges(read: () => Promise<unknown>) {
  const latest = useRef(read);
  latest.current = read;
  useLayoutEffect(() => {
    if (turnsNow().length === 0) return undefined;
    let here = true;
    join({
      form: null,
      work: async () => {
        if (!here) return;
        await latest.current();
        // The next change is told from what the page then shows, which is
        // drawn after this.
        await new Promise((drawn) => setTimeout(drawn));
      },
      over: () => undefined,
    });
    return () => {
      here = false;
    };
  }, []);
}

// The forms of a page, and the saves it has been asked for.
function pageOf(show: (now: { changed: number; busy: boolean }) => void) {
  const forms = new Map<object, Entry>();

  function count() {
    const all = [...forms.values()];
    show({
      changed: all.filter((form) => form.changed).length,
      busy:
        turnsNow().some(({ form }) => form !== null && forms.has(form)) ||
        all.some((form) => form.busy),
    });
  }

  function save(form: object) {
    const entry = forms.get(form);
    if (entry === undefined || turnsNow().some((turn) => turn.form === form)) {
      return;
    }
    // The entry is kept whole, as its form may be gone by its turn.
    join({ form, work: () => entry.save(), over: count });
    count();
  }

  function changed() {
    return [...forms].filter(([, entry]) => entry.changed);
  }

  return {
    tell: (form: object, entry: Entry) => {
      forms.set(form, entry);
      count();
    },
    leave: (form: object) => {
      forms.delete(form);
      count();
    },
    save,
    saveAll: () => {
      for (const [form] of changed()) save(form);
    },
    discardAll: () => {
      for (const [, entry] of changed()) entry.discard();
    },
  };
}

// Holds the forms of the page inside it and draws one bar for them all.
export function UnsavedProvider(props: { children: ComponentChildren }) {
  const [now, setNow] = useState({ changed: 0, busy: false });
  const [page] = useState(() => pageOf(setNow));
  return (
    <PageContext.Provider value={page}>
      {props.children}
      {/* There before the bar, so that a screen reader hears it come. */}
      <div class="unsaved-place" aria-live="polite">
        {now.changed > 0 && (
          <Bar
            changed={now.changed}
            busy={now.busy}
            onSave={page.saveAll}
            onDiscard={page.discardAll}
          />
        )}
      </div>
    </PageContext.Provider>
  );
}
