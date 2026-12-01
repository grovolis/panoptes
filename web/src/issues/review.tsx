import { Fragment } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count, longDate } from "../format";
import { patternParts } from "../pattern";
import { Link, navigate, useQuery } from "../router";
import { useSources } from "../streams";
import { ErrorAlert, messageOf, useTitle } from "../ui";
import { type IssueDetail, type IssueRow, linesOf, Redacted } from "./issue";
import { typing, modalOpen, useFinePointer, useKeysSetting } from "./keys";
import { kindText, TypeGlyph, typeOf } from "./ledger";
import {
  COPIED_DETAILS,
  copyDetails,
  type ListAction,
  ListActions,
  type ListActionsValue,
  RowControls,
  rowSuggestion,
  runAction,
} from "./list-actions";
import { address, filterParams, filtersOf } from "./list";
import { rateWords } from "./rate";
import { headlineText, isLive } from "./row";
import { Strip } from "./strip";
import type { Bucket } from "./todo";
import { doneWords, undoOf } from "./undo";

// The groups whose suggestions are reviewed, in the page's order. Set aside
// keeps its own way of clearing its suggestions.
const GROUPS: Bucket[] = ["needs", "live", "wait", "stopped"];
// As many as the hub gives for one read of a group.
const LIMIT = 200;
const LINES_SHOWN = 3;
const QUIET_DAY = Array<number>(24).fill(0);

const MUTE_MINUTES: Record<string, number> = {
  mute_hour: 60,
  mute_day: 1440,
  mute_week: 10080,
};

const EFFECTS: Record<string, string> = {
  fix: "Copies what Panoptes knows as one block of text. Nothing on the issue changes.",
  resolve: "Marks it resolved. If it happens again it comes back as Returned.",
  pin_ignore:
    "Sets it to Noise. It is never alerted or put in the digest, and stays under Set aside.",
  pin_digest:
    "Sets it to Digest only. It is never alerted, whatever is found later.",
  pin_alert:
    "Sets it to Always alert. Each time it comes back or gets worse, you are alerted.",
};

// What accepting a suggestion does, in Panoptes's own words for each kind.
// `now` is the hub's clock, from which a mute's end is told.
export function effectWords(
  action: string,
  issue: IssueDetail | IssueRow,
  now: number,
): string {
  const minutes = MUTE_MINUTES[action];
  if (minutes !== undefined) {
    const until = now + minutes * 60_000;
    // A mute that ends today ends at a time; a later one on a day.
    const when =
      new Date(until).toDateString() === new Date(now).toDateString()
        ? clock(until, now)
        : longDate(until, now);
    return `It leaves this list and the digest until ${when}. If it gets worse before then, it comes back under Needs you.`;
  }
  if (action === "ignore_pattern") {
    return `Adds one ignore rule for this pattern on the ${issue.stream?.name ?? ""} stream. Lines that match are no longer counted or sent to the model.`;
  }
  return EFFECTS[action] ?? "";
}

// The card is the confirm, so an ignore's label asks nothing more.
function actionLabel(issue: IssueRow): string {
  return rowSuggestion(issue)?.label.replace(/…$/, "") ?? "";
}

type Outcome = {
  kind: "accepted" | "skipped" | "other";
  word: string;
  undo: (() => Promise<void>) | null;
};

type Queue =
  | { kind: "reading" }
  | { kind: "failed"; message: string }
  | { kind: "read"; items: IssueRow[]; offset: number };

type GroupPage = { issues: IssueRow[]; now_ms?: number };

type Detail =
  | { id: number; kind: "read"; issue: IssueDetail }
  | { id: number; kind: "failed"; message: string };

function newestSample(issue: IssueDetail) {
  let newest: IssueDetail["samples"][number] | undefined;
  for (const sample of issue.samples) {
    if (newest === undefined || sample.at_ms >= newest.at_ms) newest = sample;
  }
  return newest;
}

function Title(props: { issue: IssueRow }) {
  const { issue } = props;
  if (issue.topic !== null && issue.topic !== "") return <>{issue.topic}</>;
  return (
    <>
      {patternParts(issue.title).map((part, i) =>
        typeof part === "string" ? (
          // The parts of one title never move, so the index is their key.
          <Fragment key={i}>{part}</Fragment>
        ) : (
          <span key={i} class="tok">
            {part.slot}
          </span>
        ),
      )}
    </>
  );
}

// An ignore shows the pattern its rule would match; anything else the
// newest lines stored, and an observation, which has none, its day alone.
function Lines(props: { issue: IssueRow; detail: Detail | null; now: number }) {
  const { issue, detail } = props;
  if (issue.kind === "observation") return null;
  if (issue.action === "ignore_pattern") {
    return (
      <div class="review-lines">
        <span>The pattern the rule would match</span>
        <pre>{issue.title}</pre>
      </div>
    );
  }
  if (detail?.id !== issue.id) return null;
  if (detail.kind === "failed") {
    return (
      <div class="review-lines">
        <ErrorAlert message={detail.message} />
      </div>
    );
  }
  const sample = newestSample(detail.issue);
  if (sample === undefined) return null;
  const lines = linesOf(sample.text).slice(0, LINES_SHOWN);
  return (
    <div class="review-lines">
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

function tally(outcomes: Outcome[]): string {
  const n = (kind: Outcome["kind"]) =>
    count(outcomes.filter((o) => o.kind === kind).length);
  const other = outcomes.filter((o) => o.kind === "other").length;
  return other === 0
    ? `${n("accepted")} accepted, ${n("skipped")} skipped.`
    : `${n("accepted")} accepted, ${n("other")} done another way, ${n("skipped")} skipped.`;
}

// Nothing a key does reaches a control that takes Enter itself.
function pressable(target: EventTarget | null): boolean {
  return (
    target instanceof Element &&
    target.closest("button, a[href], summary, input, [role='button']") !== null
  );
}

function menuOpen(): boolean {
  return document.querySelector(".review .menu, .review .confirm") !== null;
}

// The suggestions as the band counts them, under the list's filters, taken
// one at a time: accepted, skipped or answered another way.
export function ReviewPage() {
  useTitle("Review suggestions");
  const query = useQuery();
  const filters = filtersOf(query);
  const listHref = address({ ...filters, status: "open", group: "todo" });
  const search = filterParams({ ...filters, status: "open" }).toString();
  const sources = useSources();
  const kinds = new Map((sources ?? []).map((s) => [s.id, s.kind]));
  const fine = useFinePointer();
  const [keysSetting] = useKeysSetting();
  const keysOn = fine && keysSetting;

  const [queue, setQueue] = useState<Queue>({ kind: "reading" });
  const [outcomes, setOutcomes] = useState<ReadonlyMap<number, Outcome>>(
    new Map(),
  );
  // The changes in the order they were made, by place in the queue.
  const [made, setMade] = useState<number[]>([]);
  const [busy, setBusy] = useState(false);
  const busyNow = useRef(false);
  const [error, setError] = useState<string | null>(null);
  const [other, setOther] = useState(false);
  const [detail, setDetail] = useState<Detail | null>(null);
  const doneHeading = useRef<HTMLHeadingElement>(null);
  const position = useRef<HTMLSpanElement>(null);
  // Set when the review moves on, so that the focus leaves the pressed
  // button: on the next card's Skip, Enter would skip again.
  const moved = useRef(false);
  const sideId = useId();
  const positionId = useId();

  useEffect(() => {
    const ask = new AbortController();
    setQueue({ kind: "reading" });
    // Outcomes are kept by place in the queue, which a new read reorders.
    setOutcomes(new Map());
    setMade([]);
    setOther(false);
    setError(null);
    Promise.all(
      GROUPS.map((group) => {
        const params = new URLSearchParams(search);
        params.set("bucket", group);
        params.set("suggested", "1");
        params.set("limit", String(LIMIT));
        return api<GroupPage>(
          "GET",
          `/api/issues?${params.toString()}`,
          undefined,
          ask.signal,
        );
      }),
    ).then(
      (pages) => {
        const hub = pages[0]?.now_ms;
        setQueue({
          kind: "read",
          items: pages.flatMap((p) => p.issues),
          offset: hub === undefined ? 0 : hub - Date.now(),
        });
      },
      (caught: unknown) => {
        if (!ask.signal.aborted) {
          setQueue({ kind: "failed", message: messageOf(caught) });
        }
      },
    );
    return () => {
      ask.abort();
    };
  }, [search]);

  const items = queue.kind === "read" ? queue.items : [];
  const offset = queue.kind === "read" ? queue.offset : 0;
  const hubNow = () => Date.now() + offset;
  const now = hubNow();
  const at = items.findIndex((_, i) => !outcomes.has(i));
  const current = at === -1 ? undefined : items[at];
  const finished = queue.kind === "read" && items.length > 0 && at === -1;

  useEffect(() => {
    if (current === undefined) return;
    const ask = new AbortController();
    const id = current.id;
    api<IssueDetail>(
      "GET",
      `/api/issues/${String(id)}`,
      undefined,
      ask.signal,
    ).then(
      (issue) => {
        if (!ask.signal.aborted) setDetail({ id, kind: "read", issue });
      },
      (caught: unknown) => {
        if (!ask.signal.aborted) {
          setDetail({ id, kind: "failed", message: messageOf(caught) });
        }
      },
    );
    return () => {
      ask.abort();
    };
  }, [current?.id]);

  useEffect(() => {
    if (finished) doneHeading.current?.focus();
  }, [finished]);

  useEffect(() => {
    if (moved.current && current !== undefined) position.current?.focus();
    moved.current = false;
  }, [at]);

  function record(place: number, outcome: Outcome) {
    moved.current = true;
    setOutcomes((was) => new Map(was).set(place, outcome));
    if (outcome.kind !== "skipped") setMade((was) => [...was, place]);
    setOther(false);
    setError(null);
  }

  async function run(work: () => Promise<void>) {
    if (busyNow.current) return;
    busyNow.current = true;
    setBusy(true);
    setError(null);
    try {
      await work();
    } finally {
      busyNow.current = false;
      setBusy(false);
    }
  }

  async function apply(
    place: number,
    issue: IssueRow,
    action: ListAction,
    kind: "accepted" | "other",
  ) {
    const outcome = await runAction([issue], action);
    const failed = outcome.failed[0];
    if (failed !== undefined) {
      setError(failed.message);
      return;
    }
    const answer = outcome.done[0];
    // Changed already by a pass or another tab, or not one this action
    // fits: nothing was done here.
    if (answer === undefined) {
      record(place, { kind: "skipped", word: "Skipped", undo: null });
      return;
    }
    record(place, {
      kind,
      word: kind === "accepted" ? "Accepted" : doneWords(action),
      undo: undoOf(action, issue, answer, hubNow),
    });
  }

  function accept() {
    if (current === undefined) return;
    const place = at;
    const issue = current;
    const suggested = rowSuggestion(issue);
    if (suggested === null) return;
    void run(async () => {
      if (suggested.run === "copy") {
        const said = await copyDetails(issue);
        if (said === COPIED_DETAILS) {
          record(place, { kind: "accepted", word: "Accepted", undo: null });
        } else {
          setError(said);
        }
        return;
      }
      const action: ListAction =
        suggested.run === "ignore" ? { kind: "ignore" } : suggested.run;
      await apply(place, issue, action, "accepted");
    });
  }

  function skip() {
    if (current === undefined || busyNow.current) return;
    record(at, { kind: "skipped", word: "Skipped", undo: null });
  }

  function forget(place: number) {
    setOutcomes((was) => {
      const next = new Map(was);
      next.delete(place);
      return next;
    });
    setMade((was) => was.filter((p) => p !== place));
  }

  // The latest change that can be taken back, which is reviewed again.
  function undoLast(): boolean {
    const place = [...made].reverse().find((p) => outcomes.get(p)?.undo);
    const undo = place === undefined ? null : outcomes.get(place)?.undo;
    if (place === undefined || undo == null) return false;
    void run(async () => {
      try {
        await undo();
        forget(place);
      } catch (caught) {
        setError(messageOf(caught));
      }
    });
    return true;
  }

  // Every change taken back, the latest first, and the review begun again;
  // one that fails stops it there, with the rest still as they were.
  function undoAll() {
    void run(async () => {
      for (const place of [...made].reverse()) {
        const undo = outcomes.get(place)?.undo;
        if (undo == null) continue;
        try {
          await undo();
        } catch (caught) {
          setError(messageOf(caught));
          return;
        }
        forget(place);
      }
      setOutcomes(new Map());
      setMade([]);
    });
  }

  // The row's controls close first; the page is left only when nothing is
  // open.
  function escape() {
    if (other) setOther(false);
    else navigate(listHref);
  }

  const latest = useRef({ accept, skip, undoLast, escape });
  latest.current = { accept, skip, undoLast, escape };
  useEffect(() => {
    if (!keysOn) return;
    function down(event: KeyboardEvent) {
      if (event.defaultPrevented || event.repeat) return;
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (typing(event.target) || modalOpen(event.target)) return;
      if (menuOpen()) return;
      const act = latest.current;
      const name = event.key.toLowerCase();
      if (name === "escape") {
        event.preventDefault();
        act.escape();
      } else if (name === "enter") {
        if (pressable(event.target)) return;
        event.preventDefault();
        act.accept();
      } else if (name === "s") {
        event.preventDefault();
        act.skip();
      } else if (name === "z") {
        if (act.undoLast()) event.preventDefault();
      }
    }
    document.addEventListener("keydown", down);
    return () => {
      document.removeEventListener("keydown", down);
    };
  }, [keysOn]);

  // Do something else… runs the row's own controls on this one issue.
  const controls: ListActionsValue = {
    selected: new Set(),
    toggle: () => {},
    act: (issues, action) => {
      const issue = issues[0];
      if (issue === undefined || current === undefined) {
        return Promise.resolve();
      }
      const place = at;
      return run(() => apply(place, issue, action, "other"));
    },
    busy,
    failures: new Map(),
    opened: () => {},
    selectAll: () => {},
    done: new Map(),
    undo: () => {},
    undoLast: () => {},
    copy: () => {},
    // The card reads its issue's detail itself.
    assessed: () => {},
  };

  const head = (
    <div class="review-top">
      <Link href={listHref} class="review-crumb">
        <svg width="12" height="12" viewBox="0 0 14 14" aria-hidden="true">
          <path
            d="M8.5 3l-4 4 4 4"
            fill="none"
            stroke="currentColor"
            stroke-width="1.6"
            stroke-linecap="round"
            stroke-linejoin="round"
          />
        </svg>
        Issues
      </Link>{" "}
      <h1>Review suggestions</h1>{" "}
      <p>
        One at a time. Nothing is applied until you accept it, and each one can
        be undone.
      </p>
    </div>
  );

  if (queue.kind === "reading") {
    return (
      <>
        {head}
        <p class="muted" role="status">
          Reading the suggestions.
        </p>
      </>
    );
  }
  if (queue.kind === "failed") {
    return (
      <>
        {head}
        <ErrorAlert message={queue.message} />
      </>
    );
  }
  if (items.length === 0) {
    return (
      <>
        {head}
        <div class="review">
          <section class="review-card surface">
            <div class="review-done">
              <h2>Nothing to review.</h2>
              <p>No open issue under these filters has a suggestion waiting.</p>
              <div>
                <Link href={listHref} class="review-btn primary">
                  Back to Issues
                </Link>
              </div>
            </div>
          </section>
        </div>
      </>
    );
  }

  const shown = outcomes.size === 0 ? [] : [...outcomes.values()];
  const kbd = (key: string) =>
    keysOn ? <kbd aria-hidden="true">{key}</kbd> : null;

  return (
    <>
      {head}
      <div class="review">
        <section class="review-card surface" aria-labelledby={positionId}>
          <div class="review-head">
            <span
              id={positionId}
              ref={position}
              class="review-position"
              role="status"
              tabIndex={-1}
            >
              {current === undefined
                ? "Done"
                : `Suggestion ${String(at + 1)} of ${String(items.length)}`}
            </span>
            <div class="review-bars" aria-hidden="true">
              {items.map((item, i) => {
                const o = outcomes.get(i);
                const state =
                  o === undefined
                    ? i === at
                      ? "now"
                      : ""
                    : o.kind === "skipped"
                      ? "skipped"
                      : "changed";
                return <span key={item.id} class={state} />;
              })}
            </div>
          </div>
          {current !== undefined ? (
            <>
              <div class="review-body">
                <div class="review-intro">
                  <div class="review-where">
                    <span class={`review-type type-${typeOf(current)}`}>
                      <TypeGlyph type={typeOf(current)} />
                      {kindText(current)}
                    </span>{" "}
                    <b>{current.source.name}</b>{" "}
                    <span>
                      {current.stream?.name ??
                        (kinds.get(current.source.id) === "home_assistant"
                          ? "The whole instance"
                          : "The whole host")}
                    </span>
                  </div>{" "}
                  <h2 class="review-title">
                    <Title issue={current} />
                  </h2>{" "}
                  {current.summary !== null && current.summary !== "" && (
                    <p class="review-prose">{current.summary}</p>
                  )}
                </div>{" "}
                <div class="review-well">
                  <span>Panoptes suggests</span>{" "}
                  <span class="review-action">{actionLabel(current)}</span>{" "}
                  {current.action_reason !== null &&
                    current.action_reason !== undefined &&
                    current.action_reason !== "" && (
                      <p>{current.action_reason}</p>
                    )}{" "}
                  <p class="review-effect">
                    {effectWords(current.action ?? "", current, now)}
                  </p>
                </div>{" "}
                <div class="review-evidence">
                  <div class="review-day">
                    <span>Last 24 hours</span>{" "}
                    <Strip
                      hours={current.last_day ?? QUIET_DAY}
                      present={current.present ?? null}
                      live={isLive(current.last_seen_ms, now)}
                    />{" "}
                    <span>
                      <b>{rateWords(current, now).rate}</b>{" "}
                      <span>{`${count(current.count)} seen since ${longDate(current.first_seen_ms, now)}`}</span>
                    </span>
                  </div>{" "}
                  <Lines issue={current} detail={detail} now={now} />
                </div>
                <ErrorAlert message={error} />
              </div>
              <div class="review-foot">
                <button
                  type="button"
                  class="review-btn primary"
                  aria-keyshortcuts={keysOn ? "Enter" : undefined}
                  aria-disabled={busy ? "true" : undefined}
                  onClick={accept}
                >
                  {actionLabel(current)}
                  {kbd("Enter")}
                </button>{" "}
                <button
                  type="button"
                  class="review-btn"
                  aria-keyshortcuts={keysOn ? "S" : undefined}
                  aria-disabled={busy ? "true" : undefined}
                  onClick={skip}
                >
                  Skip
                  {kbd("S")}
                </button>{" "}
                <button
                  type="button"
                  class="review-btn quiet"
                  aria-expanded={other ? "true" : "false"}
                  onClick={() => {
                    setOther(!other);
                  }}
                >
                  Do something else…
                </button>{" "}
                <Link
                  href={`/issues/${String(current.id)}`}
                  class="review-open"
                  state={{
                    from: window.location.pathname + window.location.search,
                  }}
                >
                  Open the issue
                </Link>
              </div>
              {other && (
                <div class="review-else">
                  <ListActions.Provider value={controls}>
                    <RowControls issue={current} />
                  </ListActions.Provider>
                </div>
              )}
            </>
          ) : (
            <div class="review-done">
              <h2 ref={doneHeading} tabIndex={-1}>
                All reviewed.
              </h2>
              <p>
                {tally(shown)} Anything you skipped keeps its suggestion in its
                row.
              </p>
              <div>
                <Link href={listHref} class="review-btn primary">
                  Back to Issues
                </Link>{" "}
                <button
                  type="button"
                  class="review-btn"
                  aria-disabled={busy ? "true" : undefined}
                  onClick={undoAll}
                >
                  Undo all
                </button>
              </div>
              <ErrorAlert message={error} />
            </div>
          )}
        </section>
        <aside class="review-aside">
          <section class="review-side surface" aria-labelledby={sideId}>
            <h2 id={sideId}>In this review</h2>
            {items.map((item, i) => {
              const o = outcomes.get(i);
              const state =
                o === undefined
                  ? i === at
                    ? "now"
                    : ""
                  : o.kind === "skipped"
                    ? ""
                    : "changed";
              return (
                <div
                  key={item.id}
                  class={`review-side-row ${state}`.trim()}
                  aria-current={i === at ? "step" : undefined}
                >
                  <span class="review-mark" aria-hidden="true" />{" "}
                  <div>
                    <span>{headlineText(item)}</span>{" "}
                    <span>{`${actionLabel(item)} · ${item.source.name}`}</span>{" "}
                    <span>
                      {o?.word ?? (i === at ? "Reviewing now" : "Up next")}
                    </span>
                  </div>
                </div>
              );
            })}
          </section>
          {keysOn && (
            <p class="review-hint">
              <span>
                <kbd>Enter</kbd> accept
              </span>{" "}
              <span>
                <kbd>S</kbd> skip
              </span>{" "}
              <span>
                <kbd>Z</kbd> undo
              </span>{" "}
              <span>
                <kbd>Esc</kbd> back to Issues
              </span>
            </p>
          )}
        </aside>
      </div>
    </>
  );
}
