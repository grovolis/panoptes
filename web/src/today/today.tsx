import type { ComponentChildren } from "preact";
import { useEffect, useId } from "preact/hooks";

import { clock, count, every, midnight, plural } from "../format";
import { useMedia } from "../media";
import { Link } from "../router";
import type { RunTiming } from "../run";
import { Button, Held, State, useTitle } from "../ui";
import { AssuranceLines, inDoubt } from "./assurance";
import { Changes, Handled, Known, Waiting } from "./columns";
import { HostDay } from "./hostday";
import {
  alertNames,
  type ChangesBody,
  changesSince,
  type DashboardBody,
  dayName,
  digestWords,
  firstHour,
  H,
  type HandledBody,
  type LanesBody,
  needBlocks,
  type ProblemsBody,
  sentence,
  type SpendBody,
  stagesOf,
  type StoriesBody,
  type SuggestionsBody,
  thingsOf,
  type TimelineBody,
  type TroubleBody,
  type Verdict,
} from "./model";
import { MAX_BLOCKS, NeedCard } from "./needs";
import {
  type Loaded,
  BESIDE,
  useBeside,
  useDashboard,
  useDetails,
  useLooked,
} from "./reads";
import { Sieve } from "./sieve";

// Where the stylesheet gives the narrowing's drawing way to its figures.
const PHONE = "(max-width: 820px)";

// "5 hosts and 96 services, read every 5 min. Last read 22:47."
function readLine(verdict: Verdict, intervalS: number, now: number): string {
  const what = `${plural(verdict.sources, "host")} and ${plural(verdict.streams, "service")}, read every ${every(intervalS)}.`;
  const next = verdict.next_run_ms;
  if (verdict.last_run_ms === null) {
    const first =
      next === null ? "" : ` The first is due at ${clock(next, now)}.`;
    return `${what} No run has finished yet.${first}`;
  }
  return `${what} Last read ${clock(verdict.last_run_ms, now)}.`;
}

// A line of facts: what else is going on, or what the hub is still waiting
// for.
function Lede(props: {
  body: DashboardBody;
  // The known problems that carry on, once they have been counted.
  ongoing: number | null;
  now: number;
}) {
  const { body, ongoing, now } = props;
  const { verdict } = body;
  if (verdict.state === "empty") {
    return (
      <p class="lede">
        No host is turned on. See <Link href="/hosts">Hosts</Link>.
      </p>
    );
  }
  if (verdict.state === "reading" || verdict.last_run_ms === null) {
    return <p class="lede">{readLine(verdict, body.interval_seconds, now)}</p>;
  }
  // Counted by a read of its own, whose place is kept until it answers.
  if (ongoing === null) return <p class="lede" />;
  if (ongoing === 0) return null;
  const one = ongoing === 1;
  const attention = verdict.state === "attention";
  return (
    <p class="lede">
      <Link href="/issues?tab=ongoing">
        {plural(ongoing, attention ? "other problem" : "known problem")}
      </Link>
      {attention
        ? ` ${one ? "is" : "are"} known and carrying on as usual.`
        : ` ${one ? "is" : "are"} carrying on as usual, and ${digestWords(body.next_digest_ms, now)} covers ${one ? "it" : "them"}.`}
    </p>
  );
}

// Why what the page shows may no longer be so, null while it is refreshed.
// That the hub's own reads have stopped is the Watching line's to say.
function staleText(loaded: Loaded, error: string | null, now: number) {
  const { body, at } = loaded;
  const limit = 2 * body.interval_seconds * 1000;
  // A refresh that failed says so at once: what is shown may have been kept
  // from an earlier visit.
  if (now - at > limit || error !== null) {
    const text = `This was read at ${clock(at, now)} and could not be refreshed since.`;
    return error === null ? text : `${text} ${error}`;
  }
  return null;
}

// The page's blocks before the hub has said anything of the day, at about
// the height they will have; the lede's held lines say it is being read.
function ColdDay(props: { phone: boolean }) {
  return (
    <>
      <Section title="The last 24 hours, host by host">
        <Held count={4} shape="row" />
      </Section>
      <Section
        title="What Panoptes did with today's lines"
        aside={
          <span class="sub">
            {props.phone
              ? "Since midnight."
              : "Since midnight. Widths are drawn on a compressed scale."}
          </span>
        }
      >
        <Held count={1} shape="row" class="held-sieve" />
      </Section>
    </>
  );
}

function recoveryNotice(left: number): string {
  if (left === 0) return "You have no recovery codes left.";
  return `You have ${plural(left, "recovery code")} left.`;
}

// What the owner should know beside the verdict: that the page is out of
// date, that the heartbeat fails, and that the recovery codes are running low.
function Notes(props: {
  loaded: Loaded | null;
  stale: string | null;
  now: number;
  recoveryCodesLeft: number | null;
}) {
  const { loaded, stale, now } = props;
  const left = props.recoveryCodesLeft;
  const heartbeat = loaded?.body.heartbeat;
  const failing =
    heartbeat !== undefined && heartbeat.configured && heartbeat.ok === false;
  const low = left !== null && left <= 3;
  if (stale === null && !failing && !low) return null;
  return (
    <div class="notes">
      {stale !== null && (
        <p class="note">
          <State kind="needs">Out of date</State>
          <span>{stale}</span>
        </p>
      )}
      {failing && (
        <p class="note">
          <State kind="needs">Heartbeat failing</State>
          <span>
            {heartbeat.failing_since_ms === null
              ? "The heartbeat to your outside monitor has failed."
              : `The heartbeat to your outside monitor has failed since ${clock(heartbeat.failing_since_ms, now)}.`}{" "}
            <Link href="/settings/heartbeat">Heartbeat</Link>
          </span>
        </p>
      )}
      {low && (
        <p class="note">
          <State kind="needs">Recovery codes</State>
          <span>
            {recoveryNotice(left)} You can make new ones in{" "}
            <Link href="/settings/account">Account and security</Link>.
          </span>
        </p>
      )}
    </div>
  );
}

function Section(props: {
  title: string;
  aside?: ComponentChildren;
  children: ComponentChildren;
}) {
  const id = useId();
  return (
    <section class="panel section" aria-labelledby={id}>
      <div class="heading">
        <h2 class="h2" id={id}>
          {props.title}
        </h2>
        {props.aside}
      </div>
      {props.children}
    </section>
  );
}

export function Today(props: {
  recoveryCodesLeft: number | null;
  onNeeds: (n: number) => void;
  onRun: (t: RunTiming) => void;
  onSuggestions?: (n: number) => void;
}) {
  useTitle("Today");
  // A phone shows the stages' figures without the drawing, so its aside
  // says nothing of widths.
  const phone = useMedia(PHONE);
  const { loaded, error, now, load, round } = useDashboard(
    props.onNeeds,
    props.onRun,
  );
  const body = loaded?.body;
  const state = body?.verdict.state;
  // Nothing beside the dashboard is read for a hub that watches nothing yet.
  const watching = state !== undefined && state !== "empty";
  const attention = state === "attention";
  const needs = useBeside<ProblemsBody>(attention ? BESIDE.needs : null, round);
  const stories = useBeside<StoriesBody>(
    attention ? BESIDE.stories : null,
    round,
  );
  const ongoing = useBeside<ProblemsBody>(
    watching ? BESIDE.ongoing : null,
    round,
  );
  const handled = useBeside<HandledBody>(
    watching ? BESIDE.handled : null,
    round,
  );
  const lanes = useBeside<LanesBody>(watching ? BESIDE.lanes : null, round);
  const trouble = useBeside<TroubleBody>(
    watching ? BESIDE.trouble : null,
    round,
  );
  const timeline = useBeside<TimelineBody>(
    watching ? BESIDE.timeline : null,
    round,
  );
  const spend = useBeside<SpendBody>(watching ? BESIDE.spend : null, round);
  const suggestions = useBeside<SuggestionsBody>(
    watching ? BESIDE.suggestions : null,
    round,
  );
  const looked = useLooked();
  // Whole hours, so that the address only moves when the 24 hours do.
  const hour = now - (now % H);
  const changesPath = (since: number | null) =>
    `/api/changes?since_ms=${String(changesSince(since, hour))}`;
  // Until the hub says when the owner last looked, the list kept from a look
  // a moment ago, which starts where a first look would.
  const changes = useBeside<ChangesBody>(
    watching && looked.known ? changesPath(looked.since) : null,
    round,
    watching ? changesPath(null) : null,
  );

  // The frame counts the open suggestions, which a decision here changes.
  const open = suggestions.body?.open_total;
  const onSuggestions = props.onSuggestions;
  useEffect(() => {
    if (open !== undefined) onSuggestions?.(open);
  }, [open]);

  // While the problems are being read the blocks are those of the dashboard's
  // own list, so that what needs the owner never waits for a second read.
  const blocks =
    body === undefined
      ? []
      : needBlocks(
          body.needs,
          needs.body?.problems ?? null,
          stories.body?.stories ?? [],
        );
  const shown = blocks.slice(0, MAX_BLOCKS);
  const details = useDetails(
    shown.flatMap((block) => (block.issueId === null ? [] : [block.issueId])),
    round,
  );
  const more =
    body === undefined
      ? 0
      : Math.max(blocks.length, thingsOf(body.verdict)) - shown.length;
  const first = lanes.body?.first_hour_ms ?? firstHour(now);
  const stale = loaded === null ? null : staleText(loaded, error, now);
  // Nothing has been read yet, and nothing has failed.
  const cold = loaded === null && error === null;
  const reload = () => {
    void load();
  };

  const lede = body !== undefined && (
    <Lede body={body} ongoing={ongoing.body?.tabs.ongoing ?? null} now={now} />
  );

  return (
    <div class="today">
      <div class="front">
        <div class="panel told">
          {/* Plain boxes, not header and footer elements here or below: the
              frame's own are the page's banner and its foot. */}
          <div class="head">
            <div class="dated">
              <span class="label">{`Today, ${dayName(now)}`}</span>
              <Link class="more" href="/digests">
                Earlier digests
              </Link>
            </div>
            <h1 class="verdict">
              {body === undefined
                ? "Today"
                : sentence(
                    body.verdict,
                    stale !== null || inDoubt(body.assurance),
                  )}
            </h1>
            {body !== undefined &&
              watching &&
              body.verdict.last_run_ms !== null && (
                <AssuranceLines
                  found={body.assurance}
                  model={body.model}
                  judged={body.pipeline.triaged}
                  told={body.pipeline.digest_items + body.pipeline.alerts}
                  old={stale !== null}
                  short={phone}
                  now={now}
                />
              )}
            {/* What else is going on waits its turn while something needs the
                owner: the panel beside this one says it, and on a phone the
                line under what needs them does. */}
            {!attention && lede}
            {body === undefined && error === null && (
              <div class="lede">
                <Held words="Reading the hub." count={4} shape="line" />
              </div>
            )}
          </div>

          <Notes
            loaded={loaded}
            stale={stale}
            now={now}
            recoveryCodesLeft={props.recoveryCodesLeft}
          />
          {loaded === null && error !== null && (
            <div class="failed">
              <p role="alert">{error}</p>
              <Button onClick={reload}>Try again</Button>
            </div>
          )}
          {cold && <Held count={3} shape="row" class="held-needs" />}
          {body !== undefined && watching && shown.length === 0 && (
            <Handled handled={handled} now={now} today />
          )}
          {body !== undefined && watching && shown.length > 0 && (
            <section aria-label="What needs you">
              <div class="needs">
                {shown.map((block) => (
                  <NeedCard
                    key={block.key}
                    block={block}
                    detail={
                      block.issueId === null
                        ? null
                        : (details.get(block.issueId) ?? null)
                    }
                    lane={lanes.body?.lanes.find(
                      (lane) => lane.source_id === block.source.id,
                    )}
                    first={first}
                    phone={phone}
                    now={now}
                    onChanged={reload}
                  />
                ))}
              </div>
              {more > 0 && (
                <p class="and-more">
                  <Link class="more" href="/issues">
                    {`and ${count(more)} more`}
                  </Link>
                </p>
              )}
            </section>
          )}
          {attention && phone && lede}
        </div>
        {(watching || cold) && (
          <Known ongoing={ongoing} cold={cold} now={now} />
        )}
      </div>

      {cold && <ColdDay phone={phone} />}
      {body !== undefined && watching && (
        <>
          <Section
            title="The last 24 hours, host by host"
            aside={
              <Link class="more" href="/hosts">
                Every service, and up to 30 days
              </Link>
            }
          >
            <HostDay
              sources={body.sources}
              needs={body.needs}
              blocks={blocks}
              lanes={lanes}
              trouble={trouble}
              timeline={timeline}
              changes={changes.body?.changes ?? []}
              now={now}
            />
          </Section>

          <Section
            title="What Panoptes did with today's lines"
            aside={
              <span class="sub">
                {phone
                  ? "Since midnight."
                  : "Since midnight. Widths are drawn on a compressed scale."}
              </span>
            }
          >
            <Sieve
              stages={stagesOf(
                body.pipeline,
                digestWords(body.next_digest_ms, now),
                alertNames(handled.body, midnight(now)),
              )}
              pipeline={body.pipeline}
              model={body.model}
              spend={spend.body}
              spendReading={spend.body === null && !spend.failed}
            />
          </Section>

          <div class="cols">
            <Changes
              changes={changes}
              since={looked.since}
              from={looked.since ?? now - 24 * H}
              known={looked.known}
              now={now}
            />
            <div class="others">
              {shown.length > 0 && (
                <Handled handled={handled} now={now} today={false} />
              )}
              <Waiting suggestions={suggestions} onDecided={reload} />
            </div>
          </div>
        </>
      )}
    </div>
  );
}
