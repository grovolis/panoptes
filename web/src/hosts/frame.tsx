import type { ComponentChildren, RefObject } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { Leftover, refusedFields } from "../settings/channels";
import { TextField } from "../fields";
import { Button, ErrorAlert, useAction } from "../ui";

const KIND_LINES: Record<string, string> = {
  docker_local: "Docker, on the hub",
  docker_agent: "Docker, through an agent",
  home_assistant: "Home Assistant",
};

export function kindLine(kind: string): string {
  return KIND_LINES[kind] ?? kind;
}

// What a button of the pane opens under it: a form, or a question before
// something is removed. It takes the focus when it opens, and Escape closes
// it without closing the pane it is in.
export function Box(props: {
  title: string;
  children?: ComponentChildren;
  onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      class="hs-box"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        // Taken here, so that the pane's own Escape leaves it open.
        event.preventDefault();
        props.onCancel();
      }}
    >
      <h4 id={id} ref={heading} tabIndex={-1}>
        {props.title}
      </h4>
      {props.children}
    </div>
  );
}

// A button of the pane, named in full for a screen reader, which may open a
// box under it.
export function ActButton(props: {
  label: string;
  children: string;
  expanded?: boolean;
  disabled?: boolean;
  // For the one action the host's state asks for.
  primary?: boolean;
  buttonRef?: RefObject<HTMLButtonElement | null>;
  onClick: () => void;
}) {
  return (
    <button
      ref={props.buttonRef}
      type="button"
      class={props.primary === true ? "btn primary" : "btn"}
      aria-label={props.label}
      aria-expanded={
        props.expanded === undefined
          ? undefined
          : props.expanded
            ? "true"
            : "false"
      }
      aria-disabled={props.disabled === true ? "true" : undefined}
      onClick={() => {
        if (props.disabled !== true) props.onClick();
      }}
    >
      {props.children}
    </button>
  );
}

export function NetworkField(props: {
  value: string;
  known: string[];
  onInput: (value: string) => void;
  error?: string;
}) {
  const id = useId();
  return (
    <>
      <TextField
        label="Network"
        value={props.value}
        list={`${id}-networks`}
        hint="A label of your own, such as Office, that groups the hosts. Leave it empty for none."
        error={props.error}
        onInput={props.onInput}
      />
      <datalist id={`${id}-networks`}>
        {props.known.map((network) => (
          <option key={network} value={network} />
        ))}
      </datalist>
    </>
  );
}

// The networks the hosts use, each once, in the order a person reads them.
export function knownNetworks(sources: { network: string | null }[]): string[] {
  const found = new Set<string>();
  for (const source of sources) {
    if (source.network !== null && source.network !== "") {
      found.add(source.network);
    }
  }
  return [...found].sort((a, b) =>
    a.localeCompare(b, "en-GB", { numeric: true }),
  );
}

export function NetworkBox(props: {
  name: string;
  network: string | null;
  known: string[];
  onSave: (network: string | null) => Promise<void>;
  onCancel: () => void;
}) {
  const [value, setValue] = useState(props.network ?? "");
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    setErrors({});
    const given = value.trim();
    void run(async () => {
      try {
        await props.onSave(given === "" ? null : given);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
    });
  }

  return (
    <Box title={`Network of ${props.name}`} onCancel={props.onCancel}>
      <form class="hs-form" noValidate onSubmit={submit}>
        <NetworkField
          value={value}
          known={props.known}
          error={errors.network}
          onInput={setValue}
        />
        <ErrorAlert message={error} />
        <Leftover errors={errors} shown={["network"]} />
        <div class="hs-acts">
          <Button type="submit" primary disabled={busy}>
            Save network
          </Button>
          <Button quiet onClick={props.onCancel}>
            Cancel
          </Button>
        </div>
      </form>
    </Box>
  );
}
