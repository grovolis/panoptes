import { type ComponentChildren, createContext } from "preact";
import { useContext, useLayoutEffect, useRef, useState } from "preact/hooks";

import { keptMark } from "./kept";
import { inTime, NoAnswer, UNREADABLE } from "./limit";
import { useMedia } from "./media";
import { Button, ErrorAlert } from "./ui";

// The width under which the frame is a phone's.
const PHONE = "(max-width: 820px)";

type Entry = {
  changed: boolean;
  busy: boolean;
  // Settles once the hub has taken the form's changes or refused them.
  save: () => Promise<void>;
  discard: () => void;
};

// What a page has to say of its read behind a change: that it waits for the
// change, that it is on its way, or that it could not be made and how to ask
// again.
type Unread = { again: () => void; busy: boolean };
type Reading = "waiting" | "reading" | Unread;

type Page = {
  say: (reader: object, reading: Reading | null) => void;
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

// Of a change asked for on a page the owner has left since.
const SAVING = "Saving an earlier change…";
const READING = "Reading the settings again…";
const STOPPED =
  "The hub did not answer, so a change may not be saved. Reload to see what the hub has.";

function sentence(changed: number): string {
  return changed === 1
    ? "Changes are not saved yet"
    : `Changes in ${String(changed)} forms are not saved yet`;
}

// What floats at the window's foot, over the page's end.
function Floating(props: {
  label?: string;
  note?: boolean;
  children: ComponentChildren;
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
  const own = props.note === true ? "unsaved unsaved-note" : "unsaved";
  return (
    <section
      ref={bar}
      class={phone ? `glass actionbar ${own}` : `glass ${own}`}
      aria-label={props.label}
      onFocusIn={(event) => {
        const before = event.relatedTarget;
        if (before instanceof Node && bar.current?.contains(before) === true) {
          return;
        }
        from.current = before;
      }}
    >
      {props.children}
    </section>
  );
}

function Bar(props: {
  words: string;
  busy: boolean;
  onSave: () => void;
  onDiscard: () => void;
}) {
  return (
    <Floating label="Unsaved changes">
      <span>{props.words}</span>
      <Button disabled={props.busy} onClick={props.onDiscard}>
        Discard
      </Button>
      <Button primary disabled={props.busy} onClick={props.onSave}>
        Save
      </Button>
    </Floating>
  );
}

// In the bar's place while there is nothing to save. The place is a live
// region, so a role of the sentence's own would have it said twice.
function Note(props: { words: string; children?: ComponentChildren }) {
  return (
    <Floating note>
      <span>{props.words}</span>
      {props.children}
    </Floating>
  );
}

// One change at a time, whichever page asked for it: two settings can be parts
// of one row of the hub's, which it reads and writes back whole, so that of two
// changes on their way together one would undo the other. The queue outlives
// the page, since a change still waiting as its page is left must not land
// after one asked for later, and ends with the session.
type Turn = {
  form: object | null;
  // A page's read behind the changes, and not a change.
  reads?: true;
  work: () => Promise<unknown>;
  // Told as the turn ends, or as the session does before it came.
  over: () => void;
};
type Queue = {
  session: number;
  turns: Turn[];
  // The hub left something unanswered, so nobody can say what it holds, nor
  // what another change would do to it. No change still waiting is sent, and no
  // settings page offers Save, until the page is loaded again, which reads what
  // the hub has.
  stopped: boolean;
};
let queue: Queue = { session: -1, turns: [], stopped: false };
// What is on the screen that says so.
const watching = new Set<() => void>();

function queueNow(): Queue {
  if (queue.session !== keptMark()) {
    queue = { session: keptMark(), turns: [], stopped: false };
  }
  return queue;
}

// First here is the one under way.
function turnsNow(): Turn[] {
  return queueNow().turns;
}

// Asks the hub for a change, or for a read behind one, and stops the queue if
// it does not answer in time. What asked is then told nothing, neither a yes
// nor a no, since whatever it said or sent next would rest on a guess.
export async function inTimeOrStop<T>(
  ask: (signal: AbortSignal) => Promise<T>,
): Promise<T> {
  // A session that ends meanwhile leaves its silence behind it.
  const asked = queueNow();
  try {
    return await inTime(ask);
  } catch (failed) {
    if (!(failed instanceof NoAnswer)) throw failed;
    asked.stopped = true;
    for (const look of watching) look();
    return new Promise(() => undefined);
  }
}

export function useStopped(): boolean {
  const [stopped, setStopped] = useState(false);
  useLayoutEffect(() => {
    const look = () => {
      setStopped(queueNow().stopped);
    };
    look();
    watching.add(look);
    return () => {
      watching.delete(look);
    };
  }, []);
  return stopped;
}

function Reload() {
  return (
    <Button
      onClick={() => {
        location.reload();
      }}
    >
      Reload
    </Button>
  );
}

// The same words where there is no bar, as in the setup wizard.
export function Stopped() {
  if (!useStopped()) return null;
  return (
    <div class="set-failed">
      <ErrorAlert message={STOPPED} />
      <Reload />
    </div>
  );
}

function next(turns: Turn[]) {
  if (turns !== turnsNow()) {
    for (const turn of turns.splice(0)) turn.over();
    return;
  }
  const [turn] = turns;
  if (turn === undefined || queue.stopped) return;
  const ended = () => {
    turns.shift();
    turn.over();
    next(turns);
  };
  turn.work().then(ended, ended);
}

function join(turn: Turn) {
  const { turns, stopped } = queueNow();
  if (stopped) return;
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
// change asked for on it since. Until then the page says that it waits, and if
// the read is refused, that what is `drawn` may be old; a page with nothing
// drawn says itself that it could not be read. `read` rejects when it fails.
export function useReadAfterChanges(
  read: (signal: AbortSignal) => Promise<unknown>,
  drawn: () => boolean,
) {
  const page = useContext(PageContext);
  const latest = useRef({ read, drawn });
  latest.current = { read, drawn };
  useLayoutEffect(() => {
    const before = turnsNow();
    if (before.length === 0) return undefined;
    const reader = {};
    let here = true;
    const say = (reading: Reading | null) => {
      if (here) page?.say(reader, reading);
    };
    const readBehind = (asked: boolean): Turn => ({
      form: null,
      reads: true,
      work: async () => {
        if (!here) return;
        try {
          // A try again keeps its own words until it is answered.
          if (!asked) say("reading");
          await inTimeOrStop((signal) => latest.current.read(signal));
          say(null);
        } catch {
          say(latest.current.drawn() ? unread(false) : null);
        }
        // The next change is told from what the page then shows, which is
        // drawn after this.
        await new Promise((shown) => setTimeout(shown));
      },
      over: () => undefined,
    });
    const unread = (busy: boolean): Unread => ({
      busy,
      again: () => {
        say(unread(true));
        join(readBehind(true));
      },
    });
    if (before.some((turn) => turn.reads !== true)) say("waiting");
    join(readBehind(false));
    return () => {
      page?.say(reader, null);
      here = false;
    };
  }, []);
}

type Now = {
  changed: number;
  busy: boolean;
  waiting: boolean;
  reading: boolean;
  unread: Unread | null;
};

// The forms of a page, and the saves it has been asked for.
function pageOf(show: (now: Now) => void) {
  const forms = new Map<object, Entry>();
  const readers = new Map<object, Reading>();

  function unreadNow(): Unread | null {
    const unread = [...readers.values()].filter(
      (one) => one !== "waiting" && one !== "reading",
    );
    if (unread.length === 0) return null;
    return {
      busy: unread.some((one) => one.busy),
      again: () => {
        for (const one of unread) one.again();
      },
    };
  }

  function count() {
    const all = [...forms.values()];
    const said = [...readers.values()];
    show({
      waiting: said.includes("waiting"),
      reading: said.includes("reading"),
      unread: unreadNow(),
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
    join({
      form,
      work: () => entry.save(),
      over: count,
    });
    count();
  }

  function changed() {
    return [...forms].filter(([, entry]) => entry.changed);
  }

  return {
    say: (reader: object, reading: Reading | null) => {
      if (reading === null) readers.delete(reader);
      else readers.set(reader, reading);
      count();
    },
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
  const [now, setNow] = useState<Now>({
    changed: 0,
    busy: false,
    waiting: false,
    reading: false,
    unread: null,
  });
  const [page] = useState(() => pageOf(setNow));
  const stopped = useStopped();
  // The one thing to say before anything of the page's own changes.
  const words = now.waiting
    ? SAVING
    : now.reading
      ? READING
      : now.unread !== null
        ? UNREADABLE
        : null;
  return (
    <PageContext.Provider value={page}>
      {props.children}
      {/* There before the bar, so that a screen reader hears it come. */}
      <div class="unsaved-place" aria-live="polite">
        {stopped ? null : now.changed > 0 ? (
          <Bar
            words={words ?? sentence(now.changed)}
            busy={now.busy}
            onSave={page.saveAll}
            onDiscard={page.discardAll}
          />
        ) : (
          words !== null && (
            <Note words={words}>
              {words === UNREADABLE && now.unread !== null && (
                <Button disabled={now.unread.busy} onClick={now.unread.again}>
                  Try again
                </Button>
              )}
            </Note>
          )
        )}
      </div>
      {/* An alert of its own, which is heard on a page opened later too. */}
      {stopped && (
        <Floating note>
          <span role="alert">{STOPPED}</span>
          <Reload />
        </Floating>
      )}
    </PageContext.Provider>
  );
}
