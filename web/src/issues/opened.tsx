import { type ComponentChildren, createContext, Fragment } from "preact";
import { useContext, useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, dayAt } from "../format";
import { Link } from "../router";
import { ErrorAlert, messageOf } from "../ui";
import {
  type Assessment,
  AssessButton,
  type IssueDetail,
  type IssueRow,
  linesOf,
  Redacted,
} from "./issue";
import { KeyAsk } from "./keys";
import { RowControls, rowSuggestion, useListActions } from "./list-actions";
import { rateWords } from "./rate";
import { usePhone } from "./phone";
import { isLive } from "./row";
import { Strip } from "./strip";
import type { Bucket } from "./todo";

export type Depths = Partial<Record<Bucket, number>>;

// How many rows the list shows, and how deep each group read went, for the
// way back from an issue's page.
export const ShownRows = createContext(0);
export const ShownCards = createContext<Depths | undefined>(undefined);

// The row's headline, which tells its well's buttons from every other row's.
export const RowHeadline = createContext<string | undefined>(undefined);

const LINES_SHOWN = 3;
const QUIET_DAY = Array<number>(24).fill(0);
const LEARNING =
  "Not assessed yet. Its host is still learning what is normal, so Panoptes has not asked the model about it.";
const WAITING = "Not assessed yet. It is assessed when a run uses the model.";

// The list's own entry keeps where it was; the issue's entry, where it came
// from.
function keepPlace(rows: number, cards?: Depths) {
  const state: unknown = window.history.state;
  window.history.replaceState(
    {
      ...(typeof state === "object" && state !== null ? state : {}),
      scroll: window.scrollY,
      rows,
      ...(cards === undefined ? {} : { cards }),
    },
    "",
  );
}

// The way to an issue's own page, which keeps the list's place for the way
// back and the list's address as where it came from.
export function IssuePageLink(props: {
  issue: IssueRow;
  class?: string;
  children?: ComponentChildren;
}) {
  const rows = useContext(ShownRows);
  const cards = useContext(ShownCards);
  return (
    <Link
      href={`/issues/${String(props.issue.id)}`}
      class={props.class}
      state={{ from: window.location.pathname + window.location.search }}
      onClick={(event) => {
        if (event.button === 0 && !event.metaKey && !event.ctrlKey) {
          keepPlace(rows, cards);
        }
      }}
    >
      {props.children ?? "Open the issue"}
    </Link>
  );
}

type Read =
  | { kind: "reading" }
  | { kind: "failed"; message: string }
  | { kind: "read"; issue: IssueDetail };

// The newest stored sample, whichever slot holds it.
function newestSample(issue: IssueDetail) {
  let newest: IssueDetail["samples"][number] | undefined;
  for (const sample of issue.samples) {
    if (newest === undefined || sample.at_ms >= newest.at_ms) newest = sample;
  }
  return newest;
}

function Lines(props: { issue: IssueDetail; now: number }) {
  const sample = newestSample(props.issue);
  if (sample === undefined) return null;
  const lines = linesOf(sample.text).slice(0, LINES_SHOWN);
  return (
    <div class="lopen-lines">
      <span>{`Latest lines, ${clock(sample.at_ms, props.now)}`}</span>
      <pre>
        {lines.map((line, at) => (
          <Fragment key={at}>
            {at > 0 && "\n"}
            <Redacted text={line} />
          </Fragment>
        ))}
      </pre>
    </div>
  );
}

// An observation has no lines; its day stands in their place, tall.
function Day(props: { issue: IssueRow; now: number }) {
  const { issue, now } = props;
  return (
    <div class="lopen-day">
      <span>Last 24 hours</span>{" "}
      <Strip
        hours={issue.last_day ?? QUIET_DAY}
        present={issue.present ?? null}
        live={isLive(issue.last_seen_ms, now)}
      />
      <span>
        <b>{rateWords(issue, now).rate}</b>{" "}
        <span>{`First seen ${dayAt(issue.first_seen_ms, now)}`}</span>
      </span>
    </div>
  );
}

// The suggestion as the hub has it now, which an assessment made here may
// have changed since the list was read.
function Suggested(props: {
  issue: IssueRow;
  verdict: Assessment;
  describedBy?: string;
  onIgnore: () => void;
}) {
  const { issue, verdict } = props;
  const value = useListActions();
  const suggested = rowSuggestion({ ...issue, action: verdict.action });
  if (value === null || suggested === null) return null;
  const { run } = suggested;
  const reason = verdict.action_reason ?? "";
  return (
    <div class="lopen-suggested">
      <span>Suggested</span>
      <button
        type="button"
        class="btn primary"
        aria-describedby={props.describedBy}
        aria-disabled={value.busy ? "true" : undefined}
        onClick={() => {
          if (value.busy) return;
          if (run === "ignore") props.onIgnore();
          else if (run === "copy") value.copy(issue);
          else void value.act([issue], run, "row");
        }}
      >
        {suggested.label}
      </button>
      {reason !== "" && <span class="lopen-reason">{reason}</span>}
    </div>
  );
}

function Assessed(props: {
  issue: IssueRow;
  detail: IssueDetail;
  now: number;
  onAssessed: (issue: IssueDetail) => void;
}) {
  const { detail, now } = props;
  const verdict = detail.assessment;
  const headline = useContext(RowHeadline);
  const [asked, setAsked] = useState(0);
  const learning = detail.source_learning_until_ms > now;
  const observed = props.issue.kind === "observation";
  const { acted, held } = useActedOn(props.issue);
  const phone = usePhone();
  const left =
    verdict === null ? (
      <>
        <p class="lopen-prose">{learning ? LEARNING : WAITING}</p>
        <AssessButton
          issue={detail}
          again={false}
          onAssessed={props.onAssessed}
          bare="btn"
          describedBy={headline}
        />
      </>
    ) : (
      <>
        {verdict.summary !== null && (
          <p class="lopen-prose">{verdict.summary}</p>
        )}
        <div class="lopen-terms">
          {verdict.cause !== null && (
            <>
              <span>Cause</span>
              <span>{verdict.cause}</span>{" "}
            </>
          )}
          {verdict.next_step !== null && verdict.next_step.trim() !== "" && (
            <>
              <span>Next step</span>
              <span>{verdict.next_step}</span>
            </>
          )}
        </div>
      </>
    );
  const evidence = observed ? (
    <Day issue={props.issue} now={now} />
  ) : (
    <Lines issue={detail} now={now} />
  );
  return (
    <>
      {/* A phone stacks the parts that a desktop sets side by side. */}
      {phone ? (
        <>
          {left}
          {evidence}
        </>
      ) : (
        <div class="lopen-sides">
          <div class="lopen-left">{left}</div>
          {evidence}
        </div>
      )}
      {verdict !== null && !held && (
        <Suggested
          issue={props.issue}
          verdict={verdict}
          describedBy={headline}
          onIgnore={() => {
            setAsked(asked + 1);
          }}
        />
      )}
      <RowControls issue={acted} describedBy={headline} ask={asked}>
        {/* Not assessed yet, the left side offers Assess now instead. */}
        {verdict !== null && (
          <AssessButton
            issue={detail}
            again
            onAssessed={props.onAssessed}
            bare="lopen-btn"
            describedBy={headline}
          />
        )}
        <IssuePageLink issue={props.issue} class="lopen-open" />
      </RowControls>
    </>
  );
}

// A row that says what was done is drawn as it was but acted on as the hub
// answered, so that its controls fit what it is now; its suggestion has
// been taken.
function useActedOn(issue: IssueRow): { acted: IssueRow; held: boolean } {
  const answer = useListActions()?.done.get(issue.id)?.answer;
  return { acted: answer ?? issue, held: answer !== undefined };
}

// What a row shows once opened: its assessment and latest lines, read when
// it opens, with what can be done about it. The read is dropped if the row
// closes first.
export function OpenedRow(props: { issue: IssueRow; now: number }) {
  const { issue } = props;
  const [read, setRead] = useState<Read>({ kind: "reading" });
  const headline = useContext(RowHeadline);
  const { acted } = useActedOn(issue);
  const actions = useListActions();
  // The latest ask of a key, for a read that ends after a later render.
  const asked = useContext(KeyAsk);
  const keyAsk = useRef(asked);
  keyAsk.current = asked;
  useEffect(() => {
    // Another issue's detail is never shown under this one while it is read.
    setRead({ kind: "reading" });
    const ask = new AbortController();
    api<IssueDetail>(
      "GET",
      `/api/issues/${String(issue.id)}`,
      undefined,
      ask.signal,
    ).then(
      (detail) => {
        if (!ask.signal.aborted) setRead({ kind: "read", issue: detail });
      },
      (caught: unknown) => {
        if (!ask.signal.aborted) {
          // A Mute menu a key asked for is not opened over a failed read,
          // which the owner may only come to long after.
          const { ask: wanted, settle } = keyAsk.current;
          if (wanted?.what === "mute" && wanted.id === issue.id) settle();
          setRead({ kind: "failed", message: messageOf(caught) });
        }
      },
    );
    return () => {
      ask.abort();
    };
  }, [issue.id]);
  return (
    <div class="lopen">
      {read.kind === "reading" && (
        <p class="lopen-note" role="status">
          Reading the assessment…
        </p>
      )}
      {/* What can be done needs no detail, so a failed read still offers it. */}
      {read.kind === "failed" && (
        <>
          <ErrorAlert message={read.message} />
          <RowControls issue={acted} describedBy={headline}>
            <IssuePageLink issue={issue} class="lopen-open" />
          </RowControls>
        </>
      )}
      {read.kind === "read" && (
        <Assessed
          issue={issue}
          detail={read.issue}
          now={props.now}
          onAssessed={(detail) => {
            setRead({ kind: "read", issue: detail });
            actions?.assessed();
          }}
        />
      )}
    </div>
  );
}
