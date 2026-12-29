import { type ComponentChildren, type JSX, toChildArray } from "preact";
import {
  useContext,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { ApiError } from "./api";
import { PasskeyError } from "./auth/passkey-error";
import { count } from "./format";
import { Link } from "./router";
import { NeedsContext, tabTitle } from "./tab";
import { useToast } from "./toast";

// Checked in the page, since the API takes the new password once.
export const PASSWORDS_DIFFER = "The two passwords differ.";

export function useTitle(title: string) {
  const needs = useContext(NeedsContext);
  useLayoutEffect(() => {
    document.title = tabTitle(title, needs);
  }, [title, needs]);
}

export function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.detail;
  // Worded by the page, from a refusal by the browser that the hub never saw.
  if (error instanceof PasskeyError) return error.message;
  return "The hub could not be reached. Check the connection and try again.";
}

// One request at a time for a form: whether it is busy, and the sentence the
// hub gave if it was refused.
export function useAction() {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError(messageOf(caught));
    } finally {
      setBusy(false);
    }
  }
  return { busy, error, setError, run };
}

export function ErrorAlert({ message }: { message: string | null }) {
  if (message === null) return null;
  return (
    <p role="alert" class="error">
      {message}
    </p>
  );
}

type TextFieldProps = {
  label: string;
  value: string;
  onInput: (value: string) => void;
  type?: "text" | "password" | "number" | "time";
  autocomplete?: string;
  inputmode?: "numeric" | "decimal" | "text";
  hint?: string;
  error?: string;
  placeholder?: string;
  min?: number;
  max?: number;
  step?: number | "any";
  required?: boolean;
  // A code to type from another screen, set large and spaced for reading by eye.
  code?: boolean;
  // The id of a datalist of suggestions.
  list?: string;
};

export function TextField(props: TextFieldProps) {
  const id = useId();
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const described = [
    props.hint === undefined ? "" : hintId,
    props.error === undefined ? "" : errorId,
  ]
    .filter(Boolean)
    .join(" ");
  const common = {
    id,
    class: props.code === true ? "input code-input" : "input",
    value: props.value,
    placeholder: props.placeholder,
    required: props.required ?? false,
    autocomplete: props.autocomplete,
    inputmode: props.inputmode,
    list: props.list,
    spellcheck: false,
    autocapitalize: "off" as const,
    // Recovery codes and user names are not words; Safari on a phone would correct them.
    autocorrect: "off",
    "aria-invalid": props.error === undefined ? undefined : true,
    "aria-describedby": described === "" ? undefined : described,
    onInput: (event: { currentTarget: HTMLInputElement }) => {
      props.onInput(event.currentTarget.value);
    },
  };
  return (
    <div class="field">
      <label for={id}>{props.label}</label>
      {props.type === "number" ? (
        <input
          {...common}
          type="number"
          min={props.min}
          max={props.max}
          step={props.step}
        />
      ) : props.type === "time" ? (
        // Whole minutes, so that the value is HH:MM and no seconds are offered.
        <input {...common} type="time" step={60} />
      ) : props.type === "password" ? (
        <input {...common} type="password" />
      ) : (
        <input {...common} type="text" />
      )}
      {props.hint !== undefined && (
        <p id={hintId} class="hint">
          {props.hint}
        </p>
      )}
      {props.error !== undefined && (
        <p id={errorId} class="field-error">
          {props.error}
        </p>
      )}
    </div>
  );
}

// The one select of the app. Its chevron is drawn by the box around it, since
// a select has no pseudo-elements of its own; `inline` sets it in a sentence.
export function Select({
  inline,
  children,
  ...rest
}: JSX.IntrinsicElements["select"] & { inline?: boolean }) {
  return (
    <span class={inline === true ? "pick-box" : "select-box"}>
      <select {...rest} class={inline === true ? "pick" : "select"}>
        {children}
      </select>
    </span>
  );
}

export function SelectField(props: {
  label: string;
  value: string;
  options: [string, string][];
  onChange: (value: string) => void;
  hint?: string;
  error?: string;
  // Fixed where something else already points at the field.
  id?: string;
  // Shown between the select and its hint.
  children?: ComponentChildren;
}) {
  const generated = useId();
  const id = props.id ?? generated;
  const hintId = `${id}-hint`;
  const errorId = `${id}-error`;
  const described = [
    props.hint === undefined ? "" : hintId,
    props.error === undefined ? "" : errorId,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <div class="field">
      <label for={id}>{props.label}</label>
      <Select
        id={id}
        value={props.value}
        aria-invalid={props.error === undefined ? undefined : true}
        aria-describedby={described === "" ? undefined : described}
        onChange={(event) => {
          props.onChange(event.currentTarget.value);
        }}
      >
        {props.options.map(([value, words]) => (
          <option key={value} value={value}>
            {words}
          </option>
        ))}
      </Select>
      {props.children}
      {props.hint !== undefined && (
        <p id={hintId} class="hint">
          {props.hint}
        </p>
      )}
      {props.error !== undefined && (
        <p id={errorId} class="field-error">
          {props.error}
        </p>
      )}
    </div>
  );
}

export function Button(props: {
  children: ComponentChildren;
  onClick?: () => void;
  type?: "button" | "submit";
  disabled?: boolean;
  primary?: boolean;
  quiet?: boolean;
  // Fills the width of its form, as the one button of a card does.
  block?: boolean;
  icon?: JSX.Element;
}) {
  const disabled = props.disabled ?? false;
  const variant =
    (props.primary === true
      ? " primary"
      : props.quiet === true
        ? " quiet"
        : "") + (props.block === true ? " block" : "");
  // aria-disabled rather than disabled, so that a button that was just
  // pressed keeps the focus while its form is busy.
  return (
    <button
      type={props.type ?? "button"}
      class={`btn${variant}`}
      aria-disabled={disabled ? "true" : undefined}
      onClick={(event) => {
        if (disabled) {
          event.preventDefault();
          return;
        }
        props.onClick?.();
      }}
    >
      {props.icon}
      {props.children}
    </button>
  );
}

// A chip's words in one box, which is what an ellipsis needs, with a mark, an
// icon or a figure in bold beside it as an item of its own.
function chipParts(children: ComponentChildren): ComponentChildren[] {
  const parts: ComponentChildren[] = [];
  let words = "";
  function close() {
    if (words.trim() !== "") parts.push(<span>{words}</span>);
    words = "";
  }
  for (const child of toChildArray(children)) {
    if (typeof child === "string" || typeof child === "number") {
      words += String(child);
    } else {
      close();
      parts.push(child);
    }
  }
  close();
  return parts;
}

// A fact, or a choice that is on or off. With `href` it is a link, with
// `onClick` a button, else plain words.
export function Chip(props: {
  tone?: "amber" | "green";
  pressed?: boolean;
  href?: string;
  onClick?: () => void;
  // The id of what says more of a link.
  describedBy?: string;
  children: ComponentChildren;
}) {
  const look = `chip${props.tone === undefined ? "" : ` ${props.tone}`}${props.pressed === true ? " on" : ""}`;
  const parts = chipParts(props.children);
  if (props.href !== undefined) {
    return (
      <Link class={look} href={props.href} aria-describedby={props.describedBy}>
        {parts}
      </Link>
    );
  }
  if (props.onClick !== undefined) {
    return (
      <button
        type="button"
        class={look}
        aria-pressed={props.pressed}
        onClick={props.onClick}
      >
        {parts}
      </button>
    );
  }
  return <span class={look}>{parts}</span>;
}

// A round button that holds only an icon; `label` is its accessible name.
export function RoundButton(props: {
  label: string;
  onClick?: () => void;
  // Floating over what passes under it.
  glass?: boolean;
  // The keys that do the same, for assistive technology.
  keys?: string;
  // Whether the dialog it opens is open, for one that opens a dialog.
  dialogOpen?: boolean;
  children: ComponentChildren;
}) {
  return (
    <button
      type="button"
      class={props.glass === true ? "round glass" : "round"}
      aria-label={props.label}
      aria-keyshortcuts={props.keys}
      aria-haspopup={props.dialogOpen === undefined ? undefined : "dialog"}
      aria-expanded={props.dialogOpen}
      onClick={props.onClick}
    >
      {props.children}
    </button>
  );
}

// The square that stands at the head of a pane, a row or a thing that needs
// the owner, holding an icon or a state's mark.
export function Emblem(props: {
  tone?: "amber";
  small?: boolean;
  children: ComponentChildren;
}) {
  return (
    <span
      class={`emblem${props.tone === undefined ? "" : ` ${props.tone}`}${props.small === true ? " small" : ""}`}
    >
      {props.children}
    </span>
  );
}

// The foot of a settings form. "Changed" is against what the hub last said,
// so the sentence turns back once a save has taken.
export function SaveBar(props: {
  changed: boolean;
  busy: boolean;
  saved: boolean;
  label?: string;
}) {
  const sentence = props.changed
    ? "You have unsaved changes."
    : props.saved
      ? "Saved."
      : "Nothing has changed yet.";
  return (
    <div class="save-bar">
      <Button type="submit" primary disabled={props.busy}>
        {props.label ?? "Save changes"}
      </Button>
      <p role="status" aria-live="polite">
        {sentence}
      </p>
    </div>
  );
}

// What a thing asks of the owner: it needs them, it is serious or out of
// reach, it is going on as usual, it has gone quiet, it was set aside, or it
// is resolved or fine.
export type Kind =
  "needs" | "serious" | "ongoing" | "quiet" | "aside" | "resolved" | "ok";

// What a block shows until its first answer lands: still shapes at about the
// height it will have, so that nothing under it moves when the answer comes.
// A screen reader hears the words once, and the shapes not at all; a block
// held beside another that already says it is being read is given none.
export function Held(props: {
  words?: string;
  count: number;
  // Lines of a sentence, or the rows of a list or a table.
  shape: "line" | "row";
  class?: string;
}) {
  return (
    <div
      class={`held held-${props.shape}${props.class === undefined ? "" : ` ${props.class}`}`}
      {...(props.words === undefined
        ? { "aria-hidden": "true" }
        : { "aria-busy": "true" })}
    >
      {props.words !== undefined && (
        <span class="sr" role="status">
          {props.words}
        </span>
      )}
      {Array.from({ length: props.count }, (_, at) => (
        <span key={at} class="held-shape" aria-hidden="true" />
      ))}
    </div>
  );
}

// The word carries the state; the mark's shape and colour repeat it for the
// eye, so it is hidden from assistive technology.
export function State(props: { children: string; kind: Kind }) {
  return (
    <span class={`state s-${props.kind}`}>
      <i class="mark" aria-hidden="true" />
      {props.children}
    </span>
  );
}

// A choice of a few, one of them pressed: a group of toggle buttons, named
// for what they choose between. With `again`, pressing the pressed one is
// passed on too, for a choice that reads again from now, as a period does.
// Those in `off` cannot be chosen for now; the page says why beside the
// group.
export function Seg<T extends string>(props: {
  label: string;
  value: T;
  options: readonly (readonly [T, string])[];
  off?: readonly T[];
  onChange: (value: T) => void;
  again?: boolean;
}) {
  return (
    <div class="seg" role="group" aria-label={props.label}>
      {props.options.map(([value, words]) => (
        <button
          key={value}
          type="button"
          aria-pressed={value === props.value}
          disabled={props.off?.includes(value) === true}
          onClick={() => {
            // Held here as well: a click sent by a script reaches a disabled
            // button.
            if (props.off?.includes(value) === true) return;
            if (value !== props.value || props.again === true)
              props.onChange(value);
          }}
        >
          {words}
        </button>
      ))}
    </div>
  );
}

export type Tab = {
  href: string;
  label: string;
  count?: number;
  // The count is of what needs the owner, and is set on the amber.
  hot?: boolean;
};

// The width of the fade at an edge of a row of tabs that goes on, as the
// stylesheet draws it; a tab under it is not counted as in view.
const FADE = 32;

type More = "before" | "after" | "both" | undefined;

// At which edge a row that scrolls sideways has more to show, followed as it
// scrolls and as the window changes.
function useMore(row: { current: HTMLElement | null }): {
  edge: More;
  measure: () => void;
} {
  const [edge, setEdge] = useState<More>(undefined);
  function measure() {
    const nav = row.current;
    if (nav === null) return;
    const before = nav.scrollLeft > 1;
    const after = nav.scrollLeft + nav.clientWidth < nav.scrollWidth - 1;
    setEdge(
      before && after
        ? "both"
        : before
          ? "before"
          : after
            ? "after"
            : undefined,
    );
  }
  useLayoutEffect(measure, []);
  useEffect(() => {
    window.addEventListener("resize", measure);
    return () => {
      window.removeEventListener("resize", measure);
    };
  }, []);
  return { edge, measure };
}

// The parts of a page, each at its own address, so that one can be linked to
// and the back button moves between them.
export function Tabs(props: { label: string; tabs: Tab[]; current: string }) {
  const row = useRef<HTMLElement>(null);
  const more = useMore(row);

  // Moved by hand rather than with scrollIntoView, which would scroll the page
  // up or down to the tabs as well.
  useLayoutEffect(() => {
    const nav = row.current;
    if (nav === null) return;
    const tab = nav.querySelector('[aria-current="page"]');
    if (tab === null) return;
    const room = nav.getBoundingClientRect();
    const box = tab.getBoundingClientRect();
    const end = nav.scrollWidth - nav.clientWidth;
    const fadeBefore = nav.scrollLeft > 0 ? FADE : 0;
    const fadeAfter = nav.scrollLeft < end ? FADE : 0;
    if (
      box.left >= room.left + fadeBefore &&
      box.right <= room.right - fadeAfter
    ) {
      return;
    }
    const by = box.left + box.width / 2 - (room.left + room.width / 2);
    nav.scrollLeft = Math.min(end, Math.max(0, nav.scrollLeft + by));
    more.measure();
  }, [props.current]);

  return (
    <nav
      class="tabs"
      aria-label={props.label}
      ref={row}
      data-more={more.edge}
      onScroll={more.measure}
    >
      {props.tabs.map((tab) => (
        <Link
          key={tab.href}
          href={tab.href}
          aria-current={tab.href === props.current ? "page" : undefined}
        >
          {tab.label}
          {tab.count !== undefined && (
            <span class={tab.hot === true && tab.count > 0 ? "n hot" : "n"}>
              {count(tab.count)}
            </span>
          )}
        </Link>
      ))}
    </nav>
  );
}

const CANNOT_COPY =
  "This page cannot copy. Select the text and copy it yourself.";

// With `copied`, the outcome is a toast, whose sentence that is, and the
// button has no status of its own beside it.
export function CopyButton(props: {
  // A function reads the text only when pressed, for text the page keeps in a
  // field rather than in its state.
  text: string | (() => string);
  label: string;
  copied?: string;
  icon?: JSX.Element;
  quiet?: boolean;
}) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const toast = useToast();
  async function copy() {
    try {
      await navigator.clipboard.writeText(
        typeof props.text === "function" ? props.text() : props.text,
      );
      if (props.copied === undefined) setState("copied");
      else toast(props.copied);
    } catch {
      // No clipboard on a page served over plain HTTP from another machine.
      if (props.copied === undefined) setState("failed");
      else toast(CANNOT_COPY);
    }
  }
  return (
    <>
      <Button
        icon={props.icon}
        quiet={props.quiet}
        onClick={() => {
          void copy();
        }}
      >
        {props.label}
      </Button>
      {state === "copied" && (
        <span role="status" class="inline-status">
          Copied
        </span>
      )}
      {state === "failed" && (
        <span role="status" class="inline-status">
          {CANNOT_COPY}
        </span>
      )}
    </>
  );
}
