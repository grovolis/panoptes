import { Fragment } from "preact";
import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import type { Ref } from "../dashboard/dashboard";
import { ago, approx, clock, count, plural } from "../format";
import { LEVELS } from "../issues/issue";
import { NoiseTable } from "../noise";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { COST_UNKNOWN } from "../settings/volume";
import { learningState } from "../states";
import {
  Button,
  ErrorAlert,
  messageOf,
  PageHead,
  Panel,
  State,
  useAction,
} from "../ui";
import { Facts } from "./facts";
import { QuietHours } from "./quiet-hours";
import { Suggestions } from "./suggestions";

type Entry = {
  id: number;
  name: string;
  learning: boolean;
  until_ms: number;
  started_ms: number;
};

type Pattern = {
  issue_id: number;
  title: string;
  count: number;
  level: number | null;
  first_seen_ms: number;
  last_seen_ms: number;
  source: Ref;
  stream: Ref | null;
};

type TriageEstimate = {
  groups: number;
  requests: number;
  cost_usd: string | null;
  cost_unknown: keyof typeof COST_UNKNOWN | null;
};

type Review = {
  sources: Entry[];
  patterns: Pattern[];
  total: number;
  triage_estimate: TriageEstimate;
};

type Shown =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "shown"; review: Review };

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

function TriageCost(props: { estimate: TriageEstimate }) {
  const text = triageCost(props.estimate);
  return text === null ? null : <p class="body muted">{text}</p>;
}

function Confirm(props: {
  entry: Entry;
  busy: boolean;
  error: string | null;
  onEnd: () => void;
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
        End learning for {props.entry.name} now?
      </h3>
      <p>{WHAT_ENDING_DOES}</p>
      <ErrorAlert message={props.error} />
      <div class="actions">
        <Button primary disabled={props.busy} onClick={props.onEnd}>
          End learning
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

function LearningState(props: { learning: boolean }) {
  const [mark, word] = learningState(props.learning);
  return <State mark={mark}>{word}</State>;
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
    return <p class="body muted">No hosts yet.</p>;
  }
  return (
    <table class="learners stack-sm" aria-label="Hosts">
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
              <td class="name">
                <span
                  class="strong"
                  tabIndex={-1}
                  ref={(el) => {
                    if (el === null) names.current.delete(entry.id);
                    else names.current.set(entry.id, el);
                  }}
                >
                  {entry.name}
                </span>
              </td>
              <td>
                <LearningState learning={entry.learning} />
              </td>
              <td class="period">
                <span>
                  {entry.learning
                    ? `until ${clock(entry.until_ms)}`
                    : `ended ${clock(entry.until_ms)}`}
                </span>
                <span class="sub">started {clock(entry.started_ms)}</span>
              </td>
              <td class="act">
                {entry.learning && (
                  <button
                    ref={(el) => {
                      if (el === null) buttons.current.delete(entry.id);
                      else buttons.current.set(entry.id, el);
                    }}
                    type="button"
                    class="btn"
                    aria-label={`End learning now for ${entry.name}`}
                    aria-expanded={asking === entry.id ? "true" : "false"}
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
                  </button>
                )}
              </td>
            </tr>
            {asking === entry.id && (
              <tr class="confirm-row">
                <td colSpan={4}>
                  <Confirm
                    entry={entry}
                    busy={ending.busy}
                    error={ending.error}
                    onEnd={() => {
                      end(entry);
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

function Patterns(props: {
  patterns: Pattern[];
  onIgnored: (pattern: Pattern) => void;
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

  function ignore(pattern: Pattern) {
    if (ignoring.busy) return;
    void ignoring.run(async () => {
      await api("POST", `/api/issues/${String(pattern.issue_id)}/ignore`);
      const index = props.patterns.indexOf(pattern);
      const rest = props.patterns.filter((p) => p !== pattern);
      const ignorable = (p: Pattern) => p.stream !== null;
      const next =
        rest.slice(index).find(ignorable) ??
        rest.slice(0, index).reverse().find(ignorable);
      focusAfter.current = next === undefined ? "empty" : next.issue_id;
      props.onIgnored(pattern);
    });
  }

  if (props.patterns.length === 0) {
    return (
      <p ref={empty} class="body muted" tabIndex={-1}>
        No patterns were seen while learning.
      </p>
    );
  }
  return (
    <>
      <table class="learned stack-sm" aria-label="Patterns seen while learning">
        <thead>
          <tr>
            <th scope="col">Pattern</th>
            <th scope="col">Where</th>
            <th scope="col" class="num">
              Count
            </th>
            <th scope="col" class="num">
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
              <td class="title">
                <Link href={`/issues/${String(pattern.issue_id)}`}>
                  <Pattern text={pattern.title} />
                </Link>
                {pattern.level !== null && (
                  <span class="sub">
                    {LEVELS[pattern.level] ?? `Level ${String(pattern.level)}`}
                  </span>
                )}
              </td>
              <td class="where">
                {pattern.stream === null
                  ? pattern.source.name
                  : `${pattern.stream.name} · ${pattern.source.name}`}
              </td>
              <td class="num occurrences" data-label="Count">
                {count(pattern.count)}
              </td>
              <td class="num seen" data-label="Last seen">
                {ago(pattern.last_seen_ms, now)}
              </td>
              <td class="act">
                {pattern.stream !== null && (
                  <button
                    ref={(el) => {
                      if (el === null) buttons.current.delete(pattern.issue_id);
                      else buttons.current.set(pattern.issue_id, el);
                    }}
                    type="button"
                    class="btn"
                    aria-label={`Ignore ${pattern.title}`}
                    aria-disabled={ignoring.busy ? "true" : undefined}
                    onClick={() => {
                      ignore(pattern);
                    }}
                  >
                    Ignore
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {ignoring.error !== null && (
        <div class="body">
          <ErrorAlert message={ignoring.error} />
        </div>
      )}
    </>
  );
}

export function Learning(props: { onSuggestions?: (open: number) => void }) {
  const [shown, setShown] = useState<Shown>({ kind: "loading" });
  const [result, setResult] = useState<string | null>(null);
  // Counts the suggestions decided or undone, which may have changed the
  // quiet hours and facts.
  const [decisions, setDecisions] = useState(0);
  const live = useRef(true);

  async function load(quiet = false) {
    if (!quiet) setShown({ kind: "loading" });
    try {
      const review = await api<Review>("GET", "/api/learning");
      if (live.current) setShown({ kind: "shown", review });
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

  function change(update: (review: Review) => Review, text: string) {
    setShown((was) =>
      was.kind === "shown"
        ? { kind: "shown", review: update(was.review) }
        : was,
    );
    setResult(text);
  }

  return (
    <>
      <PageHead title="Learning" />
      <Suggestions
        onChanged={() => {
          // An accepted suggestion may have ignored a pattern listed here.
          void load(true);
          setDecisions((was) => was + 1);
        }}
        onCount={props.onSuggestions}
      >
        <Facts version={decisions} />
        <QuietHours version={decisions} />
        <h2 class="section-head">First days</h2>
        <Panel title="What learning does">
          <div class="body">
            <h3>While a host learns</h3>
            <p>
              Panoptes records every problem a learning host&apos;s logs show
              and lists it on the Issues page, but keeps it off the Overview,
              does not send it to the model and never alerts on it. Health
              checks, such as Home Assistant&apos;s repairs and offline devices,
              and crashes, restart loops and running out of memory are reported
              straight away.
            </p>
            <h3>When learning ends</h3>
            <p>
              Problems still open from learning are assessed by the model a few
              at a time and never alert on their own: they were there before
              Panoptes was watching. One that gets worse or comes back after
              learning ends is a real change, and alerts as usual. New problems
              are assessed as they appear.
            </p>
          </div>
        </Panel>
        <p role="status" aria-live="polite" class="result notice ok">
          {result}
        </p>
        {shown.kind === "loading" && (
          <p class="muted">Reading what was learned.</p>
        )}
        {shown.kind === "failed" && (
          <>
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
          </>
        )}
        {shown.kind === "shown" && (
          <div class="stack">
            <Panel title="Hosts">
              <Sources
                sources={shown.review.sources}
                onEnded={(entry) => {
                  change(
                    (review) => ({
                      ...review,
                      sources: review.sources.map((s) =>
                        s.id === entry.id ? entry : s,
                      ),
                    }),
                    `${entry.name} has stopped learning.`,
                  );
                  void load(true);
                }}
              />
            </Panel>
            <Panel title="Noise">
              <NoiseTable />
            </Panel>
            <Panel
              title="Patterns seen while learning"
              aside={
                shown.review.total === 0
                  ? undefined
                  : `${count(shown.review.patterns.length)} of ${count(shown.review.total)}`
              }
            >
              <TriageCost estimate={shown.review.triage_estimate} />
              <Patterns
                patterns={shown.review.patterns}
                onIgnored={(pattern) => {
                  // The hub holds more than it showed, so the next most frequent fills the gap.
                  const more =
                    shown.review.total > shown.review.patterns.length;
                  change(
                    (review) => ({
                      ...review,
                      patterns: review.patterns.filter(
                        (p) => p.issue_id !== pattern.issue_id,
                      ),
                      total: Math.max(0, review.total - 1),
                    }),
                    `${pattern.title} is ignored on ${pattern.stream?.name ?? pattern.source.name} from now on.`,
                  );
                  if (more) void load(true);
                }}
              />
              <p class="panel-foot">
                Each was taken as normal while its host learned, most frequent
                first. When learning ends, those not ignored become issues that
                need your attention.
              </p>
            </Panel>
          </div>
        )}
      </Suggestions>
    </>
  );
}
