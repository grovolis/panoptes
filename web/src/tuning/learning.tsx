import { Fragment } from "preact";
import { useLayoutEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { ago, approx, clock, count, plural } from "../format";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { ErrorAlert, State, useAction } from "../ui";
import { NoiseTable } from "./noise";
import { Act, Confirm, Failed, type Named, on, Reading, Scroll } from "./parts";
import { useRead } from "./read";

type Entry = {
  id: number;
  name: string;
  learning: boolean;
  until_ms: number;
  started_ms: number;
};

type Learned = {
  issue_id: number;
  title: string;
  count: number;
  level: number | null;
  first_seen_ms: number;
  last_seen_ms: number;
  source: Named;
  stream: Named | null;
};

type TriageEstimate = {
  groups: number;
  requests: number;
  cost_usd: string | null;
  cost_unknown: "no_provider" | "unpriced" | null;
};

type Review = {
  sources: Entry[];
  patterns: Learned[];
  total: number;
  triage_estimate: TriageEstimate;
};

const LEVELS: Record<number, string> = {
  10: "Debug",
  20: "Info",
  30: "Warning",
  40: "Error",
  50: "Critical",
};

// Why an estimate has no cost: nothing is set up to ask, or the model that
// would be asked has no known price.
const COST_UNKNOWN = {
  no_provider: "no model provider is set up",
  unpriced: "the model has no known price",
};

const WHAT_ENDING_DOES =
  "The patterns learned so far become issues that need your attention. Ignore the noisy ones first.";

// A priced model always costs something for a group, so nothing is a local
// model's.
function triageCost(estimate: TriageEstimate): string | null {
  if (estimate.groups === 0) return null;
  if (estimate.cost_unknown !== null || estimate.cost_usd === null) {
    return `Triaging the rest: cost unknown, ${COST_UNKNOWN[estimate.cost_unknown ?? "no_provider"]}.`;
  }
  if (Number(estimate.cost_usd) === 0) {
    return "Triaging the rest costs nothing with a local model.";
  }
  return `Triaging the rest would cost ${approx(estimate.cost_usd)} in ${plural(estimate.requests, "request")}.`;
}

function Sources(props: { sources: Entry[]; onEnded: (entry: Entry) => void }) {
  const [asking, setAsking] = useState<number | null>(null);
  const ending = useAction();
  const buttons = useRef(new Map<number, HTMLButtonElement>());
  const names = useRef(new Map<number, HTMLElement>());
  const ended = useRef<number | null>(null);

  useLayoutEffect(() => {
    const id = ended.current;
    if (id === null) return;
    ended.current = null;
    // The button has gone with the learning, so the focus rests on the name.
    names.current.get(id)?.focus();
  });

  function cancel() {
    const id = asking;
    setAsking(null);
    ending.setError(null);
    if (id !== null) buttons.current.get(id)?.focus();
  }

  function end(entry: Entry) {
    void ending.run(async () => {
      const now = await api<Entry>(
        "POST",
        `/api/learning/${String(entry.id)}/end`,
      );
      setAsking(null);
      ended.current = entry.id;
      props.onEnded(now);
    });
  }

  if (props.sources.length === 0) {
    return <p class="tu-note">No hosts yet.</p>;
  }
  return (
    <Scroll label="Hosts table">
      <table class="tu-table">
        <thead>
          <tr>
            <th scope="col">Host</th>
            <th scope="col">State</th>
            <th scope="col">Period</th>
            <th scope="col">
              <span class="sr">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {props.sources.map((entry) => (
            <Fragment key={entry.id}>
              <tr>
                <th scope="row">
                  <span
                    tabIndex={-1}
                    ref={(el) => {
                      if (el === null) names.current.delete(entry.id);
                      else names.current.set(entry.id, el);
                    }}
                  >
                    {entry.name}
                  </span>
                </th>
                <td>
                  <State kind={entry.learning ? "ongoing" : "ok"}>
                    {entry.learning ? "Learning" : "Finished"}
                  </State>
                </td>
                <td>
                  {entry.learning
                    ? `until ${clock(entry.until_ms)}`
                    : `ended ${clock(entry.until_ms)}`}
                  <span class="tu-under">
                    started {clock(entry.started_ms)}
                  </span>
                </td>
                <td class="tu-do">
                  {entry.learning && (
                    <Act
                      label={`End learning now for ${entry.name}`}
                      expanded={asking === entry.id}
                      at={(el) => {
                        if (el === null) buttons.current.delete(entry.id);
                        else buttons.current.set(entry.id, el);
                      }}
                      onClick={() => {
                        if (asking === entry.id) {
                          cancel();
                        } else {
                          ending.setError(null);
                          setAsking(entry.id);
                        }
                      }}
                    >
                      End learning now
                    </Act>
                  )}
                </td>
              </tr>
              {asking === entry.id && (
                <tr>
                  <td colSpan={4}>
                    <Confirm
                      title={`End learning for ${entry.name} now?`}
                      action="End learning"
                      busy={ending.busy}
                      error={ending.error}
                      onConfirm={() => {
                        end(entry);
                      }}
                      onCancel={cancel}
                    >
                      {WHAT_ENDING_DOES}
                    </Confirm>
                  </td>
                </tr>
              )}
            </Fragment>
          ))}
        </tbody>
      </table>
    </Scroll>
  );
}

function Patterns(props: {
  patterns: Learned[];
  onIgnored: (pattern: Learned) => void;
}) {
  const ignoring = useAction();
  const empty = useRef<HTMLParagraphElement>(null);
  const buttons = useRef(new Map<number, HTMLButtonElement>());
  const focusAfter = useRef<number | "empty" | null>(null);
  const now = Date.now();

  useLayoutEffect(() => {
    const target = focusAfter.current;
    if (target === null) return;
    focusAfter.current = null;
    if (target === "empty") empty.current?.focus();
    else buttons.current.get(target)?.focus();
  });

  function ignore(pattern: Learned) {
    if (ignoring.busy) return;
    void ignoring.run(async () => {
      await api("POST", `/api/issues/${String(pattern.issue_id)}/ignore`);
      const index = props.patterns.indexOf(pattern);
      const rest = props.patterns.filter((p) => p !== pattern);
      const ignorable = (p: Learned) => p.stream !== null;
      const next =
        rest.slice(index).find(ignorable) ??
        rest.slice(0, index).reverse().find(ignorable);
      focusAfter.current = next === undefined ? "empty" : next.issue_id;
      props.onIgnored(pattern);
    });
  }

  if (props.patterns.length === 0) {
    return (
      <p ref={empty} class="tu-note" tabIndex={-1}>
        No patterns were seen while learning.
      </p>
    );
  }
  return (
    <>
      <Scroll label="Patterns table">
        <table class="tu-table">
          <thead>
            <tr>
              <th scope="col">Pattern</th>
              <th scope="col">Where</th>
              <th scope="col" class="tu-num">
                Count
              </th>
              <th scope="col" class="tu-num">
                Last seen
              </th>
              <th scope="col">
                <span class="sr">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {props.patterns.map((pattern) => (
              <tr key={pattern.issue_id}>
                <td class="tu-wide">
                  <Link
                    class="tu-mono"
                    href={`/issues/${String(pattern.issue_id)}`}
                  >
                    <Pattern text={pattern.title} />
                  </Link>
                  {pattern.level !== null && (
                    <span class="tu-under">
                      {LEVELS[pattern.level] ??
                        `Level ${String(pattern.level)}`}
                    </span>
                  )}
                </td>
                <td>
                  {pattern.stream === null
                    ? pattern.source.name
                    : on(pattern.stream.name, pattern.source.name)}
                </td>
                <td class="tu-num">{count(pattern.count)}</td>
                <td class="tu-num tu-quiet">
                  {ago(pattern.last_seen_ms, now)}
                </td>
                <td class="tu-do">
                  {pattern.stream !== null && (
                    <Act
                      label={`Ignore ${pattern.title}`}
                      busy={ignoring.busy}
                      at={(el) => {
                        if (el === null)
                          buttons.current.delete(pattern.issue_id);
                        else buttons.current.set(pattern.issue_id, el);
                      }}
                      onClick={() => {
                        ignore(pattern);
                      }}
                    >
                      Ignore
                    </Act>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Scroll>
      <ErrorAlert message={ignoring.error} />
    </>
  );
}

// A host's first days: which hosts are still learning and ending that
// early, what was taken as normal meanwhile, what learning does, and how
// loud each host has been since.
export function Learning(props: { onChanged?: () => void }) {
  const { shown, load, change } = useRead<Review>("/api/learning");
  const [result, setResult] = useState<string | null>(null);
  const review = shown.kind === "shown" ? shown.data : null;
  const cost = review === null ? null : triageCost(review.triage_estimate);

  return (
    <div class="tuning">
      <p role="status" aria-live="polite" class="tu-result">
        {result}
      </p>
      {shown.kind === "loading" && <Reading>Reading what was learned.</Reading>}
      {shown.kind === "failed" && (
        <Failed
          message={shown.message}
          onRetry={() => {
            void load();
          }}
        />
      )}
      {review !== null && (
        <>
          <section aria-label="Hosts">
            <h2>Hosts</h2>
            <Sources
              sources={review.sources}
              onEnded={(entry) => {
                change((was) => ({
                  ...was,
                  sources: was.sources.map((s) =>
                    s.id === entry.id ? entry : s,
                  ),
                }));
                setResult(`${entry.name} has stopped learning.`);
                void load("live");
                props.onChanged?.();
              }}
            />
          </section>
          <section aria-label="Patterns seen while learning">
            <div class="tu-head">
              <h2>Patterns seen while learning</h2>
              {review.total > 0 && (
                <span>
                  {`${count(review.patterns.length)} of ${count(review.total)}`}
                </span>
              )}
            </div>
            <p class="tu-note">
              Each was taken as normal while its host learned, most frequent
              first. When learning ends, those not ignored become issues that
              need your attention.
            </p>
            {cost !== null && <p class="tu-note">{cost}</p>}
            <Patterns
              patterns={review.patterns}
              onIgnored={(pattern) => {
                // The hub holds more than it showed, so the next most frequent fills the gap.
                const more = review.total > review.patterns.length;
                change((was) => ({
                  ...was,
                  patterns: was.patterns.filter(
                    (p) => p.issue_id !== pattern.issue_id,
                  ),
                  total: Math.max(0, was.total - 1),
                }));
                setResult(
                  `${pattern.title} is ignored on ${pattern.stream?.name ?? pattern.source.name} from now on.`,
                );
                if (more) void load("live");
                props.onChanged?.();
              }}
            />
          </section>
        </>
      )}
      <section class="tu-prose" aria-label="What learning does">
        <h2>What learning does</h2>
        <h3>While a host learns</h3>
        <p>
          Panoptes records every problem a learning host&apos;s logs show and
          lists it on the Issues page, but keeps it off Today, does not send it
          to the model and never alerts on it. Health checks, such as Home
          Assistant&apos;s repairs and offline devices, and crashes, restart
          loops and running out of memory are reported straight away.
        </p>
        <h3>When learning ends</h3>
        <p>
          Problems still open from learning are assessed by the model a few at a
          time and never alert on their own: they were there before Panoptes was
          watching. One that gets worse or comes back after learning ends is a
          real change, and alerts as usual. New problems are assessed as they
          appear.
        </p>
      </section>
      <section aria-label="Noise">
        <h2>Noise</h2>
        <NoiseTable />
      </section>
    </div>
  );
}
