// The owner's own words for why, kept in the issue's history; left empty, no
// reason is sent.
export function ReasonField(props: {
  value: string;
  onInput: (value: string) => void;
}) {
  return (
    <label class="reason-field">
      <span>Reason (optional)</span>
      <input
        class="input"
        type="text"
        maxLength={300}
        value={props.value}
        onInput={(event) => {
          props.onInput(event.currentTarget.value);
        }}
      />
    </label>
  );
}

export function reasonOf(value: string): string | undefined {
  const text = value.trim();
  return text === "" ? undefined : text;
}
