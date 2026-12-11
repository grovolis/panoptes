import { useEffect, useRef, useState } from "preact/hooks";

import { kept, keptMark, readKept } from "../kept";

// How long an answer that has landed stands for the parts of a pane that ask
// for it after it was read, so that a part drawn once the issue is read uses
// the answer read at the click rather than reading again.
const FRESH_MS = 5_000;

type Flight = { mark: number; read: Promise<unknown>; landed: number | null };

// The pane's reads by path. Each is the session's (`keptMark`), so that one
// begun before a sign-out is never joined after it.
const flights = new Map<string, Flight>();

// A read of the hub's through `readKept`, shared by everything that asks for
// the same path while it is in flight or has just landed. It takes no signal:
// one part leaving must not end a read another is waiting for, so each asker
// checks it still wants the answer. `force` reads afresh, as after the owner
// changed something.
export function share<T>(
  path: string,
  options: { force?: boolean } = {},
): Promise<T> {
  const mark = keptMark();
  const had = flights.get(path);
  if (
    options.force !== true &&
    had !== undefined &&
    had.mark === mark &&
    (had.landed === null || Date.now() - had.landed < FRESH_MS)
  ) {
    return had.read as Promise<T>;
  }
  const read = readKept<T>(path);
  const flight: Flight = { mark, read, landed: null };
  flights.set(path, flight);
  read.then(
    () => {
      flight.landed = Date.now();
    },
    () => {
      // A failure is asked again by the next part that wants it.
      if (flights.get(path) === flight) flights.delete(path);
    },
  );
  return read;
}

export type Shared<T> = {
  // The last answer kept for the path, drawn while it is read afresh.
  answer: T | undefined;
  // Why the latest read of the path failed, while no later one has landed.
  failed: unknown;
};

// The answer of a path the component draws, read through `share` as the
// component is drawn with it, so that every read a pane needs starts in the
// same moment rather than each once the one before it lands. A change of
// `again` reads the same path afresh; a null path reads nothing.
export function useShared<T>(path: string | null, again = 0): Shared<T> {
  const [, setLanded] = useState(0);
  const [failure, setFailure] = useState<{
    path: string;
    caught: unknown;
  } | null>(null);
  const first = useRef<{ path: string | null; again: number }>({
    path,
    again,
  });
  useEffect(() => {
    if (path === null) return;
    const force = first.current.path === path && first.current.again !== again;
    if (first.current.path !== path) first.current = { path, again };
    let wanted = true;
    share<T>(path, { force }).then(
      () => {
        if (!wanted) return;
        setFailure(null);
        setLanded((n) => n + 1);
      },
      (caught: unknown) => {
        if (wanted) setFailure({ path, caught });
      },
    );
    return () => {
      wanted = false;
    };
  }, [path, again]);
  return {
    answer: path === null ? undefined : kept<T>(path),
    failed: failure !== null && failure.path === path ? failure.caught : null,
  };
}
