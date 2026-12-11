import { type ComponentChildren, createContext } from "preact";
import {
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

// The longest a pane holds what it has for what it still waits for. Its reads
// start in the same moment and mostly land within a few hundred
// milliseconds of each other; one slower than this lets the rest be seen,
// and may then move them when it lands.
export const TOGETHER_MS = 900;

// Whether a pane's subject is to be drawn: once everything it waits for has
// landed (or failed), or once it has waited `TOGETHER_MS`, whichever comes
// first. A part landing after another would push down those under it,
// which is the jump the owner sees; drawn together, nothing that was drawn
// moves. Once drawn, the subject stays drawn while it is read again.
export function useTogether(subject: string, ready: boolean): boolean {
  const [drawn, setDrawn] = useState<string | null>(ready ? subject : null);
  const shown = drawn === subject || ready;
  useEffect(() => {
    if (shown) {
      if (drawn !== subject) setDrawn(subject);
      return;
    }
    const timer = setTimeout(() => {
      setDrawn(subject);
    }, TOGETHER_MS);
    return () => {
      clearTimeout(timer);
    };
  }, [subject, shown]);
  return shown;
}

type Landing = (id: string, ready: boolean | null) => void;

const Waits = createContext<Landing | null>(null);

// A part of a pane under `Together` says whether what it shows has landed.
// Outside one it draws as it lands.
export function useLanded(ready: boolean): void {
  const tell = useContext(Waits);
  const id = useId();
  // Before the paint, so that a part already known holds nothing back.
  useLayoutEffect(() => {
    tell?.(id, ready);
  }, [ready]);
  useLayoutEffect(
    () => () => {
      tell?.(id, null);
    },
    [],
  );
}

// A pane's parts, kept out of the page's flow until each that waits for a
// read has landed, and then drawn in one frame, with `waiting` in their
// place meanwhile. They are drawn all along, so that every read starts as
// the pane opens.
type TogetherProps = {
  subject: string;
  waiting: ComponentChildren;
  children: ComponentChildren;
};

export function Together(props: TogetherProps) {
  // Each subject's parts are its own, so that none of what the last one had
  // read counts for the next.
  return <Gathered key={props.subject} {...props} />;
}

function Gathered(props: TogetherProps) {
  const parts = useRef(new Map<string, boolean>());
  const [ready, setReady] = useState(false);
  const tell = useRef<Landing>((id, landed) => {
    if (landed === null) parts.current.delete(id);
    else parts.current.set(id, landed);
    setReady([...parts.current.values()].every(Boolean));
  });
  // After the parts' own, which run first: with none waiting, at once.
  useLayoutEffect(() => {
    setReady([...parts.current.values()].every(Boolean));
  }, []);
  const shown = useTogether(props.subject, ready);
  return (
    <>
      {!shown && props.waiting}
      <div class="together" hidden={!shown}>
        <Waits.Provider value={tell.current}>{props.children}</Waits.Provider>
      </div>
    </>
  );
}

// The places of a pane's parts while they are read: about as tall as a strip
// and its words, so that the pane is not empty for the moment it waits.
export function PartsWaiting() {
  return (
    <>
      <p role="status" class="sr">
        Reading.
      </p>
      <div class="pane-wait" aria-hidden="true" />
      <div class="pane-wait" aria-hidden="true" />
    </>
  );
}
