import type { JSX } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

const SHOWN_MS = 5000;
// Long enough to take back an action whose row has already left the list.
export const UNDO_SHOWN_MS = 10_000;

// `reason` keeps the owner's reason for what was just done and answers what
// to say once it is kept.
type Reason = (text: string) => Promise<string>;

// A button of its own that the message offers, such as Reload, which holds the
// toast until it is used.
export type ToastAction = { label: string; run: () => void };

type Toast = {
  message: string;
  undo?: () => void;
  reason?: Reason;
  action?: ToastAction;
  announce: boolean;
};

// One message at a time, held outside the components so that any screen can
// raise it and the one Toaster in App shows it.
let current: Toast | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
const listeners = new Set<(toast: Toast | null, amended?: boolean) => void>();

function set(toast: Toast | null, stay = false) {
  current = toast;
  clearTimeout(timer);
  timer =
    toast === null || stay
      ? undefined
      : setTimeout(
          () => {
            set(null);
          },
          toast.undo === undefined ? SHOWN_MS : UNDO_SHOWN_MS,
        );
  for (const listener of listeners) listener(toast);
}

// A message that a screen reader already hears from a live region of the
// page is raised with `announce: false`, so that it is not heard twice. Its
// Undo stays a button of its own, with its own name.
function show(
  message: string,
  undo?: () => void,
  options: { announce?: boolean; reason?: Reason; action?: ToastAction } = {},
) {
  const announce = options.announce ?? true;
  set(
    {
      message,
      announce,
      ...(undo === undefined ? {} : { undo }),
      ...(options.reason === undefined ? {} : { reason: options.reason }),
      ...(options.action === undefined ? {} : { action: options.action }),
    },
    options.action !== undefined,
  );
}

// For what raises a message from outside any screen, such as a new version.
export const raiseToast = show;

// Corrects the message raised as `was`, if it is still the one shown, once
// what it said at once turns out otherwise, as after an action the hub has
// answered. Its time and a reason being typed into it stay; `bare` takes its
// Undo and reason away, as when nothing was done.
export function amendToast(was: string, message: string, bare = false): void {
  if (current?.message !== was) return;
  const next: Toast = bare
    ? { message, announce: current.announce }
    : { ...current, message };
  if (bare && current.action !== undefined) next.action = current.action;
  current = next;
  for (const listener of listeners) listener(next, true);
}

// The toast holds still while a reason is typed into it.
function ReasonForm(props: { reason: Reason }) {
  const field = useRef<HTMLInputElement>(null);
  const [text, setText] = useState("");
  useEffect(() => {
    field.current?.focus();
  }, []);
  function keep() {
    const said = text.trim();
    if (said === "") return;
    void props.reason(said).then(
      (message) => {
        set({ message, announce: true });
      },
      (caught: unknown) => {
        set({
          message: caught instanceof Error ? caught.message : String(caught),
          announce: true,
        });
      },
    );
  }
  return (
    <form
      class="toast-reason"
      onSubmit={(event) => {
        event.preventDefault();
        keep();
      }}
    >
      <input
        ref={field}
        class="input"
        type="text"
        aria-label="Reason"
        maxLength={300}
        value={text}
        onInput={(event) => {
          setText(event.currentTarget.value);
        }}
        onKeyDown={(event) => {
          if (event.key === "Escape") {
            event.preventDefault();
            set(null);
          }
        }}
      />
      <button type="submit">Keep reason</button>
    </form>
  );
}

export function useToast(): typeof show {
  return show;
}

export function Toaster(): JSX.Element {
  const [toast, setToast] = useState<Toast | null>(current);
  const [typing, setTyping] = useState(false);
  useEffect(() => {
    const take = (next: Toast | null, amended = false) => {
      if (!amended || next?.reason === undefined) setTyping(false);
      setToast(next);
    };
    listeners.add(take);
    setToast(current);
    return () => {
      listeners.delete(take);
      if (listeners.size === 0) set(null);
    };
  }, []);
  return (
    // Always mounted, so that a message put into it is announced. It has no
    // role, so that it does not join the page's status regions.
    <div class="toaster" aria-live="polite">
      {toast !== null && (
        <div class="toast">
          <span aria-hidden={toast.announce ? undefined : "true"}>
            {toast.message}
          </span>
          {toast.reason !== undefined && typing && (
            <ReasonForm reason={toast.reason} />
          )}
          {toast.reason !== undefined && !typing && (
            <button
              type="button"
              onClick={() => {
                // Held while the reason is typed.
                set(toast, true);
                setTyping(true);
              }}
            >
              Add a reason
            </button>
          )}
          {toast.action !== undefined && (
            <button
              type="button"
              onClick={() => {
                const action = toast.action;
                set(null);
                action?.run();
              }}
            >
              {toast.action.label}
            </button>
          )}
          {toast.undo !== undefined && !typing && (
            <button
              type="button"
              onClick={() => {
                const undo = toast.undo;
                set(null);
                undo?.();
              }}
            >
              Undo
            </button>
          )}
        </div>
      )}
    </div>
  );
}
