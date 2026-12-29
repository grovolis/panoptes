import type { JSX } from "preact";
import { useEffect, useId, useState } from "preact/hooks";

import { api } from "../api";
import { Bullet, Strip } from "../charts";
import { clock, count, plural, rate } from "../format";
import { BellIcon, ChangeIcon, ContainerIcon } from "../icons";
import { Link } from "../router";
import { amendToast, useToast } from "../toast";
import { Button, Chip, Held, messageOf, State } from "../ui";
import {
  type Change,
  changeRow,
  type HandledBody,
  type HandledRow,
  handledRows,
  issueName,
  type Problem,
  rateNow,
  type Suggestion,
  type SuggestionsBody,
  lookedWords,
  trendWords,
  whereOf,
} from "./model";
import type { Beside } from "./reads";

const NOT_READ =
  "This could not be read. It is read again with the hub's next read.";

const ABOUT: Record<HandledRow["about"], () => JSX.Element> = {
  alert: BellIcon,
  container: ContainerIcon,
  change: ChangeIcon,
};

// What was dealt with without the owner. On a day with nothing needing them
// it stands under the verdict, where the needs would; otherwise it is a panel
// of its own beside what changed.
export function Handled(props: {
  handled: Beside<HandledBody>;
  now: number;
  today: boolean;
}) {
  const id = useId();
  const { body, failed } = props.handled;
  const rows = body === null ? [] : handledRows(body, props.now);
  return (
    <section
      class={props.today ? "handled" : "panel section"}
      aria-labelledby={id}
    >
      {props.today ? (
        <h2 class="label" id={id}>
          Handled without you today
        </h2>
      ) : (
        <div class="heading">
          <h2 class="h2" id={id}>
            Handled without you
          </h2>
        </div>
      )}
      {body === null && !failed ? (
        <Held words="Reading what was handled." count={2} shape="row" />
      ) : rows.length > 0 ? (
        <ul class="calm">
          {rows.map((row) => {
            const About = ABOUT[row.about];
            return (
              <li key={row.key}>
                <Link class="well" href={row.href}>
                  <Chip>
                    <About />
                    {row.time}
                  </Chip>
                  <b>{row.title}</b>
                  <span class="sub">{row.note}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      ) : (
        <p class="sub">
          {body === null
            ? NOT_READ
            : "Nothing has had to be handled in the last 24 hours: no maintenance, and no alert that resolved by itself."}
        </p>
      )}
    </section>
  );
}

// The most changes listed before the rest are folded away.
const FIRST_CHANGES = 10;

export function Changes(props: {
  changes: Beside<{ changes: Change[]; more: boolean }>;
  // When the owner last looked; null where they never did.
  since: number | null;
  // The time the list starts from.
  from: number;
  // Whether the hub has said when they last looked.
  known: boolean;
  now: number;
}) {
  const id = useId();
  const [all, setAll] = useState(false);
  const { body, failed } = props.changes;
  const rows = (body?.changes ?? [])
    .filter((change) => change.at_ms > props.from)
    .flatMap((change, at) => {
      const row = changeRow(change, at);
      return row === null ? [] : [row];
    });
  const shown = all ? rows : rows.slice(0, FIRST_CHANGES);
  const folded = rows.length - shown.length;
  return (
    <section class="panel section" aria-labelledby={id}>
      <div class="heading">
        <h2 class="h2" id={id}>
          {props.since === null
            ? "Changed in the last 24 hours"
            : "Changed since you last looked"}
        </h2>
        {props.since !== null && (
          <span class="sub">{lookedWords(props.since, props.now)}</span>
        )}
        <Link class="more" href="/timeline">
          Everything today
        </Link>
      </div>
      {body === null ? (
        failed ? (
          <p class="sub">{NOT_READ}</p>
        ) : (
          <Held words="Reading what changed." count={4} shape="line" />
        )
      ) : rows.length === 0 ? (
        <p class="sub">
          {props.since === null
            ? "Nothing has changed in the last 24 hours."
            : "Nothing has changed since you last looked."}
        </p>
      ) : (
        <>
          <ul class="changes">
            {shown.map((row) => (
              <li key={row.key}>
                <State kind={row.kind}>{row.word}</State>
                <Link href={row.href}>{row.text}</Link>
                <span class="sub">{clock(row.atMs, props.now)}</span>
              </li>
            ))}
          </ul>
          {folded > 0 && (
            <p class="foot">
              <Button
                quiet
                onClick={() => {
                  setAll(true);
                }}
              >
                {`Show ${count(folded)} more`}
              </Button>
            </p>
          )}
          {body.more && folded === 0 && (
            <p class="sub foot">Older changes are not listed.</p>
          )}
        </>
      )}
    </section>
  );
}

// The most ongoing problems listed, with the way to them all.
export const MAX_KNOWN = 5;

// How a known problem goes, in words: how many patterns it takes, and its rate
// against its usual one or when it was last seen.
function knownWords(problem: Problem, now: number): string {
  const patterns =
    problem.members > 1 ? `${count(problem.members)} patterns. ` : "";
  return `${patterns}${trendWords(problem, now)}.`;
}

// Now against usual for what is counted; for a condition that holds or does
// not, the hours it held.
function KnownChart(props: { problem: Problem }) {
  const { problem } = props;
  const held = problem.lead.present ?? null;
  if (problem.lead.kind === "observation" && held !== null) {
    const hours = held.filter(Boolean).length;
    return (
      <Strip
        thin
        cells={held.map((on) => ({ level: on ? 2 : 0 }))}
        label={`It held in ${plural(hours, "hour")} of the last 24`}
      />
    );
  }
  const now = rateNow(problem.last_day);
  const usual = problem.baseline_per_hour ?? 0;
  return (
    <Bullet
      now={now}
      usual={usual}
      label={
        usual > 0
          ? `${count(now)} an hour now, usually ${rate(usual)}`
          : `${count(now)} an hour now, with no usual rate yet`
      }
    />
  );
}

export function Known(props: {
  ongoing: Beside<{ problems: Problem[]; tabs: Record<string, number> }>;
  // The page itself is still being read, which it says once for all of it.
  cold: boolean;
  now: number;
}) {
  const id = useId();
  const { body, failed } = props.ongoing;
  const total = body?.tabs.ongoing ?? 0;
  const problems = (body?.problems ?? []).slice(0, MAX_KNOWN);
  return (
    <section class="panel section carrying" aria-labelledby={id}>
      <div class="heading">
        <h2 class="h2" id={id}>
          Carrying on as usual
        </h2>
        {total > 0 && (
          <Chip href="/issues?tab=ongoing">
            <b>{count(total)}</b>
            {total === 1 ? "problem" : "problems"}
          </Chip>
        )}
      </div>
      {body === null ? (
        failed ? (
          <p class="sub">{NOT_READ}</p>
        ) : (
          <Held
            words={props.cold ? undefined : "Reading the known problems."}
            count={5}
            shape="row"
          />
        )
      ) : problems.length === 0 ? (
        <p class="sub">No known problem is going on.</p>
      ) : (
        <>
          <p class="sub">
            Each bar is its rate now. The tick is its usual rate.
          </p>
          <ul class="known">
            {problems.map((problem) => {
              const name = issueName(problem.lead);
              const where = whereOf(problem.lead.source, problem.lead.stream);
              const words = knownWords(problem, props.now);
              return (
                <li key={problem.lead.id}>
                  <State kind="ongoing" />
                  <Link
                    href={`/issues/${String(problem.lead.id)}`}
                    data-tip={`${name}, ${where}. ${words}`}
                  >
                    <b>{name}</b>
                    <span class="sub">{where}</span>
                    <span class="sub sr trend">{words}</span>
                  </Link>
                  <KnownChart problem={problem} />
                </li>
              );
            })}
          </ul>
          <p class="foot">
            <Link class="more" href="/issues?tab=ongoing">
              {`All ${count(total)} in Issues`}
            </Link>
          </p>
        </>
      )}
    </section>
  );
}

type Decision = "accept" | "dismiss";

const DONE: Record<Decision, string> = {
  accept: "Accepted.",
  dismiss: "Dismissed.",
};

function decisionPath(id: number, what: string): string {
  return `/api/suggestions/${String(id)}/${what}`;
}

// The first open suggestion, decided here; the rest are on Tuning. A
// decision takes it away at once and the next takes its place; a refusal
// brings it back and says why.
export function Waiting(props: {
  suggestions: Beside<SuggestionsBody>;
  onDecided: () => void;
}) {
  const id = useId();
  const toast = useToast();
  // Those decided here: "out" while the hub has yet to answer, "done" once
  // it has, until a read no longer lists them.
  const [gone, setGone] = useState<ReadonlyMap<number, "out" | "done">>(
    new Map(),
  );
  const body = props.suggestions.body;
  useEffect(() => {
    if (body === null) return;
    const listed = new Set(body.open.map((one) => one.id));
    setGone((was) => {
      const next = new Map(
        [...was].filter(([one, how]) => how === "out" || listed.has(one)),
      );
      return next.size === was.size ? was : next;
    });
  }, [body]);
  const open = body?.open.filter((one) => !gone.has(one.id)) ?? [];
  const first = open[0];
  if (body === null || first === undefined) return null;
  const hidden = body.open.length - open.length;

  function mark(one: number, how: "out" | "done" | null) {
    setGone((was) => {
      const next = new Map(was);
      if (how === null) next.delete(one);
      else next.set(one, how);
      return next;
    });
  }

  function decide(view: Suggestion, what: Decision) {
    mark(view.id, "out");
    const decided = api<Suggestion>("POST", decisionPath(view.id, what), {
      revision: view.revision,
    });
    toast(DONE[what], () => {
      // Brought back at once; the decision as the hub committed it is what
      // is undone, since the revision from before it would be refused.
      mark(view.id, null);
      decided
        .then((made) =>
          api<Suggestion>("POST", decisionPath(made.id, "undo"), {
            revision: made.revision,
          }),
        )
        .then(
          (undone) => {
            toast(undone.said ?? "Undone.");
          },
          (caught: unknown) => {
            mark(view.id, "done");
            toast(messageOf(caught));
          },
        )
        .finally(props.onDecided);
    });
    decided
      .then(
        (made) => {
          mark(view.id, "done");
          if (!made.undoable) amendToast(DONE[what], DONE[what], true);
        },
        (caught: unknown) => {
          // A refusal means the list has moved on since it was read.
          mark(view.id, null);
          toast(messageOf(caught));
        },
      )
      .finally(props.onDecided);
  }

  return (
    <section class="panel section waiting" aria-labelledby={id}>
      <div class="heading">
        <h2 class="h2" id={id}>
          A suggestion is waiting
        </h2>
        <Link class="more" href="/tuning">
          {`All ${count(Math.max(0, body.open_total - hidden))}`}
        </Link>
      </div>
      <p class="what-for">{first.title}</p>
      <p class="sub">{first.why}</p>
      <div class="acts">
        <Button
          primary
          onClick={() => {
            decide(first, "accept");
          }}
        >
          Accept
        </Button>
        <Button
          onClick={() => {
            decide(first, "dismiss");
          }}
        >
          Dismiss
        </Button>
      </div>
    </section>
  );
}
