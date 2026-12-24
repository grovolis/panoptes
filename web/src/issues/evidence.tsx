// Is there more to it? What the hub already knows that suggests something
// matters, shown where the owner is about to make it quieter. The words say
// what was found and when, never why, and never that it is safe.

import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { count, dateOf, plural } from "../format";
import { Link } from "../router";
import { messageOf } from "../ui";
import { askAbout, paragraphs } from "./conversation";
import type { KeptWindow, Pin } from "./issue";
import { KeptWindows } from "./kept-lines";

type Times = { times: number; latest_ms: number };

export type Evidence = {
  issue_id: number;
  matters: boolean;
  always_raised: boolean;
  outages: (Times & { host: string }) | null;
  beside:
    (Times & { issue_id: number; name: string; together: boolean }) | null;
  alerts: Times | null;
  alerts_30d: number;
  worse: Times | null;
  fix_noted: boolean;
  will_fix: boolean;
  days_seen: number;
  returns: number;
};

export type OneEvidence = Evidence & {
  kept_days: number | null;
  windows: KeptWindow[];
  questions_left: number;
  questions: number;
};

export type Covered = {
  issues: number;
  open: number;
  services: string[];
  alerts: number;
  worth: {
    issue: { id: number; name: string; on: string };
    evidence: Evidence;
  }[];
  worth_total: number;
  cut_short: boolean;
};

// What is about to be made quieter, as the hub weighs it.
export type Weighed =
  | { what: "issues"; issue_ids: number[] }
  | { what: "rule"; value?: string; stream_id?: number }
  | { what: "pin"; stream_id: number };

// At most this many signs, the strongest first.
const MOST_SIGNS = 4;
// Services named before the rest are counted.
const MOST_NAMED = 3;

export const MORE_QUESTION =
  "Before I ignore this: is there more to it than noise?";

function often(n: number): string {
  return n === 1 ? "once" : n === 2 ? "twice" : `${count(n)} times`;
}

function onDay(found: Times, now: number): string {
  return `${found.times === 1 ? "on" : "last on"} ${dateOf(found.latest_ms, now)}`;
}

// What suggests that it matters, each a sentence.
export function signs(found: Evidence, now: number): ComponentChildren[] {
  const said: ComponentChildren[] = [];
  if (found.always_raised) {
    said.push("It is one of the problems Panoptes always alerts on.");
  }
  if (found.outages !== null) {
    const { times, host } = found.outages;
    said.push(
      times === 1
        ? `It began within 5 minutes of ${host} going out of reach, ${onDay(found.outages, now)}.`
        : `It began within 5 minutes of a host going out of reach ${often(times)}, ${onDay(found.outages, now)} with ${host}.`,
    );
  }
  if (found.beside !== null) {
    const { times, issue_id, name, together } = found.beside;
    const link = <Link href={`/issues/${String(issue_id)}`}>{name}</Link>;
    said.push(
      times === 1 ? (
        <>
          It began {together ? "together with" : "within an hour of"} {link},
          which alerted, {onDay(found.beside, now)}.
        </>
      ) : (
        <>
          It began within an hour of something that alerted {often(times)},{" "}
          {onDay(found.beside, now)} with {link}.
        </>
      ),
    );
  }
  if (found.alerts !== null) {
    said.push(
      `It alerted ${often(found.alerts.times)}, ${onDay(found.alerts, now)}.`,
    );
  }
  if (found.worse !== null) {
    said.push(
      `It got worse ${often(found.worse.times)}, ${onDay(found.worse, now)}.`,
    );
  }
  if (found.fix_noted) said.push("You wrote down what fixed it before.");
  if (found.will_fix) said.push("You said you would fix it.");
  return said.slice(0, MOST_SIGNS);
}

// What helps to judge it and suggests nothing by itself.
export function around(found: Evidence): string[] {
  const said: string[] = [];
  if (found.days_seen > 0) {
    said.push(`Seen on ${count(found.days_seen)} of the last 14 days.`);
  }
  if (found.returns > 0) said.push(`It came back ${often(found.returns)}.`);
  return said;
}

const NO_SIGN =
  "Panoptes found no sign of more to it: it has not alerted or got worse, and nothing that alerted began with it.";

function noSigns(issues: number): string {
  return issues === 1
    ? NO_SIGN
    : "Panoptes found no sign of more to any of them: none has alerted or got worse, and nothing that alerted began with them.";
}

// How much a rule or a pin takes, in one sentence.
export function coveredWords(found: Covered, rule: boolean): string {
  if (found.issues === 0 && found.cut_short) {
    return "It matches nothing in the part Panoptes read.";
  }
  if (found.issues === 0) {
    return rule
      ? "It matches nothing Panoptes kept from the last 30 days."
      : "No issue of this service was seen in the last 30 days.";
  }
  // A pin is on one service, which the question names.
  if (!rule) {
    return `It covers ${plural(found.issues, "issue")} from the last 30 days.`;
  }
  const named = found.services.slice(0, MOST_NAMED);
  const rest = found.services.length - named.length;
  if (rest > 0) named.push(plural(rest, "other service"));
  const where =
    named.length === 1
      ? (named[0] ?? "")
      : `${named.slice(0, -1).join(", ")} and ${named[named.length - 1] ?? ""}`;
  const open =
    found.open === 0
      ? found.cut_short
        ? ""
        : " None is open now."
      : ` ${count(found.open)} ${found.open === 1 ? "is" : "are"} open now and would be resolved.`;
  return `It covers ${found.cut_short ? "at least " : ""}${plural(found.issues, "issue")} from the last 30 days, on ${where}.${open}`;
}

export function savedWords(alerts: number, rule: boolean): string | null {
  if (alerts === 0) return null;
  return `${rule ? "Ignoring it" : "This choice"} would have saved you up to ${plural(alerts, "alert")} in 30 days.`;
}

// Whether a choice of severity is one that tells the owner less.
export function quieter(from: Pin | null, to: Pin | null): boolean {
  return (
    to !== from && (to === "ignore" || (to === "digest" && from !== "ignore"))
  );
}

type Read<T> =
  | { kind: "reading" }
  | { kind: "read"; found: T }
  | { kind: "failed"; message: string };

// Read afresh each time it is drawn for something else: a decision rests on
// it. Nothing waits for it.
function useFound<T>(
  key: string,
  read: (signal: AbortSignal) => Promise<T>,
): Read<T> {
  const [shown, setShown] = useState<{ key: string; read: Read<T> }>({
    key,
    read: { kind: "reading" },
  });
  useEffect(() => {
    const controller = new AbortController();
    setShown({ key, read: { kind: "reading" } });
    read(controller.signal).then(
      (found) => {
        if (!controller.signal.aborted)
          setShown({ key, read: { kind: "read", found } });
      },
      (caught: unknown) => {
        if (!controller.signal.aborted)
          setShown({
            key,
            read: { kind: "failed", message: messageOf(caught) },
          });
      },
    );
    return () => {
      controller.abort();
    };
  }, [key]);
  // What was found for another choice is never shown for this one.
  return shown.key === key ? shown.read : { kind: "reading" };
}

function Part(props: { children: ComponentChildren }) {
  const id = useId();
  return (
    <section class="evi" aria-labelledby={id}>
      <h4 id={id}>Is there more to it?</h4>
      {props.children}
    </section>
  );
}

function Waiting(props: {
  read: { kind: "reading" } | { kind: "failed"; message: string };
}) {
  return props.read.kind === "reading" ? (
    <p role="status">Reading what Panoptes knows of it.</p>
  ) : (
    <p role="alert">
      {`What Panoptes knows of it could not be read. ${props.read.message}`}
    </p>
  );
}

function Marked(props: { sign: boolean; children: ComponentChildren }) {
  return (
    <li class={props.sign ? "sign" : undefined}>
      <span class="evi-mark" aria-hidden="true">
        {props.sign ? "!" : "·"}
      </span>
      <span>{props.children}</span>
    </li>
  );
}

const LOGS_SAID: Record<string, string> = {
  sent: "It read the lines around it.",
  sent_before: "It was sent the lines around it earlier in this conversation.",
  none: "No lines around it could be had, so it answered without them.",
};

type Answered = { text: string; logs: string };

function AskModel(props: {
  issue: number;
  found: OneEvidence;
  onAsked?: () => void;
}) {
  const { found } = props;
  const [asking, setAsking] = useState(false);
  const [answer, setAnswer] = useState<Answered | null>(null);
  const [refusal, setRefusal] = useState<string | null>(null);
  const live = useRef(true);
  const said = useRef<HTMLDivElement>(null);
  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);
  // The button that was pressed has gone. A focus that has moved on since, to
  // the reason being typed, stays where it is: letters are keys elsewhere.
  useEffect(() => {
    const active = document.activeElement;
    if (answer !== null && (active === null || active === document.body)) {
      said.current?.focus();
    }
  }, [answer]);

  async function ask() {
    if (asking) return;
    setAsking(true);
    setRefusal(null);
    try {
      const read = await askAbout(
        { kind: "issue", id: props.issue },
        MORE_QUESTION,
        true,
      );
      // The page reads the conversation again even once the question is shut.
      props.onAsked?.();
      if (!live.current) return;
      const turns = read.thread?.turns ?? [];
      const last = turns.filter((turn) => turn.role === "model").pop();
      setAnswer({ text: last?.text ?? "", logs: read.logs ?? "none" });
    } catch (caught) {
      if (live.current) setRefusal(messageOf(caught));
    } finally {
      if (live.current) setAsking(false);
    }
  }

  if (answer !== null) {
    return (
      <div
        ref={said}
        class="evi-answer"
        role="group"
        aria-label="What the model says"
        tabIndex={-1}
      >
        <b>What the model says</b>
        {paragraphs(answer.text).map((part, index) => (
          <p key={index}>{part}</p>
        ))}
        <small>
          {LOGS_SAID[answer.logs] ?? ""} Ask it more in this issue&rsquo;s
          conversation.
        </small>
      </div>
    );
  }
  return (
    <div class="evi-ask">
      <button
        type="button"
        class="iss-btn sm"
        aria-disabled={asking ? "true" : undefined}
        onClick={() => {
          void ask();
        }}
      >
        {asking ? "Asking the model…" : "Ask the model if there’s more to it"}
      </button>
      <small>
        {`Sends the lines around it too. Uses 1 of the ${count(found.questions_left)} ${found.questions_left === 1 ? "question" : "questions"} left in its conversation.`}
      </small>
      {refusal !== null && <p role="alert">{refusal}</p>}
    </div>
  );
}

function One(props: { issue: number; onAsked?: () => void }) {
  const now = Date.now();
  const read = useFound(String(props.issue), (signal) =>
    api<OneEvidence>(
      "GET",
      `/api/issues/${String(props.issue)}/evidence`,
      undefined,
      signal,
    ),
  );
  if (read.kind !== "read") {
    return (
      <Part>
        <Waiting read={read} />
      </Part>
    );
  }
  const { found } = read;
  const marked = signs(found, now);
  return (
    <Part>
      {marked.length === 0 && <p>{NO_SIGN}</p>}
      <ul>
        {marked.map((sign, index) => (
          <Marked key={index} sign>
            {sign}
          </Marked>
        ))}
        {around(found).map((words) => (
          <Marked key={words} sign={false}>
            {words}
          </Marked>
        ))}
      </ul>
      {found.kept_days !== null && (
        <p>
          {`It is older than the ${count(found.kept_days)} days of history Panoptes keeps, so there may have been more before that.`}
        </p>
      )}
      {found.windows.length > 0 && (
        <details class="evi-lines">
          <summary>
            {found.windows.length === 1
              ? "Lines around it as it began"
              : `Lines around it, the last ${count(found.windows.length)} times it began`}
          </summary>
          <KeptWindows windows={found.windows} open />
        </details>
      )}
      {found.questions_left > 0 && (
        <div aria-live="polite">
          <AskModel
            issue={props.issue}
            found={found}
            {...(props.onAsked === undefined ? {} : { onAsked: props.onAsked })}
          />
        </div>
      )}
    </Part>
  );
}

function Worth(props: { found: Covered }) {
  const { found } = props;
  const now = Date.now();
  const more = found.worth_total - found.worth.length;
  if (found.issues === 0) return null;
  if (found.worth.length === 0) return <p>{noSigns(found.issues)}</p>;
  return (
    <>
      <ul>
        {found.worth.map(({ issue, evidence }) => (
          <Marked key={issue.id} sign>
            <Link href={`/issues/${String(issue.id)}`}>{issue.name}</Link>{" "}
            {`on ${issue.on}. `}
            {signs(evidence, now).map((sign, index) => (
              <span key={index}>{sign} </span>
            ))}
          </Marked>
        ))}
      </ul>
      {more > 0 && (
        <p>
          {`${count(more)} more ${more === 1 ? "has" : "have"} something like this.`}
        </p>
      )}
    </>
  );
}

// Several issues, or what a rule or a service's pin would take.
export function Weigh(props: { of: Weighed }) {
  const { of } = props;
  const rule = of.what === "rule";
  const read = useFound(JSON.stringify(of), (signal) =>
    api<Covered>("POST", "/api/evidence", of, signal),
  );
  if (read.kind !== "read") {
    return (
      <Part>
        <Waiting read={read} />
      </Part>
    );
  }
  const { found } = read;
  const saved = of.what === "issues" ? null : savedWords(found.alerts, rule);
  return (
    <Part>
      {of.what !== "issues" && <p>{coveredWords(found, rule)}</p>}
      <Worth found={found} />
      {of.what === "rule" && of.value !== undefined && (
        <p>
          Looked for in the titles and the sample lines Panoptes kept, not in
          every line logged.
        </p>
      )}
      {found.cut_short && (
        <p>There was too much to read it all, so there may be more.</p>
      )}
      {saved !== null && <p>{saved}</p>}
    </Part>
  );
}

// The part as it is drawn in a question about one issue or several.
export function MoreToIt(props: { issues: number[]; onAsked?: () => void }) {
  const [only, ...rest] = props.issues;
  if (only === undefined) return null;
  return rest.length === 0 ? (
    <One
      issue={only}
      {...(props.onAsked === undefined ? {} : { onAsked: props.onAsked })}
    />
  ) : (
    <Weigh of={{ what: "issues", issue_ids: props.issues }} />
  );
}

const PINNED: Record<Pin, string> = {
  alert: "Always alert",
  digest: "Digest only",
  ignore: "Noise",
};

// Asked before a pin that tells the owner less. The focus goes back to what
// asked it, a severity's field, however it ends.
export function PinQuestion(props: {
  pin: Pin;
  // What is pinned: "this issue", or "everything on app".
  subject: string;
  of: { issue: number } | { stream: number };
  onPin: () => void;
  onCancel: () => void;
  onAsked?: () => void;
}) {
  const heading = useRef<HTMLHeadingElement>(null);
  const asked = useRef<Element | null>(null);
  const id = useId();
  useEffect(() => {
    asked.current = document.activeElement;
    heading.current?.focus();
  }, []);
  function end(then: () => void) {
    if (asked.current instanceof HTMLElement) asked.current.focus();
    then();
  }
  return (
    <div
      class="iss-ask"
      role="group"
      aria-labelledby={id}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        event.stopPropagation();
        end(props.onCancel);
      }}
    >
      <h3 id={id} ref={heading} tabIndex={-1}>
        {`Pin ${props.subject} to ${PINNED[props.pin]}?`}
      </h3>
      <p>
        {props.pin === "digest"
          ? "It will no longer alert you, and goes in your digest instead."
          : "It will no longer alert you or go in your digest."}
        {"stream" in props.of &&
          " An issue with a choice of its own keeps it, and one you watch still tells you as you asked."}
      </p>
      {"issue" in props.of ? (
        <MoreToIt
          issues={[props.of.issue]}
          {...(props.onAsked === undefined ? {} : { onAsked: props.onAsked })}
        />
      ) : (
        <Weigh of={{ what: "pin", stream_id: props.of.stream }} />
      )}
      <div class="iss-acts">
        <button
          type="button"
          class="iss-btn primary"
          onClick={() => {
            end(props.onPin);
          }}
        >
          Pin it
        </button>
        <button
          type="button"
          class="iss-btn quiet"
          onClick={() => {
            end(props.onCancel);
          }}
        >
          Cancel
        </button>
      </div>
    </div>
  );
}
