import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { useToast } from "../toast";
import { Select } from "../fields";
import { ErrorAlert, messageOf, Seg } from "../ui";
import {
  cadencesFor,
  cadenceWords,
  type Choice,
  fromNow,
  isTimed,
  type Loud,
  MAX_WATCH_REASON,
  NEW_CHOICE,
  type Option,
  optionWords,
  type Scope,
  WAITS,
  waitWords,
  type Watch,
  watchedWords,
  withCadence,
  withLoud,
  wouldWords,
} from "../watch";
import type { IssueRow } from "./issue";

const LOUDNESS: readonly (readonly [Loud, string])[] = [
  ["alert", "Alert"],
  ["digest", "Digest"],
];

// The body the hub takes for a choice: a reason left empty is none.
export function choiceBody(choice: Choice): Record<string, unknown> {
  const reason = choice.reason.trim();
  return {
    loud: choice.loud,
    cadence: choice.cadence,
    every_minutes: choice.every_minutes,
    through_quiet: choice.through_quiet,
    ...(reason === "" ? {} : { reason }),
  };
}

// How loud, how often and why: everything about a watch but how wide, which
// the issue's sheet asks first and a watch on the Tuning page keeps.
export function WatchChoices(props: {
  choice: Choice;
  onChange: (choice: Choice) => void;
}) {
  const { choice } = props;
  const often = useId();
  const wait = useId();
  const reason = useId();
  const reasonHint = useId();
  return (
    <>
      <div class="iss-watch-row">
        <span class="iss-watch-label" aria-hidden="true">
          How loud
        </span>
        <Seg
          label="How loud"
          value={choice.loud}
          options={LOUDNESS}
          onChange={(loud) => {
            props.onChange(withLoud(choice, loud));
          }}
        />
      </div>
      <div class="iss-watch-often">
        <label for={often}>How often</label>
        <Select
          id={often}
          value={choice.cadence}
          onChange={(event) => {
            props.onChange(
              withCadence(
                choice,
                event.currentTarget.value as Choice["cadence"],
              ),
            );
          }}
        >
          {cadencesFor(choice.loud).map((cadence) => (
            <option key={cadence} value={cadence}>
              {cadenceWords(cadence)}
            </option>
          ))}
        </Select>
        {isTimed(choice.cadence) && (
          // Kept together, so that the wait never wraps away from its label.
          <span class="iss-watch-wait">
            <label for={wait}>
              {choice.cadence === "again" ? "Every" : "After"}
            </label>
            <Select
              id={wait}
              value={String(choice.every_minutes)}
              onChange={(event) => {
                props.onChange({
                  ...choice,
                  every_minutes: Number(event.currentTarget.value),
                });
              }}
            >
              {WAITS[choice.cadence].map((minutes) => (
                <option key={minutes} value={String(minutes)}>
                  {waitWords(minutes)}
                </option>
              ))}
            </Select>
          </span>
        )}
      </div>
      {choice.loud === "alert" && (
        <label class="iss-watch-check">
          <input
            type="checkbox"
            checked={choice.through_quiet}
            onChange={(event) => {
              props.onChange({
                ...choice,
                through_quiet: event.currentTarget.checked,
              });
            }}
          />
          Even during quiet hours
        </label>
      )}
      <div class="iss-reason">
        <label for={reason}>Why it matters (optional)</label>
        <textarea
          id={reason}
          class="input"
          rows={2}
          maxLength={MAX_WATCH_REASON}
          aria-describedby={reasonHint}
          value={choice.reason}
          onInput={(event) => {
            props.onChange({ ...choice, reason: event.currentTarget.value });
          }}
        />
        <small id={reasonHint} class="iss-watch-hint">
          Panoptes may suggest a fact from this later, for you to accept, so
          that it judges new issues like this one the same way.
        </small>
      </div>
    </>
  );
}

type Offered = { options: Option[]; watches: Watch[] };

// "Watch this": tell Panoptes how to tell you about an issue from now on.
// It asks how loud, how wide and how often, says in one sentence what will
// happen, and sends nothing at once. Escape takes it back.
export function WatchPanel(props: {
  issue: IssueRow;
  id?: string;
  onDone: () => void;
  onCancel: () => void;
}) {
  const { issue } = props;
  const heading = useRef<HTMLHeadingElement>(null);
  const headingId = useId();
  const radio = useId();
  const [offered, setOffered] = useState<Offered | null>(null);
  const [scope, setScope] = useState<Scope>("issue");
  const [choice, setChoice] = useState<Choice>(NEW_CHOICE);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);
  const toast = useToast();

  useEffect(() => {
    heading.current?.focus();
    live.current = true;
    const controller = new AbortController();
    api<Offered>(
      "GET",
      `/api/issues/${String(issue.id)}/watch`,
      undefined,
      controller.signal,
    ).then(
      (body) => {
        setOffered(body);
      },
      (caught: unknown) => {
        if (!controller.signal.aborted) setError(messageOf(caught));
      },
    );
    return () => {
      live.current = false;
      controller.abort();
    };
  }, [issue.id]);

  const host = issue.source.name;
  const service = issue.stream?.name ?? null;
  const picked = offered?.options.find((option) => option.scope === scope);

  async function watch() {
    if (busy || picked === undefined) return;
    setBusy(true);
    setError(null);
    try {
      await api<Watch>("POST", "/api/watches", {
        issue_id: issue.id,
        scope,
        ...choiceBody(choice),
      });
      if (!live.current) return;
      toast("Watching it. Change it under Tuning, Watches.");
      props.onDone();
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
    } finally {
      if (live.current) setBusy(false);
    }
  }

  return (
    <div
      id={props.id}
      class="iss-ask iss-watch"
      role="group"
      aria-labelledby={headingId}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        props.onCancel();
      }}
    >
      <h3 id={headingId} ref={heading} tabIndex={-1}>
        Watch this
      </h3>
      <p>
        Say how Panoptes should tell you about this from now on. It only ever
        tells you more than it would by itself, and sends nothing now.
      </p>
      {offered !== null && offered.watches.length > 0 && (
        <p>
          Already watched:{" "}
          {offered.watches.map((watch) => watchedWords(watch)).join("; ")}.
        </p>
      )}
      {offered === null && error === null && (
        <p>Reading the ways to watch it.</p>
      )}
      {offered !== null && (
        <>
          <fieldset class="iss-watch-wide">
            <legend>How wide</legend>
            {offered.options.map((option) => {
              const words = optionWords(option, host, service);
              return (
                <label
                  key={option.scope}
                  class={option.scope === scope ? "picked" : undefined}
                >
                  <input
                    type="radio"
                    name={radio}
                    checked={option.scope === scope}
                    onChange={() => {
                      setScope(option.scope);
                    }}
                  />
                  <span>
                    <b>{words.title}</b>
                    <small>{words.detail}</small>
                  </span>
                </label>
              );
            })}
          </fieldset>
          {picked !== undefined && wouldWords(picked) !== null && (
            <p>{wouldWords(picked)}</p>
          )}
          <WatchChoices choice={choice} onChange={setChoice} />
          {picked !== undefined && (
            <p class="iss-watch-now">
              {fromNow(scope, picked.title, host, service, choice)}
            </p>
          )}
        </>
      )}
      <ErrorAlert message={error} />
      <div class="iss-acts">
        {/* Drawn as the pane's own buttons are, without importing them, since
            they import this panel. */}
        <button
          type="button"
          class="btn primary"
          aria-disabled={busy || picked === undefined ? "true" : undefined}
          onClick={() => {
            void watch();
          }}
        >
          Watch
        </button>
        <button type="button" class="btn quiet" onClick={props.onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}
