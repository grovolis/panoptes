import { Fragment } from "preact";
import { useId, useLayoutEffect, useRef, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { clock, count, dateOf, plural } from "../format";
import { Weigh, type Weighed } from "../issues/evidence";
import { StreamOptions, useSources } from "../streams";
import { Select, TextField } from "../fields";
import { Button, Chip, ErrorAlert, State, useAction } from "../ui";
import {
  Act,
  Confirm,
  daysAgo,
  Empty,
  Failed,
  Head,
  Panel,
  Reading,
  Table,
} from "./parts";
import { useRead } from "./read";
import { describe, kindWords, Matches, type Rule, ruleWhere } from "./rule";

// The candidate lines of the day's reads, and those of them a rule took.
export type Today = { candidates: number; ignored: number };

type Kind = "regex" | "stream";
type Field = "value" | "stream" | "note";

const DAY = 86_400_000;
// A rule that has matched nothing for this long is pointed out.
const QUIET_DAYS = 30;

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

// When the rule last took a line, or since when it has taken none.
function quietSince(rule: Rule): number {
  return rule.last_matched_ms ?? rule.counted_from_ms;
}

function quietDays(rule: Rule, now: number): number {
  return Math.floor((now - quietSince(rule)) / DAY);
}

// The sentence over the table: what the rules took of the day's candidate
// lines, and how many of them have stopped matching anything.
export function rulesSentence(
  today: Today | null,
  rules: Rule[],
  now: number,
): string {
  const parts: string[] = [];
  if (today !== null) {
    parts.push(
      today.candidates === 0
        ? "No candidate lines have been read today."
        : `Your rules took ${count(today.ignored)} of today’s ${plural(today.candidates, "candidate line")} out before anything was judged.`,
    );
  }
  const quiet = rules.filter((rule) => quietDays(rule, now) >= QUIET_DAYS);
  const [only] = quiet;
  if (quiet.length === 1 && only !== undefined) {
    parts.push(
      `One has matched nothing for ${plural(quietDays(only, now), "day")}.`,
    );
  } else if (quiet.length > 1) {
    parts.push(
      `${count(quiet.length)} have matched nothing for ${String(QUIET_DAYS)} days or more.`,
    );
  }
  return parts.join(" ");
}

function LastMatched(props: { rule: Rule; now: number }) {
  const { rule, now } = props;
  if (rule.last_matched_ms === null) {
    return <>{`Never, counted since ${dateOf(rule.counted_from_ms, now)}`}</>;
  }
  const words = daysAgo(rule.last_matched_ms, now);
  return (
    <time
      dateTime={new Date(rule.last_matched_ms).toISOString()}
      data-tip={clock(rule.last_matched_ms, now)}
    >
      {words.charAt(0).toUpperCase() + words.slice(1)}
    </time>
  );
}

function Rules(props: {
  rules: Rule[];
  now: number;
  onDeleted: (id: number, text: string) => void;
}) {
  const [asking, setAsking] = useState<number | null>(null);
  const removal = useAction();
  const buttons = useRef(new Map<number, HTMLButtonElement>());
  const most = Math.max(1, ...props.rules.map((rule) => rule.matches));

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
    <Table label="Ignore rules" class="tu-rules">
      <thead>
        <tr>
          <th scope="col">Ignores</th>
          <th scope="col">On</th>
          <th scope="col">Lines ignored</th>
          <th scope="col">Last matched</th>
          <th scope="col">Note</th>
          <th scope="col">
            <span class="sr">Actions</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {props.rules.map((rule) => (
          <Fragment key={rule.id}>
            <tr data-rule={rule.id}>
              <td class="tu-wide">
                <Chip>{kindWords(rule)}</Chip>
                <span class="tu-what">
                  <Matches rule={rule} />
                </span>
                {rule.problem !== null && (
                  <span class="tu-problem">
                    <State kind="needs">Problem</State>
                    <span>{rule.problem}</span>
                  </span>
                )}
              </td>
              <td>{ruleWhere(rule)}</td>
              <td>
                <div class="tu-meter">
                  <span>{count(rule.matches)}</span>
                  <span class="bullet" aria-hidden="true">
                    <i
                      style={{
                        width: `${String((rule.matches / most) * 100)}%`,
                      }}
                    />
                  </span>
                </div>
              </td>
              <td class="tu-quiet">
                <LastMatched rule={rule} now={props.now} />
              </td>
              <td class="tu-quiet">{rule.note}</td>
              <td class="tu-do">
                <Act
                  small
                  label={`Remove the rule ${describe(rule)}`}
                  expanded={asking === rule.id}
                  at={(el) => {
                    if (el === null) buttons.current.delete(rule.id);
                    else buttons.current.set(rule.id, el);
                  }}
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
                </Act>
              </td>
            </tr>
            {asking === rule.id && (
              <tr>
                <td colSpan={6}>
                  <Confirm
                    title="Remove this rule?"
                    action="Remove the rule"
                    busy={removal.busy}
                    error={removal.error}
                    onConfirm={() => {
                      remove(rule);
                    }}
                    onCancel={cancel}
                  >
                    What it ignores can raise issues again from the next run.
                  </Confirm>
                </td>
              </tr>
            )}
          </Fragment>
        ))}
      </tbody>
    </Table>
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
    <label>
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

function AddRule(props: {
  onAdded: (resolved: number) => void;
  onCancel: () => void;
}) {
  const sources = useSources();
  const [kind, setKind] = useState<Kind>("regex");
  const [value, setValue] = useState("");
  const [stream, setStream] = useState("");
  const [note, setNote] = useState("");
  const [errors, setErrors] = useState<Partial<Record<Field, string>>>({});
  const action = useAction();
  // What the form held when the owner asked what it matches.
  const [looked, setLooked] = useState<Weighed | null>(null);
  const streamId = useId();
  const named = stream === "" ? {} : { stream_id: Number(stream) };
  const wanted: Weighed | null =
    kind === "regex"
      ? value === ""
        ? null
        : { what: "rule", value, ...named }
      : stream === ""
        ? null
        : { what: "rule", ...named };
  // Typing goes on past an answer, which then is of another pattern. A whole
  // stream is chosen in one go, so it needs no asking.
  const weighed =
    kind === "stream"
      ? wanted
      : JSON.stringify(looked) === JSON.stringify(wanted)
        ? looked
        : null;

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
    <form
      class="inset tu-form"
      aria-label="Add a rule"
      noValidate
      onSubmit={(event) => {
        event.preventDefault();
        if (!action.busy) submit();
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <fieldset class="tu-choice">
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
      {kind === "regex" && weighed === null && (
        <div>
          <Button
            quiet
            disabled={wanted === null}
            onClick={() => {
              setLooked(wanted);
            }}
          >
            See what it matches
          </Button>
        </div>
      )}
      {weighed !== null && <Weigh of={weighed} />}
      <TextField
        label="Note (optional)"
        value={note}
        onInput={setNote}
        hint="Why the rule is here, for whoever reads it later."
        {...(errors.note === undefined ? {} : { error: errors.note })}
      />
      <ErrorAlert message={action.error} />
      <div class="tu-acts">
        <Button type="submit" primary disabled={action.busy}>
          Add the rule
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

// What is taken out before anything is judged: every rule with what it
// matches, where, how much it has taken and when it last did.
export function IgnoreRules(props: {
  today: Today | null;
  onChanged?: () => void;
}) {
  const [result, setResult] = useState<string | null>(null);
  const [adding, setAdding] = useState(false);
  const { shown, load, change } = useRead<{ rules: Rule[] }>(
    "/api/ignore-rules",
    adding,
  );
  const empty = useRef<HTMLParagraphElement>(null);
  const addButton = useRef<HTMLButtonElement | null>(null);
  // Where the focus goes once a deleted rule's row has gone.
  const focusAfter = useRef<number | "empty" | "add" | null>(null);
  const now = Date.now();

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") {
      empty.current?.focus();
    } else if (target === "add") {
      addButton.current?.focus();
    } else {
      document
        .querySelector<HTMLButtonElement>(
          `.tu-rules tr[data-rule="${String(target)}"] .tu-do button`,
        )
        ?.focus();
    }
  });

  const rules = shown.kind === "shown" ? shown.data.rules : null;

  function deleted(id: number, text: string) {
    if (rules === null) return;
    const index = rules.findIndex((r) => r.id === id);
    const rest = rules.filter((r) => r.id !== id);
    const next = rest[index] ?? rest[index - 1];
    focusAfter.current = next === undefined ? "empty" : next.id;
    change(() => ({ rules: rest }));
    setResult(text);
    props.onChanged?.();
  }

  return (
    <section class="tuning" aria-label="Ignore rules">
      <Head
        title="Ignore rules"
        note={<>{rulesSentence(props.today, rules ?? [], now)}</>}
      >
        <Act
          primary
          expanded={adding}
          at={(el) => {
            addButton.current = el;
          }}
          onClick={() => {
            setAdding(!adding);
          }}
        >
          Add a rule
        </Act>
      </Head>
      <Panel>
        <p role="status" aria-live="polite" class="tu-result">
          {result}
        </p>
        {adding && (
          <AddRule
            onAdded={(resolved) => {
              setResult(
                resolved === 0
                  ? "Added."
                  : `Added. It resolved ${plural(resolved, "open issue")}.`,
              );
              focusAfter.current = "add";
              setAdding(false);
              void load("live");
              props.onChanged?.();
            }}
            onCancel={() => {
              focusAfter.current = "add";
              setAdding(false);
            }}
          />
        )}
        {shown.kind === "loading" && <Reading>Reading the rules.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {rules !== null &&
          (rules.length === 0 ? (
            <Empty title="No ignore rules yet." at={empty}>
              Add one here, or ignore a pattern from its issue.
            </Empty>
          ) : (
            <Rules rules={rules} now={now} onDeleted={deleted} />
          ))}
      </Panel>
    </section>
  );
}
