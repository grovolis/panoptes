import type { ComponentChildren } from "preact";
import { useId } from "preact/hooks";

import { clock, count, plural } from "../format";
import { Link } from "../router";
import { Button } from "../ui";
import type { IssueRow } from "./issue";

export type Bucket = "needs" | "live" | "wait" | "stopped" | "aside";

export const BUCKETS: Bucket[] = ["needs", "live", "wait", "stopped", "aside"];

// The rows of a card first shown, and how many more each Show more reads.
export const FIRST_ROWS = 10;
export const MORE_ROWS = 50;

// A card's rows as read so far and where its next page starts; Set aside is
// not read until it is opened.
export type Card = {
  rows: IssueRow[];
  cursor: string | null;
  read: boolean;
  // Counted by the hub within this group only, so that a row is folded only
  // with relatives shown beside it.
  folds: { key: string; label: string; count: number }[];
};

export type Cards = Record<Bucket, Card>;

export const TITLES: Record<Bucket, string> = {
  needs: "Needs you",
  live: "Still happening",
  wait: "Can wait",
  stopped: "Stopped",
  aside: "Set aside",
};

export function bucketLine(
  bucket: Bucket,
  nextDigestMs: number | null,
): string {
  switch (bucket) {
    case "needs":
      return "You were alerted about these, or they changed since triage.";
    case "live":
      return "Going to the digest, seen in the last hour.";
    case "wait":
      return nextDigestMs === null
        ? "Seen today and quiet now. The digest covers them."
        : `Seen today and quiet now. The digest at ${clock(nextDigestMs)} covers them.`;
    case "stopped":
      return "Not seen for 12 hours or more. Resolve them if they're done; any that come back will say so.";
    case "aside":
      return "Judged harmless, muted, or on a host you turned off. They never alert.";
  }
}

function verb(n: number, one: string, many: string): string {
  return `${count(n)} ${n === 1 ? one : many}`;
}

function joined(parts: string[]): string {
  if (parts.length <= 1) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} and ${parts[parts.length - 1] ?? ""}`;
}

// The page's title sentence: whether anything needs the owner, then what the
// rest are doing, leaving out what is none.
export function titleSentence(
  buckets: Record<Bucket, number>,
  unread: number,
  down = 0,
): string {
  const needs = buckets.needs + unread + down;
  // A stream not read or a host out of reach is not an issue.
  const noun = unread + down === 0 ? (needs === 1 ? "issue " : "issues ") : "";
  const lead =
    needs === 0
      ? "Nothing needs you."
      : `${count(needs)} ${noun}${needs === 1 ? "needs" : "need"} you.`;
  const rest = [
    buckets.live > 0
      ? verb(buckets.live, "is still happening", "are still happening")
      : "",
    buckets.wait > 0 ? `${count(buckets.wait)} can wait for the digest` : "",
    buckets.stopped > 0
      ? verb(buckets.stopped, "has stopped", "have stopped")
      : "",
    buckets.aside > 0
      ? verb(buckets.aside, "is set aside", "are set aside")
      : "",
  ].filter((p) => p !== "");
  return rest.length === 0 ? lead : `${lead} ${joined(rest)}.`;
}

// One group of the page: its heading, count and line, its rows, and Show
// more while the hub holds more of it.
export function TodoCard(props: {
  bucket: Bucket;
  total: number;
  line: string;
  card: Card;
  busy: boolean;
  onMore: () => void;
  onOpen?: () => void;
  head?: ComponentChildren;
  // The tick box that selects the whole group.
  select?: ComponentChildren;
  // Asked before a whole group is acted on, whether or not its rows are read.
  confirm?: ComponentChildren;
  children: ComponentChildren;
}) {
  const id = useId();
  const { bucket, card } = props;
  const shown = card.rows.length;
  const left = Math.max(0, props.total - shown);
  return (
    <section class={`surface igroup todo ${bucket}`} aria-labelledby={id}>
      <div class="ig-head">
        <div class="ig-name">
          {props.select}
          <h2 id={id}>{TITLES[bucket]}</h2>
          <span class="dim">{plural(props.total, "issue")}</span>
          <p class="ig-line">{props.line}</p>
        </div>
        {props.head}
      </div>
      {props.confirm}
      {card.read ? (
        <>
          {props.children}
          {card.cursor !== null && (
            <div class="ig-more">
              <Button disabled={props.busy} onClick={props.onMore}>
                {left > 0
                  ? `Show ${count(Math.min(left, MORE_ROWS))} more`
                  : "Show more"}
              </Button>
            </div>
          )}
        </>
      ) : (
        props.onOpen !== undefined && (
          <div class="ig-more">
            <Button disabled={props.busy} onClick={props.onOpen}>
              Show them
            </Button>
          </div>
        )
      )}
    </section>
  );
}

// Needs you with nothing in it is one quiet line, not a card; a stream the
// hub could not read is said at its end either way.
export function NeedsLine(props: { unread: number; down: number }) {
  const elsewhere = props.unread + props.down > 0;
  return (
    <div class="needs-empty">
      <span class="mark quiet" aria-hidden="true" />
      <span>
        <b>Needs you</b> ·{" "}
        {elsewhere ? (
          <Elsewhere unread={props.unread} down={props.down} />
        ) : (
          "nothing right now. Alerts and anything that gets worse appear here first."
        )}
      </span>
    </div>
  );
}

// What needs the owner that is not an issue: hosts out of reach before their
// issue is raised, and streams the hub could not read.
export function Elsewhere(props: { unread: number; down: number }) {
  return (
    <>
      {props.down > 0 && <Down n={props.down} />}
      {props.down > 0 && props.unread > 0 && " · "}
      {props.unread > 0 && <Unread n={props.unread} />}
    </>
  );
}

export function Down(props: { n: number }) {
  return (
    <Link href="/hosts">
      {props.n === 1
        ? "1 host cannot be reached"
        : `${count(props.n)} hosts cannot be reached`}
    </Link>
  );
}

export function Unread(props: { n: number }) {
  return (
    <Link href="/hosts">
      {props.n === 1
        ? "1 stream has not been read yet"
        : `${count(props.n)} streams have not been read yet`}
    </Link>
  );
}
