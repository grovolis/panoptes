import { useState } from "preact/hooks";

import { count, plural } from "../format";
import { Pattern } from "../pattern";
import type { Suggestion } from "./evidence";
import { Act } from "./parts";

// A suggestion to ignore the noise of one topic on one host, gathered from
// the patterns the model judged harmless and suggested ignoring. Every
// pattern is listed, so that the owner accepts nothing unread, and any of
// them can be kept out.

export const IGNORE_TOPIC = "ignore_topic";

export type Noisy = {
  issue_id: number;
  title: string;
  stream: string;
  per_day: number;
  days: number;
};

// How many patterns the card shows before the owner chooses among them.
const SAMPLE = 3;

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

export function patternsOf(view: Suggestion): Noisy[] {
  const held = view.evidence?.patterns;
  if (!Array.isArray(held)) return [];
  return held.flatMap((p: unknown) => {
    if (typeof p !== "object" || p === null) return [];
    const one = p as Record<string, unknown>;
    const id = num(one.issue_id);
    if (id === null || typeof one.title !== "string") return [];
    return [
      {
        issue_id: id,
        title: one.title,
        stream: typeof one.stream === "string" ? one.stream : "",
        per_day: num(one.per_day) ?? 0,
        days: num(one.days) ?? 0,
      },
    ];
  });
}

function rate(perDay: number): string {
  if (perDay < 1) return "under 1 a day";
  return `${count(Math.round(perDay))} a day`;
}

function Row(props: { pattern: Noisy }) {
  return (
    <>
      <code class="tu-noise-pat">
        <Pattern text={props.pattern.title} />
      </code>
      <span class="tu-noise-rate">{rate(props.pattern.per_day)}</span>
    </>
  );
}

// The days of the last fortnight the topic's patterns were seen on, oldest
// first. The heading says the same, so the dots are hidden.
function Seen(props: { view: Suggestion }) {
  const held = props.view.evidence?.seen;
  const days = Array.isArray(held) ? held.map((d) => num(d) ?? 0) : [];
  if (days.length === 0) return null;
  const on = days.filter((d) => d > 0).length;
  return (
    <>
      <h3>{`Seen on ${String(on)} of the last ${String(days.length)} days`}</h3>
      <div class="tu-dots" aria-hidden="true">
        {days.map((d, at) => (
          <i key={at} class={d > 0 ? "dark" : "off"} />
        ))}
      </div>
    </>
  );
}

export function IgnoreTopicCard(props: {
  view: Suggestion;
  tag: string;
  busy: boolean;
  at: (el: HTMLButtonElement | null) => void;
  onAccept: (chosen: number[] | null) => void;
  onDismiss: () => void;
}) {
  const { view } = props;
  const patterns = patternsOf(view);
  const [choosing, setChoosing] = useState(false);
  const [left, setLeft] = useState<Set<number>>(new Set());
  const host = view.source?.name ?? "this host";
  const reason = view.evidence?.reason;
  const perDay = num(view.evidence?.per_day);
  const looked = num(view.evidence?.looked);
  const chosen = patterns.filter((p) => !left.has(p.issue_id));
  const all = patterns.length;

  function flip(id: number) {
    setLeft((was) => {
      const next = new Set(was);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  return (
    <li class={choosing ? "tu-sugg tu-whole" : "tu-sugg"}>
      <div class="tu-txt">
        <span class="tu-tag">{props.tag}</span>
        <h2>{view.title}</h2>
        <p>{view.why}</p>
        {typeof reason === "string" && reason !== "" && (
          <p>The model’s reason: “{reason}”</p>
        )}
        <p>
          <strong>If you accept.</strong>{" "}
          {`Panoptes stops recording ${choosing ? "the patterns you chose" : all === 1 ? "this pattern" : "these patterns"} on ${host} and resolves their issues. You can remove the rules under Ignore rules.`}
        </p>
        <p>
          <strong>What you give up.</strong> If one of these lines starts to
          mean something, Panoptes will not see it. A container that stops, runs
          out of memory or fails its health check still alerts, since that is
          not read from these lines.
        </p>
        {choosing && (
          <fieldset class="tu-noise-pick">
            <legend>{`The ${plural(all, "pattern")}. Untick any you want kept.`}</legend>
            {patterns.map((p) => (
              <label key={p.issue_id}>
                <input
                  type="checkbox"
                  checked={!left.has(p.issue_id)}
                  onChange={() => {
                    flip(p.issue_id);
                  }}
                />
                <Row pattern={p} />
              </label>
            ))}
          </fieldset>
        )}
        <div class="tu-acts">
          {choosing ? (
            <>
              <Act
                primary
                busy={props.busy || chosen.length === 0}
                at={props.at}
                onClick={() => {
                  props.onAccept(chosen.map((p) => p.issue_id));
                }}
              >
                {`Ignore ${count(chosen.length)} chosen`}
              </Act>
              <Act
                busy={props.busy}
                onClick={() => {
                  setChoosing(false);
                  setLeft(new Set());
                }}
              >
                Cancel
              </Act>
            </>
          ) : (
            <>
              <Act
                primary
                label={`Ignore all of ${view.title}`}
                busy={props.busy}
                at={props.at}
                onClick={() => {
                  props.onAccept(null);
                }}
              >
                {all === 1 ? "Ignore it" : `Ignore all ${count(all)}`}
              </Act>
              {all > 1 && (
                <Act
                  label={`Choose among the patterns of ${view.title}`}
                  busy={props.busy}
                  expanded={false}
                  onClick={() => {
                    setChoosing(true);
                  }}
                >
                  Choose…
                </Act>
              )}
              <Act
                label={`Dismiss ${view.title}`}
                busy={props.busy}
                onClick={props.onDismiss}
              >
                Dismiss
              </Act>
            </>
          )}
        </div>
      </div>
      {!choosing && (
        <div class="tu-ev">
          <h3>What it would ignore</h3>
          <ul class="tu-noise-list">
            {patterns.slice(0, SAMPLE).map((p) => (
              <li key={p.issue_id}>
                <Row pattern={p} />
              </li>
            ))}
          </ul>
          {all > SAMPLE && (
            <p>{`and ${plural(all - SAMPLE, "more pattern")}.`}</p>
          )}
          <Seen view={view} />
          <dl class="tu-kv">
            {perDay !== null && (
              <>
                <dt>Lines a day</dt>
                <dd>{`about ${count(perDay)}`}</dd>
              </>
            )}
            <dt>Alerts</dt>
            <dd>none</dd>
            {looked !== null && (
              <>
                <dt>Assessed</dt>
                <dd>{looked === 1 ? "once" : `${count(looked)} times`}</dd>
              </>
            )}
          </dl>
        </div>
      )}
    </li>
  );
}
