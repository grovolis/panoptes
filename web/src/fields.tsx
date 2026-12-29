// Apart from the shared pieces, since the frame and Today have no fields and
// those pieces are in every first load.
import type { ComponentChildren, JSX } from "preact";
import { useId } from "preact/hooks";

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
