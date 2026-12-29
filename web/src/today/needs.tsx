import { useId, useRef } from "preact/hooks";

import { api } from "../api";
import { Bars } from "../charts";
import { clock, count } from "../format";
import { BellIcon, ClockIcon, CopyIcon } from "../icons";
import { Link } from "../router";
import { useToast } from "../toast";
import { Button, Chip, CopyButton, Emblem, messageOf, State } from "../ui";
import {
  dayTicks,
  type IssueDetail,
  type Lane,
  type NeedBlock,
  neededFrom,
  needMarks,
  rateNow,
} from "./model";

// The most blocks shown; the rest are counted, with the way to them.
export const MAX_BLOCKS = 5;
const MUTE_MINUTES = 1440;

type Done = { done: number[]; failed: string | null };

// One request at a time, in the block's order, so that a failure stops
// nothing after it. An issue the hub says it left as it was is not counted,
// and so is not undone.
async function each(
  ids: number[],
  what: string,
  body?: unknown,
): Promise<Done> {
  const outcome: Done = { done: [], failed: null };
  for (const id of ids) {
    try {
      const after = await api<{ changed?: boolean }>(
        "POST",
        `/api/issues/${String(id)}/${what}`,
        body,
      );
      if (after.changed !== false) outcome.done.push(id);
    } catch (caught) {
      outcome.failed ??= messageOf(caught);
    }
  }
  return outcome;
}

const ACTIONS = {
  resolve: {
    body: undefined,
    one: "Resolved.",
    many: (n: number) => `Resolved ${count(n)}.`,
    undo: "reopen",
    back: "Reopened.",
  },
  mute: {
    body: { for_minutes: MUTE_MINUTES },
    one: "Muted for a day.",
    many: (n: number) => `Muted ${count(n)} for a day.`,
    undo: "unmute",
    back: "Unmuted.",
  },
};

// The chart's own size: as wide as its place beside the words, so that its
// ticks are set at the size of other ticks, and as a phone's screen allows.
const BESIDE_WORDS = { width: 224, height: 160 };
const ON_PHONE = { width: 270, height: 104 };

function Chart(props: {
  block: NeedBlock;
  detail: IssueDetail | null;
  lane: Lane | undefined;
  first: number;
  phone: boolean;
}) {
  const { block, first } = props;
  const size = props.phone ? ON_PHONE : BESIDE_WORDS;
  if (block.kind === "host") {
    const down = (props.lane?.marks ?? []).map((mark) =>
      mark === "down" ? 1 : 0,
    );
    if (!down.some((hour) => hour > 0)) return null;
    return (
      <div class="well seen">
        <div class="cap">
          <span class="label">Out of reach, last 24 hours</span>
        </div>
        <Bars
          values={down}
          label={`The hours ${block.source.name} was out of reach, over the last 24`}
          tone="red"
          ticks={dayTicks(first)}
          marks={needMarks(block, props.detail, first)}
          {...size}
        />
      </div>
    );
  }
  const values = block.values;
  if (values === null || !values.some((seen) => seen > 0)) return null;
  const now = rateNow(values);
  const total = values.reduce((sum, seen) => sum + seen, 0);
  const usual = block.usual ?? 0;
  return (
    <div class="well seen">
      <div class="cap">
        <span class="label">
          {props.phone ? "Seen, last 24 hours" : "Last 24 hours"}
        </span>
        {now > 0 && <b>{`${count(now)} an hour now`}</b>}
      </div>
      <Bars
        values={values}
        label={
          usual > 0
            ? `Seen ${count(total)} times over the last 24 hours, by the hour, against a usual ${count(Math.round(usual))} an hour`
            : `Seen ${count(total)} times over the last 24 hours, by the hour`
        }
        usual={usual}
        tone={block.serious ? "red" : "hot"}
        from={neededFrom(block, first)}
        ticks={dayTicks(first)}
        marks={needMarks(block, props.detail, first)}
        {...size}
      />
    </div>
  );
}

// What the block says of the thing while nothing has assessed it.
function fallback(block: NeedBlock): string {
  switch (block.kind) {
    case "host":
      return "Panoptes could not reach it at its last read, so nothing on it is being watched.";
    case "stream":
      return "Its log could not be read at the last read, so nothing in it is being watched.";
    case "fold":
      return "Several checks of this host are told as one.";
    default:
      return "Not assessed yet.";
  }
}

export function NeedCard(props: {
  block: NeedBlock;
  detail: IssueDetail | null;
  lane: Lane | undefined;
  first: number;
  phone: boolean;
  now: number;
  onChanged: () => void;
}) {
  const { block, detail, phone, now } = props;
  const toast = useToast();
  const id = useId();
  const busy = useRef(false);
  const [kind, word] = block.state;
  const said = detail?.assessment ?? null;
  const summary = said?.summary ?? block.summary ?? "";
  const next = said?.next_step ?? "";
  // A block that is told by its story lists every one of its things.
  const things = block.others.some((other) => other.id === block.ids[0])
    ? block.others.length
    : 1 + block.others.length;
  const details = detail?.agent_details;

  function act(what: keyof typeof ACTIONS) {
    if (busy.current) return;
    busy.current = true;
    const action = ACTIONS[what];
    void each(block.ids, what, action.body)
      .then(({ done, failed }) => {
        if (done.length === 0) {
          toast(failed ?? "Nothing was left to change.");
          return;
        }
        const words = done.length === 1 ? action.one : action.many(done.length);
        toast(failed === null ? words : `${words} ${failed}`, () => {
          void each(done, action.undo).then((back) => {
            toast(
              back.failed === null ? action.back : "That could not be undone.",
            );
            props.onChanged();
          });
        });
        props.onChanged();
      })
      .finally(() => {
        busy.current = false;
      });
  }

  const facts = (
    <div class="meta">
      <Chip tone={kind === "serious" ? "red" : "amber"}>{word}</Chip>
      <Chip>
        <ClockIcon />
        {`Since ${clock(block.sinceMs, now)}`}
      </Chip>
      {block.alertSentMs !== null && (
        <Chip>
          <BellIcon />
          {`Alert sent ${clock(block.alertSentMs, now)}`}
        </Chip>
      )}
    </div>
  );

  return (
    <article
      class={block.serious ? "inset need serious" : "inset need"}
      aria-labelledby={id}
    >
      <div class="top">
        <Emblem tone="amber">
          <State kind={kind} />
        </Emblem>
        <div class="named">
          <h3 id={id}>
            <Link href={block.href}>{block.name}</Link>
          </h3>
          <p>{block.where}</p>
        </div>
        {!phone && facts}
      </div>
      <div class="body">
        <div class="words">
          {phone && facts}
          <p>{summary !== "" ? summary : fallback(block)}</p>
          {next !== "" && (
            <div class="well next">
              <div class="label">Next step</div>
              <p>{next}</p>
            </div>
          )}
          {block.others.length > 0 && (
            <div>
              <div class="label" id={`${id}-with`}>
                {block.tied
                  ? "Began with it, and may stop with it"
                  : "Began with it"}
              </div>
              <ul class="with" aria-labelledby={`${id}-with`}>
                {block.others.map((other) => (
                  <li key={other.id}>
                    <Chip href={`/issues/${String(other.id)}`}>
                      <State kind="ongoing" />
                      <span>
                        <b>{other.name}</b> <span>{other.where}</span>
                      </span>
                    </Chip>
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
        <Chart
          block={block}
          detail={detail}
          lane={props.lane}
          first={props.first}
          phone={phone}
        />
      </div>
      <div class="acts">
        <Link class="btn primary" href={block.href}>
          Open
        </Link>
        {block.ids.length > 0 && (
          <>
            <Button
              onClick={() => {
                act("resolve");
              }}
            >
              {things > 1 ? `Resolve all ${count(things)}` : "Resolve"}
            </Button>
            <Button
              onClick={() => {
                act("mute");
              }}
            >
              Mute for a day
            </Button>
          </>
        )}
        {block.lead?.action === "fix" && typeof details === "string" && (
          <CopyButton
            quiet
            icon={<CopyIcon />}
            text={details}
            label="Copy details for your agent"
            copied="Copied the details for your agent."
          />
        )}
      </div>
    </article>
  );
}
