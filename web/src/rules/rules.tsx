import { Fragment } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api, ApiError } from "../api";
import type { Ref } from "../dashboard/dashboard";
import { clock, plural } from "../format";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { ruleState } from "../states";
import { StreamOptions, useSources } from "../streams";
import {
  Button,
  ErrorAlert,
  messageOf,
  PageHead,
  Panel,
  Select,
  State,
  TextField,
  useAction,
} from "../ui";

type Rule = {
  id: number;
  kind: string;
  value: string;
  stream: Ref | null;
  note: string | null;
  created_ms: number;
  problem: string | null;
  issue: { id: number; title: string } | null;
};

type Kind = "regex" | "stream";
type Field = "value" | "stream" | "note";

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; rules: Rule[] };

const KINDS: Record<string, string> = {
  regex: "Pattern",
  stream: "Whole stream",
  fingerprint: "Issue pattern",
  title: "Line title",
};

const PROBLEM = ruleState("problem");

// The hub's sentences that are about the stream or the note rather than the
// pattern, so that each goes under its own field.
const STREAM_PROBLEMS = new Set([
  "Choose the stream to ignore.",
  "No such stream.",
]);

function fieldOf(detail: string, kind: Kind): Field | null {
  if (STREAM_PROBLEMS.has(detail)) return "stream";
  if (detail.startsWith("Keep the note")) return "note";
  return kind === "regex" ? "value" : null;
}

function describe(rule: Rule): string {
  if (rule.kind === "regex" || rule.kind === "title") return rule.value;
  if (rule.kind === "fingerprint" && rule.issue !== null) {
    return rule.issue.title;
  }
  return `for ${rule.stream?.name ?? "a stream"}`;
}

function Matches(props: { rule: Rule }) {
  const { rule } = props;
  if (rule.kind === "regex") return <code class="mono">{rule.value}</code>;
  if (rule.kind === "stream") return <span>Every line</span>;
  // Written as the title of an issue's lines, with its placeholders.
  if (rule.kind === "title") return <Pattern text={rule.value} />;
  if (rule.issue !== null) {
    return (
      <Link href={`/issues/${String(rule.issue.id)}`}>
        <Pattern text={rule.issue.title} />
      </Link>
    );
  }
  return <span>The pattern of an issue no longer kept</span>;
}

function Confirm(props: {
  rule: Rule;
  busy: boolean;
  error: string | null;
  onDelete: () => void;
  onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      class="confirm"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <h3 id={id} ref={heading} tabIndex={-1}>
        Remove this rule?
      </h3>
      <p>What it ignores can raise issues again from the next run.</p>
      <ErrorAlert message={props.error} />
      <div class="actions">
        <Button primary disabled={props.busy} onClick={props.onDelete}>
          Remove the rule
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function Rules(props: {
  rules: Rule[];
  onDeleted: (id: number, text: string) => void;
}) {
  const [asking, setAsking] = useState<number | null>(null);
  const removal = useAction();
  const buttons = useRef(new Map<number, HTMLButtonElement>());

  function cancel() {
    const id = asking;
    setAsking(null);
    removal.setError(null);
    if (id !== null) buttons.current.get(id)?.focus();
  }

  function remove(rule: Rule) {
    void removal.run(async () => {
      let text = "The rule is removed.";
      try {
        await api("DELETE", `/api/ignore-rules/${String(rule.id)}`);
      } catch (caught) {
        // Deleted elsewhere meanwhile: the row goes all the same.
        if (!(caught instanceof ApiError && caught.status === 404))
          throw caught;
        text = "This rule had already been removed.";
      }
      setAsking(null);
      props.onDeleted(rule.id, text);
    });
  }

  return (
    <table class="rules stack-sm">
      <thead>
        <tr>
          <th scope="col">Kind</th>
          <th scope="col">Matches</th>
          <th scope="col">Stream</th>
          <th scope="col">Note</th>
          <th scope="col">Created</th>
          <th scope="col">
            <span class="sr">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {props.rules.map((rule) => (
          <Fragment key={rule.id}>
            <tr data-rule={rule.id}>
              <td class="kind">{KINDS[rule.kind] ?? rule.kind}</td>
              <td class="matches">
                <Matches rule={rule} />
                {rule.problem !== null && (
                  <span class="sub rule-problem">
                    <State mark={PROBLEM[0]}>{PROBLEM[1]}</State>
                    <span>{rule.problem}</span>
                  </span>
                )}
              </td>
              <td class="stream" data-label="Stream">
                {rule.stream?.name ?? "Every stream"}
              </td>
              <td class="note" data-label="Note">
                {rule.note}
              </td>
              <td class="created" data-label="Created">
                <time dateTime={new Date(rule.created_ms).toISOString()}>
                  {clock(rule.created_ms)}
                </time>
              </td>
              <td class="act">
                <button
                  ref={(el) => {
                    if (el === null) buttons.current.delete(rule.id);
                    else buttons.current.set(rule.id, el);
                  }}
                  type="button"
                  class="btn"
                  aria-label={`Remove the rule ${describe(rule)}`}
                  aria-expanded={asking === rule.id ? "true" : "false"}
                  onClick={() => {
                    if (asking === rule.id) {
                      cancel();
                    } else {
                      removal.setError(null);
                      setAsking(rule.id);
                    }
                  }}
                >
                  Remove
                </button>
              </td>
            </tr>
            {asking === rule.id && (
              <tr class="confirm-row">
                <td colSpan={6}>
                  <Confirm
                    rule={rule}
                    busy={removal.busy}
                    error={removal.error}
                    onDelete={() => {
                      remove(rule);
                    }}
                    onCancel={cancel}
                  />
                </td>
              </tr>
            )}
          </Fragment>
        ))}
      </tbody>
    </table>
  );
}

function Choice(props: {
  title: string;
  detail: string;
  checked: boolean;
  onChoose: () => void;
}) {
  const id = useId();
  return (
    <label class={props.checked ? "chosen" : undefined}>
      <input
        type="radio"
        name="rule-kind"
        checked={props.checked}
        aria-labelledby={`${id}-title`}
        aria-describedby={`${id}-detail`}
        onChange={props.onChoose}
      />
      <span>
        <b id={`${id}-title`}>{props.title}</b>
        <small id={`${id}-detail`}>{props.detail}</small>
      </span>
    </label>
  );
}

function AddRule(props: { onAdded: (resolved: number) => void }) {
  const sources = useSources();
  const [kind, setKind] = useState<Kind>("regex");
  const [value, setValue] = useState("");
  const [stream, setStream] = useState("");
  const [note, setNote] = useState("");
  const [errors, setErrors] = useState<Partial<Record<Field, string>>>({});
  const action = useAction();
  const streamId = useId();

  function submit() {
    setErrors({});
    void action.run(async () => {
      const body: Record<string, unknown> = { kind };
      if (kind === "regex") body.value = value;
      if (stream !== "") body.stream_id = Number(stream);
      if (note.trim() !== "") body.note = note.trim();
      let resolved = 0;
      try {
        resolved = (
          await api<{ resolved: number }>("POST", "/api/ignore-rules", body)
        ).resolved;
      } catch (caught) {
        const field =
          caught instanceof ApiError && caught.status === 422
            ? fieldOf(caught.detail, kind)
            : null;
        if (field === null) throw caught;
        setErrors({ [field]: caught instanceof ApiError ? caught.detail : "" });
        return;
      }
      setValue("");
      setNote("");
      props.onAdded(resolved);
    });
  }

  const streamError = errors.stream;
  return (
    <Panel title="Add a rule">
      <form
        class="body stack narrow-form"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (!action.busy) submit();
        }}
      >
        <fieldset class="choice">
          <legend class="sr">What to ignore</legend>
          <Choice
            title="Lines that match a pattern"
            detail="A regular expression, looked for anywhere in a log line."
            checked={kind === "regex"}
            onChoose={() => {
              setKind("regex");
              setErrors({});
            }}
          />
          <Choice
            title="Everything from one stream"
            detail="No issue is raised from this stream's logs. Its health is still watched."
            checked={kind === "stream"}
            onChoose={() => {
              setKind("stream");
              setErrors({});
            }}
          />
        </fieldset>
        {kind === "regex" && (
          <TextField
            label="Pattern"
            value={value}
            onInput={setValue}
            hint="Read as Python reads a regular expression, so it minds case unless it starts with (?i). At most 300 characters."
            {...(errors.value === undefined ? {} : { error: errors.value })}
          />
        )}
        <div class="field">
          <label for={streamId}>Stream</label>
          <Select
            id={streamId}
            value={stream}
            aria-invalid={streamError === undefined ? undefined : true}
            aria-describedby={
              streamError === undefined ? undefined : `${streamId}-error`
            }
            onChange={(event) => {
              setStream(event.currentTarget.value);
            }}
          >
            <option value="">
              {kind === "regex" ? "Every stream" : "Choose a stream"}
            </option>
            {sources !== null && <StreamOptions sources={sources} />}
          </Select>
          {streamError !== undefined && (
            <p id={`${streamId}-error`} class="field-error">
              {streamError}
            </p>
          )}
        </div>
        <TextField
          label="Note (optional)"
          value={note}
          onInput={setNote}
          hint="Why the rule is here, for whoever reads it later."
          {...(errors.note === undefined ? {} : { error: errors.note })}
        />
        <ErrorAlert message={action.error} />
        <div class="actions">
          <Button type="submit" primary disabled={action.busy}>
            Add the rule
          </Button>
        </div>
      </form>
    </Panel>
  );
}

export function IgnoreRules() {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [result, setResult] = useState<string | null>(null);
  const empty = useRef<HTMLParagraphElement>(null);
  const live = useRef(true);
  // Where the focus goes once a deleted rule's row has gone.
  const focusAfter = useRef<number | "empty" | null>(null);

  async function load(quiet = false) {
    if (!quiet) setShown({ kind: "loading" });
    try {
      const body = await api<{ rules: Rule[] }>("GET", "/api/ignore-rules");
      if (live.current) setShown({ kind: "shown", rules: body.rules });
    } catch (caught) {
      if (live.current && !quiet) {
        setShown({ kind: "failed", message: messageOf(caught) });
      }
    }
  }

  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, []);

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") {
      empty.current?.focus();
    } else {
      document
        .querySelector<HTMLButtonElement>(
          `.rules tr[data-rule="${String(target)}"] .act button`,
        )
        ?.focus();
    }
  });

  function deleted(id: number, text: string) {
    if (shown.kind !== "shown") return;
    const index = shown.rules.findIndex((r) => r.id === id);
    const rest = shown.rules.filter((r) => r.id !== id);
    const next = rest[index] ?? rest[index - 1];
    focusAfter.current = next === undefined ? "empty" : next.id;
    setShown({ kind: "shown", rules: rest });
    setResult(text);
  }

  return (
    <>
      <PageHead title="Ignore rules" />
      <p role="status" aria-live="polite" class="result notice ok">
        {result}
      </p>
      <div class="rules-page">
        <Panel title="Rules">
          {shown.kind === "loading" && (
            <p class="body muted">Reading the rules.</p>
          )}
          {shown.kind === "failed" && (
            <div class="body stack">
              <ErrorAlert message={shown.message} />
              <div class="actions">
                <Button
                  onClick={() => {
                    void load();
                  }}
                >
                  Try again
                </Button>
              </div>
            </div>
          )}
          {shown.kind === "shown" &&
            (shown.rules.length === 0 ? (
              <p ref={empty} class="body muted" tabIndex={-1}>
                No ignore rules yet.
              </p>
            ) : (
              <Rules rules={shown.rules} onDeleted={deleted} />
            ))}
        </Panel>
        <AddRule
          onAdded={(resolved) => {
            setResult(
              resolved === 0
                ? "Added."
                : `Added. It resolved ${plural(resolved, "open issue")}.`,
            );
            void load(true);
          }}
        />
      </div>
    </>
  );
}
