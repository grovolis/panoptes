import type { ComponentChildren, RefObject } from "preact";
import { useId, useState } from "preact/hooks";

import { Cells } from "../dashboard/lanes";
import type { Lane } from "../dashboard/hosts";
import { hostInitials } from "../dashboard/tiles";
import { ago, clock, dateOf } from "../format";
import { Link } from "../router";
import { ConfirmBox, Leftover, refusedFields } from "../settings/channels";
import {
  Button,
  ErrorAlert,
  type Mark,
  State,
  TextField,
  useAction,
} from "../ui";

const KIND_LINES: Record<string, string> = {
  docker_local: "Docker, on the hub",
  docker_agent: "Docker, through an agent",
  home_assistant: "Home Assistant",
};

export function kindLine(kind: string): string {
  return KIND_LINES[kind] ?? kind;
}

// What every row of the page knows about its host beyond the source itself.
export type RowContext = {
  lane: Lane | undefined;
  words: [Mark, string];
  // When the host was last read; undefined while the hub has not said.
  lastRead: number | null | undefined;
  // The networks already used, offered when one is changed.
  networks: string[];
  now: number;
};

function learningText(until: number, now: number): string | null {
  if (until <= 0) return null;
  return until > now
    ? `Until ${dateOf(until, now)}`
    : `Finished on ${dateOf(until, now)}`;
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

// One host on the Hosts page: its name, lane and words, and a button that
// opens it in place to its details and the actions its kind allows.
export function HostFrame(props: {
  source: {
    id: number;
    kind: string;
    name: string;
    network: string | null;
    state: string;
    error: string | null;
    learning_until_ms: number;
  };
  context: RowContext;
  open: boolean;
  // A host waiting for pairing opens at its next step, so its button says so.
  waiting?: boolean;
  toggleRef: RefObject<HTMLButtonElement | null>;
  onToggle: () => void;
  details: [string, ComponentChildren][];
  actions: ComponentChildren;
  children?: ComponentChildren;
}) {
  const { source, context } = props;
  const id = useId();
  const [mark, word] = context.words;
  const waiting = props.waiting === true;
  const learning = learningText(source.learning_until_ms, context.now);
  const details: [string, ComponentChildren][] = [
    ...props.details,
    ["Network", source.network ?? "None"],
  ];
  if (context.lastRead !== undefined) {
    details.push([
      "Last read",
      context.lastRead === null
        ? "Not read yet"
        : `${clock(context.lastRead, context.now)}, ${ago(context.lastRead, context.now)}`,
    ]);
  }
  if (learning !== null) details.push(["Learning", learning]);
  return (
    <li class="host-item">
      <div class="hrow">
        <span class="name">
          <span class="tile" aria-hidden="true">
            {hostInitials(source.name)}
          </span>
          <span class="who">
            <Link href={`/hosts/${String(source.id)}`} title={source.name}>
              {source.name}
            </Link>
            <span class="k">{kindLine(source.kind)}</span>
          </span>
        </span>
        {context.lane === undefined ? (
          <span class="cells-gap" />
        ) : (
          <Cells lane={context.lane} />
        )}
        <span class="say">
          <State mark={mark}>{word}</State>
        </span>
        <span class="act">
          <button
            ref={props.toggleRef}
            type="button"
            class="btn"
            aria-expanded={props.open ? "true" : "false"}
            aria-controls={props.open ? id : undefined}
            aria-label={
              props.open
                ? `Close ${source.name}`
                : waiting
                  ? `Continue pairing ${source.name}`
                  : `Manage ${source.name}`
            }
            onClick={props.onToggle}
          >
            {props.open ? "Close" : waiting ? "Continue" : "Manage"}
          </button>
        </span>
      </div>
      {props.open && (
        <div class="hrow-open" id={id}>
          {source.error !== null && (
            <p
              class={
                source.state === "unreachable" ? "hrow-err down" : "hrow-err"
              }
            >
              {source.error}
            </p>
          )}
          <dl>
            {details.map(([term, value]) => (
              <div key={term}>
                <dt>{term}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <div class="hrow-do">{props.actions}</div>
          <div class="hrow-boxes">{props.children}</div>
        </div>
      )}
    </li>
  );
}
