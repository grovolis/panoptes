import type { ComponentChildren } from "preact";
import { useEffect, useId } from "preact/hooks";

import { clock, count, every, midnight, plural } from "../format";
import { learningGroups } from "./learning";
import { useMedia } from "../media";
import { Link } from "../router";
import type { RunTiming } from "../run";
import { Button, Held, State, useTitle } from "../ui";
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
  useBeside,
  useDashboard,
  useDetails,
  useLooked,
} from "./reads";
import { Sieve } from "./sieve";

// Where the stylesheet gives the funnel's drawing way to its figures.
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

// The line of facts under the verdict: what else is going on and when the
// hosts were last read, or what the hub is still waiting for.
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
  const read = `${plural(verdict.sources, "host")} and ${plural(verdict.streams, "service")} were last read at ${clock(verdict.last_run_ms, now)}.`;
  let known = "";
  if (ongoing !== null && ongoing > 0) {
    known =
      verdict.state === "attention"
        ? `${plural(ongoing, "other problem")} ${ongoing === 1 ? "is" : "are"} known and carrying on as usual. `
        : `${plural(ongoing, "known problem")} ${ongoing === 1 ? "is" : "are"} carrying on as usual, and ${digestWords(body.next_digest_ms, now)} covers ${ongoing === 1 ? "it" : "them"}. `;
  }
  return <p class="lede">{`${known}${read}`}</p>;
}

function staleText(loaded: Loaded, error: string | null, now: number) {
  const { body, at } = loaded;
  const limit = 2 * body.interval_seconds * 1000;
  const last = body.verdict.last_run_ms;
  // A refresh that failed says so at once: what is shown may have been kept
  // from an earlier visit.
  if (now - at > limit || error !== null) {
    const text = `This was read at ${clock(at, now)} and could not be refreshed since.`;
    return error === null ? text : `${text} ${error}`;
  }
  if (last !== null && now - last > limit) {
    return `The last run finished at ${clock(last, now)}, more than two intervals ago.`;
  }
  return null;
}

// The page's blocks before the hub has said anything of the day, at about
// the height they will have; the lede's held lines say it is being read.
function ColdDay(props: { phone: boolean }) {
  return (
    <>
      <Held count={3} shape="row" />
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

// What the owner should know beside the verdict: that hosts are still
// learning, that the page is out of date, that the heartbeat fails, and that
// the recovery codes are running low.
function Notes(props: {
  loaded: Loaded | null;
  error: string | null;
  now: number;
  recoveryCodesLeft: number | null;
}) {
  const { loaded, now } = props;
  const left = props.recoveryCodesLeft;
  const learning =
    loaded === null ? [] : learningGroups(loaded.body.verdict.learning, now);
  const stale = loaded === null ? null : staleText(loaded, props.error, now);
  const heartbeat = loaded?.body.heartbeat;
  const failing =
    heartbeat !== undefined && heartbeat.configured && heartbeat.ok === false;
  const low = left !== null && left <= 3;
  if (learning.length === 0 && stale === null && !failing && !low) return null;
  return (
    <div class="notes">
      {learning.length > 0 && (
        <p class="note">
          <State kind="quiet">Learning</State>
          <span>
            {`Learning until ${learning
              .map((group) => `${group.until} (${group.names.join(", ")})`)
              .join(
                " and ",
              )}. Problems their logs show are recorded on the Issues page, but kept off this page and not sent to the model or alerted on until then. Health checks and crashes still show here. `}
            <Link href="/tuning/learning">What learning does</Link>
          </span>
        </p>
      )}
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
    <section class="section" aria-labelledby={id}>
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
  const needs = useBeside<ProblemsBody>(
    attention ? "/api/issues/problems?tab=needs&limit=50" : null,
    round,
  );
  const stories = useBeside<StoriesBody>(
    attention ? "/api/stories" : null,
    round,
  );
  const ongoing = useBeside<ProblemsBody>(
    watching ? "/api/issues/problems?tab=ongoing&limit=5" : null,
    round,
  );
  const handled = useBeside<HandledBody>(
    watching ? "/api/handled" : null,
    round,
  );
  const lanes = useBeside<LanesBody>(
    watching ? "/api/sources/lanes?hours=24" : null,
    round,
  );
  const trouble = useBeside<TroubleBody>(
    watching ? "/api/issues/trouble?hours=24" : null,
    round,
  );
  const timeline = useBeside<TimelineBody>(
    watching ? "/api/timeline?hours=24" : null,
    round,
  );
  const spend = useBeside<SpendBody>(
    watching ? "/api/settings/spend" : null,
    round,
  );
  const suggestions = useBeside<SuggestionsBody>(
    watching ? "/api/suggestions" : null,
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
  const reload = () => {
    void load();
  };

  return (
    <div class="today">
      {/* Plain boxes, not header and footer elements here or below: the
          frame's own are the page's banner and its foot. */}
      <div class="head">
        <div>
          <h1 class="verdict">
            {body === undefined ? "Today" : sentence(body.verdict)}
          </h1>
          {body !== undefined ? (
            <Lede
              body={body}
              ongoing={ongoing.body?.tabs.ongoing ?? null}
              now={now}
            />
          ) : (
            error === null && (
              <div class="lede">
                <Held words="Reading the hub." count={2} shape="line" />
              </div>
            )
          )}
        </div>
        <div class="tools">
          <span class="date">{`Today, ${dayName(now)}`}</span>
          <Link class="more" href="/digests">
            Earlier digests
          </Link>
        </div>
      </div>

      <Notes
        loaded={loaded}
        error={error}
        now={now}
        recoveryCodesLeft={props.recoveryCodesLeft}
      />
      {loaded === null && error !== null && (
        <div class="failed">
          <p role="alert">{error}</p>
          <Button onClick={reload}>Try again</Button>
        </div>
      )}
      {loaded === null && error === null && <ColdDay phone={phone} />}
      {body !== undefined && watching && (
        <>
          {shown.length > 0 ? (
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
          ) : (
            <Handled handled={handled} now={now} today />
          )}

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
            <div>
              <Known ongoing={ongoing} now={now} />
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
