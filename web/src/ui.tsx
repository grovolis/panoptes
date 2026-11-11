import type { ComponentChildren } from "preact";
import { useId, useState } from "preact/hooks";

import { ApiError } from "./api";

// Checked in the page, since the API takes the new password once.
export const PASSWORDS_DIFFER = "The two passwords differ.";

export function messageOf(error: unknown): string {
  if (error instanceof ApiError) return error.detail;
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
  type?: "text" | "password" | "number";
  autocomplete?: string;
  inputmode?: "numeric" | "decimal" | "text";
  hint?: string;
  error?: string;
  min?: number;
  max?: number;
  step?: number | "any";
  required?: boolean;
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
    value: props.value,
    required: props.required ?? false,
    autocomplete: props.autocomplete,
    inputmode: props.inputmode,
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

export function Button(props: {
  children: ComponentChildren;
  onClick?: () => void;
  type?: "button" | "submit";
  disabled?: boolean;
  primary?: boolean;
}) {
  return (
    <button
      type={props.type ?? "button"}
      class={props.primary === true ? "primary" : undefined}
      disabled={props.disabled ?? false}
      onClick={props.onClick}
    >
      {props.children}
    </button>
  );
}

export function CopyButton(props: { text: string; label: string }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  async function copy() {
    try {
      await navigator.clipboard.writeText(props.text);
      setState("copied");
    } catch {
      // No clipboard on a page served over plain HTTP from another machine.
      setState("failed");
    }
  }
  return (
    <>
      <Button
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
          This page cannot copy. Select the text and copy it yourself.
        </span>
      )}
    </>
  );
}
