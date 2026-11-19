import type { JSX } from "preact";
import { useEffect, useState } from "preact/hooks";

const SHOWN_MS = 5000;

type Toast = { message: string; undo?: () => void; announce: boolean };

// One message at a time, held outside the components so that any screen can
// raise it and the one Toaster in App shows it.
let current: Toast | null = null;
let timer: ReturnType<typeof setTimeout> | undefined;
const listeners = new Set<(toast: Toast | null) => void>();

function set(toast: Toast | null) {
  current = toast;
  clearTimeout(timer);
  timer =
    toast === null
      ? undefined
      : setTimeout(() => {
          set(null);
        }, SHOWN_MS);
  for (const listener of listeners) listener(toast);
}

// A message that a screen reader already hears from a live region of the
// page is raised with `announce: false`, so that it is not heard twice. Its
// Undo stays a button of its own, with its own name.
function show(
  message: string,
  undo?: () => void,
  options: { announce?: boolean } = {},
) {
  const announce = options.announce ?? true;
  set(undo === undefined ? { message, announce } : { message, undo, announce });
}

export function useToast(): typeof show {
  return show;
}

export function Toaster(): JSX.Element {
  const [toast, setToast] = useState<Toast | null>(current);
  useEffect(() => {
    listeners.add(setToast);
    setToast(current);
    return () => {
      listeners.delete(setToast);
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
          {toast.undo !== undefined && (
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
