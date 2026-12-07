import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef } from "preact/hooks";

import {
  beganAt,
  type Step,
  time,
  trail,
  useDetail,
  windowSay,
  windowSteps,
} from "../dashboard/chosen";
import { issueName } from "../dashboard/timeline-model";
import { plural } from "../format";
import { maintenanceHref, type MaintenanceWindow } from "../maintenance";
import { Link } from "../router";
import { CopyButton } from "../ui";
import type { IssueRow } from "./issue";
import { kindText } from "./kinds";
import { fits, type ListAction, rowSuggestion } from "./list-actions";
import { asTimeline, firstHour, tailOf, whenWords } from "./words";

export type Act = (issues: IssueRow[], action: ListAction) => void;

function Trail(props: { steps: Step[] }) {
  return (
    <ol class="il-trail">
      {props.steps.map(([figure, words]) => (
        <li key={words}>
          <b>{figure}</b>
          {words}
        </li>
      ))}
    </ol>
  );
}

function Key(props: { shown: boolean; children: string }) {
  return props.shown ? <kbd>{props.children}</kbd> : null;
}

function where(issue: IssueRow): string {
  return issue.stream === null
    ? issue.source.name
    : `${issue.source.name}, ${issue.stream.name}`;
}

// A question asked before anything is sent: an ignore, or an action over a
// whole group.
export function Ask(props: {
  title: string;
  children: ComponentChildren;
  confirm: string;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const id = useId();
  useEffect(() => {
    heading.current?.focus();
  }, []);
  return (
    <div
      class="confirm il-ask"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        props.onCancel();
      }}
    >
      <h3 id={id} ref={heading} tabIndex={-1}>
        {props.title}
      </h3>
      <p>{props.children}</p>
      <div class="actions">
        <button type="button" class="btn primary" onClick={props.onConfirm}>
          {props.confirm}
        </button>
        <button type="button" class="btn quiet" onClick={props.onCancel}>
          Cancel
        </button>
      </div>
    </div>
  );
}

export function RulesWhere(props: { many: boolean }) {
  return (
    <>
      {props.many ? "Rules" : "The rule"} can be removed in{" "}
      <Link href="/tuning/rules">Ignore rules</Link>, under Tuning.
    </>
  );
}

// An issue as a row opens it and the table's panel shows it: what Panoptes
// made of it, how it went and its lines, then what can be done to it.
export function IssuePanel(props: {
  issue: IssueRow;
  now: number;
  // The keys are drawn on the buttons only where they work.
  keys: boolean;
  asking: boolean;
  onAsk: (open: boolean) => void;
  onAct: Act;
  refresh: number;
  // A story's members, which Resolve and Mute then act on together.
  all?: IssueRow[];
  // Said between the issue and what can be done to it.
  part?: ComponentChildren;
}) {
  const { issue, now } = props;
  const acted = props.all ?? [issue];
  const read = useDetail(issue.id, props.refresh);
  const detail = read.state === "read" ? read.issue : null;
  const said = detail?.assessment ?? null;
  const say = [said?.summary, said?.cause].filter(
    (part): part is string => typeof part === "string" && part !== "",
  );
  const samples = [...(detail?.samples ?? [])].sort(
    (a, b) => b.at_ms - a.at_ms,
  );
  const tail = tailOf(issue, now);
  const since = tail.need ? tail.under : tail.lead;
  const suggested = props.all === undefined ? rowSuggestion(issue) : null;
  const extra =
    suggested !== null &&
    suggested.run !== "copy" &&
    !(typeof suggested.run === "object" && suggested.run.kind === "resolve")
      ? suggested
      : null;
  const resolved = issue.status === "resolved";
  const ignorable = fits(issue, { kind: "ignore" });
  return (
    <>
      <div class="il-detail">
        <div>
          <h3>{issueName(issue)}</h3>
          <p class="il-meta">{`${kindText(issue)} on ${where(issue)}. ${since}.`}</p>
          {read.state === "failed" ? (
            <p class="il-say">{read.message}</p>
          ) : (
            <p class="il-say">
              {detail === null
                ? "Reading what Panoptes made of it."
                : say.length > 0
                  ? say.join(" ")
                  : "Not assessed yet."}
            </p>
          )}
          <Trail steps={trail(asTimeline(issue), firstHour(now), now)} />
        </div>
        {samples.length > 0 && (
          <div class="il-code">
            {samples.map((sample) => (
              <div key={`${String(sample.at_ms)}-${sample.slot}`}>
                <span>{time(sample.at_ms)}</span>
                {issue.stream !== null && <span>{issue.stream.name}</span>}
                {sample.text}
              </div>
            ))}
          </div>
        )}
      </div>
      {props.part}
      <div class="il-acts">
        {resolved ? (
          <button
            type="button"
            class="btn primary"
            onClick={() => {
              props.onAct([issue], { kind: "reopen" });
            }}
          >
            Reopen
          </button>
        ) : (
          <>
            {extra !== null && (
              <button
                type="button"
                class="btn"
                title={issue.action_reason ?? undefined}
                onClick={() => {
                  if (extra.run === "ignore") props.onAsk(true);
                  else if (typeof extra.run === "object") {
                    props.onAct([issue], extra.run);
                  }
                }}
              >
                {extra.label} <Key shown={props.keys}>A</Key>
              </button>
            )}
            <button
              type="button"
              class="btn primary"
              onClick={() => {
                props.onAct(acted, { kind: "resolve" });
              }}
            >
              {props.all === undefined
                ? "Resolve"
                : `Resolve all ${String(acted.length)}`}{" "}
              <Key shown={props.keys}>E</Key>
            </button>
            <button
              type="button"
              class="btn"
              onClick={() => {
                props.onAct(acted, MUTE_DAY);
              }}
            >
              Mute <Key shown={props.keys}>M</Key>
            </button>
          </>
        )}
        {issue.stream !== null && (
          <Link class="btn" href={`/logs?stream=${String(issue.stream.id)}`}>
            See these lines in Logs
          </Link>
        )}
        {typeof detail?.agent_details === "string" && (
          <CopyButton
            text={detail.agent_details}
            label="Copy details for your agent"
            copied="Copied the details for your agent."
          />
        )}
        <Link class="btn" href={`/issues/${String(issue.id)}`}>
          Open the issue
        </Link>
      </div>
      {props.asking && ignorable && (
        <Ask
          title="Ignore this pattern?"
          confirm="Ignore the pattern"
          onConfirm={() => {
            props.onAsk(false);
            props.onAct([issue], { kind: "ignore" });
          }}
          onCancel={() => {
            props.onAsk(false);
          }}
        >
          {`Panoptes stops raising this pattern on ${issue.stream?.name ?? ""} and resolves this issue. `}
          <RulesWhere many={false} />
        </Ask>
      )}
    </>
  );
}

// The mute of the page's own buttons and key: a day, as on the overview.
// The issue's page offers every length.
export const MUTE_DAY: ListAction = {
  kind: "mute",
  minutes: 1440,
  label: "a day",
};

export function WindowPanel(props: { window: MaintenanceWindow; now: number }) {
  const { window: w, now } = props;
  const host = w.events[0]?.host ?? "";
  return (
    <>
      <div class="il-detail">
        <div>
          <h3>{w.words}</h3>
          <p class="il-meta">{`Maintenance on ${host}. ${whenWords(beganAt(w), now)}.`}</p>
          <p class="il-say">{windowSay(w, now)}</p>
          <Trail steps={windowSteps(w)} />
        </div>
        {w.events.length > 0 && (
          <div class="il-code">
            {w.events.map((e) => (
              <div key={`${String(e.at_ms)}-${e.words}`}>
                <span>{time(e.at_ms)}</span>
                <span>{e.host}</span>
                {e.words}
              </div>
            ))}
          </div>
        )}
      </div>
      <div class="il-acts">
        <Link class="btn" href={maintenanceHref(w.id)}>
          {`Show the ${plural(w.began, "issue")}`}
        </Link>
      </div>
    </>
  );
}
