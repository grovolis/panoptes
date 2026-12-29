import { useState } from "preact/hooks";

function same(a: unknown, b: unknown): boolean {
  return JSON.stringify(a) === JSON.stringify(b);
}

// What the owner has typed into a form and not saved, held apart from what
// the hub last said, so that every other field follows the hub and is never
// taken for a change. An `unsettled` field is being changed, so whatever is
// typed there stays an edit, the value it had before included.
export function useDraft<T extends object>(
  unsettled: (name: keyof T) => boolean = () => false,
) {
  const [edits, setEdits] = useState<Partial<T>>({});

  function without(held: Partial<T>, dropped: Partial<T>): Partial<T> {
    return Object.fromEntries(
      Object.entries(held).filter(
        ([name, value]) =>
          !(name in dropped && same(value, dropped[name as keyof T])),
      ),
    ) as Partial<T>;
  }

  return {
    edits,
    // The form as it is shown.
    over: (stored: T): T => ({ ...stored, ...edits }),
    // A field typed back to what the hub has is no longer an edit.
    edit: (change: Partial<T>, stored: Partial<T>) => {
      const settled = Object.fromEntries(
        Object.entries(stored).filter(([name]) => !unsettled(name as keyof T)),
      ) as Partial<T>;
      setEdits((was) => without({ ...was, ...change }, settled));
    },
    // The hub has taken `sent`; what was typed since is still an edit.
    settle: (sent: Partial<T>) => {
      setEdits((was) => without(was, sent));
    },
    discard: () => {
      setEdits({});
    },
  };
}
