import { useId, useState } from "preact/hooks";

import { ConfirmBox, Leftover, refusedFields } from "../settings/channels";
import { Button, ErrorAlert, TextField, useAction } from "../ui";

const KIND_LINES: Record<string, string> = {
  docker_local: "Docker, on the hub",
  docker_agent: "Docker, through an agent",
  home_assistant: "Home Assistant",
};

export function kindLine(kind: string): string {
  return KIND_LINES[kind] ?? kind;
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
    <ConfirmBox title={`Network of ${props.name}`} onCancel={props.onCancel}>
      <form class="stack" noValidate onSubmit={submit}>
        <NetworkField
          value={value}
          known={props.known}
          error={errors.network}
          onInput={setValue}
        />
        <ErrorAlert message={error} />
        <Leftover errors={errors} shown={["network"]} />
        <div class="actions">
          <Button type="submit" primary disabled={busy}>
            Save network
          </Button>
          <Button quiet onClick={props.onCancel}>
            Cancel
          </Button>
        </div>
      </form>
    </ConfirmBox>
  );
}
