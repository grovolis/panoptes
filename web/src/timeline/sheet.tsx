import type { ComponentChildren, RefObject } from "preact";
import { useState } from "preact/hooks";

import { ClockIcon, CloseIcon, FoldIcon, IssuesIcon } from "../icons";
import { Button, Chip, Emblem, RoundButton, State } from "../ui";
import {
  aroundOf,
  changeBefore,
  clockOf,
  type Mark,
  type Moment,
  spanParts,
  whenOf,
} from "./lanes-model";
import { type EventRow, eventRow, type TimelineEvent } from "./model";
import { RowLinks, RowWords } from "./row";

export type SheetProps = {
  event: TimelineEvent;
  row: EventRow;
  // What the lanes draw it as, if they do.
  mark: Mark | null;
  marks: Mark[];
  // When the lanes' window begins, or null while they do not hold the thing.
  from: number | null;
  now: number;
  onChoose: (mark: Mark) => void;
  // Back to the list on a phone, which has room for one of the two.
  onClose: () => void;
  sheet: RefObject<HTMLElement | null>;
};

function StateChip(props: { row: EventRow }) {
  const { row } = props;
  if (row.nowNeeds) return <Chip tone="amber">Needs you</Chip>;
  return (
    <Chip tone={row.kind === "serious" ? "red" : undefined}>{row.word}</Chip>
  );
}

function Facts(props: SheetProps) {
  const { row, mark, now } = props;
  const [when = "", ...rest] =
    mark === null
      ? [`At ${whenOf(props.event.at_ms, now)}`]
      : spanParts(mark, now);
  const worse = mark?.event.spell?.worse_ms ?? [];
  return (
    <>
      <Chip>
        <ClockIcon />
        {when}
      </Chip>
      {rest.map((words) => (
        <Chip key={words}>{words}</Chip>
      ))}
      {worse.length > 0 && (
        <Chip>{`Got worse at ${worse.map(clockOf).join(", ")}`}</Chip>
      )}
      {row.now !== null && !row.nowNeeds && <Chip>{row.now}</Chip>}
    </>
  );
}

// What else was seen around the moment it happened, on any host.
function Around(props: SheetProps & { from: number }) {
  const { event, now, marks } = props;
  const moment: Moment = {
    key: props.mark?.key ?? "",
    host: event.source.id,
    start: event.at_ms,
  };
  const around = aroundOf(moment, marks, now);
  const before = changeBefore(moment, marks);
  return (
    <div class="tl-around">
      <h3 class="label">{`Going on around ${clockOf(event.at_ms)}`}</h3>
      {around.length === 0 ? (
        <p>Nothing else was seen on any host within half an hour.</p>
      ) : (
        <ul>
          {around.map(({ mark, words }) => {
            const theirs = eventRow(mark.event, 0);
            return (
              <li key={mark.key}>
                <button
                  type="button"
                  onClick={() => {
                    props.onChoose(mark);
                  }}
                >
                  <span class="tl-rel">{words}</span>
                  <i class={`tl-swatch t-${mark.tone}`} aria-hidden="true" />
                  <span class="tl-event-words">
                    <span class="tl-event-name">{theirs?.name ?? ""}</span>
                    {theirs !== null && theirs.where !== null && (
                      <span class="tl-event-where">{theirs.where}</span>
                    )}
                  </span>
                </button>
              </li>
            );
          })}
        </ul>
      )}
      <p>
        {before === null
          ? `Nothing changed on ${event.source.name} between ${whenOf(props.from, now)} and it.`
          : `The last change on ${event.source.name} before it: ${eventRow(before.event, 0)?.name ?? ""}, ${whenOf(before.start, now)}.`}
      </p>
    </div>
  );
}

function Head(props: { row: EventRow; children: ComponentChildren }) {
  const { row } = props;
  return (
    <header class="tl-sheet-head">
      <Emblem
        tone={
          row.kind === "serious" ? "red" : row.nowNeeds ? "amber" : undefined
        }
      >
        <State kind={row.nowNeeds ? "needs" : row.kind} />
      </Emblem>
      <div class="tl-sheet-name">
        <h2>{row.name}</h2>
        {row.where !== null && <p>{row.where}</p>}
      </div>
      {props.children}
    </header>
  );
}

// The chosen thing, on a sheet over the foot of the lanes: its words and
// links, and beside them what else was going on.
export function Sheet(
  props: SheetProps & { folded: boolean; onFold: () => void },
) {
  const { row, from } = props;
  return (
    <section
      class="tl-sheet glass"
      aria-label={row.name}
      tabIndex={-1}
      ref={props.sheet}
    >
      <Head row={row}>
        <StateChip row={row} />
        <RoundButton
          label={props.folded ? "Show the details" : "Fold the details"}
          expanded={!props.folded}
          onClick={props.onFold}
        >
          <FoldIcon />
        </RoundButton>
        <RoundButton label="Close" keys="Escape" onClick={props.onClose}>
          <CloseIcon />
        </RoundButton>
      </Head>
      {!props.folded && (
        <div class="tl-sheet-body">
          <div class="inset">
            <div class="tl-facts">
              <Facts {...props} />
            </div>
            <RowWords row={row} />
            <div class="tl-acts">
              <RowLinks row={row} links={row.links} />
            </div>
          </div>
          {from !== null && (
            <div class="inset">
              <Around {...props} from={from} />
            </div>
          )}
        </div>
      )}
    </section>
  );
}

// The same thing on a phone, where the sheet says the least that tells it and
// opens for the rest, since the lanes are under it.
export function PhoneSheet(props: SheetProps) {
  const { row, from } = props;
  const [more, setMore] = useState(false);
  return (
    <section
      class="tl-sheet glass"
      aria-label={row.name}
      tabIndex={-1}
      ref={props.sheet}
    >
      <Head row={row}>
        <RoundButton
          label="Back to the list"
          keys="Escape"
          onClick={props.onClose}
        >
          <IssuesIcon />
        </RoundButton>
      </Head>
      <div class="tl-facts">
        <StateChip row={row} />
        <Facts {...props} />
      </div>
      {more && (
        <div class="tl-rest">
          <RowWords row={row} />
          {row.links.length > 1 && (
            <div class="tl-acts">
              <RowLinks row={row} links={row.links.slice(1)} />
            </div>
          )}
          {from !== null && <Around {...props} from={from} />}
        </div>
      )}
      <div class="tl-acts">
        <RowLinks row={row} links={row.links.slice(0, 1)} />
        <Button
          onClick={() => {
            setMore(!more);
          }}
        >
          {more ? "Show less" : "What else was going on"}
        </Button>
      </div>
    </section>
  );
}
