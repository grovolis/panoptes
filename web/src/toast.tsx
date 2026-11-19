import type { JSX } from "preact";
import { useEffect, useState } from "preact/hooks";

const SHOWN_MS = 5000;

type Toast = { message: string; undo?: () => void };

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

function show(message: string, undo?: () => void) {
  set(undo === undefined ? { message } : { message, undo });
}

export function useToast(): (message: string, undo?: () => void) => void {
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
    // The live region is always there, so that a message put into it is
    // announced; the status role is on the message, so that it is in the
    // page's roles only while it shows.
    <div class="toaster" aria-live="polite">
      {toast !== null && (
        <div class="toast" role="status">
          <span>{toast.message}</span>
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
