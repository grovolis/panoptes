import { useState } from "preact/hooks";

import { ApiError } from "../api";
import { kept } from "../kept";
import { inTime, readWithin, UNREAD } from "../limit";
import { Bars, type BarTick } from "../charts";
import { count, usd } from "../format";
import { useMedia } from "../media";
import { ModelLine, type ModelStatus } from "../model-status";
import { Link } from "../router";
import { SaveBar } from "../save-bar";
import { TextField } from "../fields";
import { CheckIcon } from "../icons";
import { Chip, ErrorAlert, messageOf, useAction } from "../ui";
import { changeInTime, unlessSaved, unsettledIn } from "./change";
import { useDraft } from "./draft";
import { SettingsHead } from "./layout";
import { Scroll, Section, Waiting, useRead } from "./parts";
import { MODEL, SPEND } from "./paths";

type SpendState = "ok" | "warning" | "capped";

type MonthSpend = {
  month: string;
  cost_usd: string;
  cost_known: boolean;
  tokens: number;
};

// One UTC day of this month that had a call; the days without are left out.
type DaySpend = MonthSpend & { day: string };

type Spend = {
  cap_usd: string | null;
  token_cap: number | null;
  spent_usd: string;
  spent_known: boolean;
  tokens: number;
  month: string;
  state: SpendState;
  gate: string | null;
  priced: boolean;
  model: ModelStatus;
  months: MonthSpend[];
  days: DaySpend[];
};

const MONTHS = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

const DAY_MS = 86_400_000;
const STANDING = "This month's spend and the caps.";

// The hub's month is "YYYY-MM" in UTC.
function monthName(month: string): string {
  const [year, number] = month.split("-");
  const name = MONTHS[Number(number) - 1];
  return name === undefined ? month : `${name} ${year ?? ""}`;
}

// Where the hub's month begins and ends, in UTC as the caps count it.
function monthSpan(month: string): [number, number] {
  const [year, number] = month.split("-").map(Number);
  return [
    Date.UTC(year ?? 0, (number ?? 1) - 1, 1),
    Date.UTC(year ?? 0, number ?? 1, 1),
  ];
}

function spentText(usdText: string, known: boolean): string {
  return known
    ? usd(usdText)
    : `cost unknown for some calls (${usd(usdText)} known)`;
}

// The month's spend as the page's heading. With a call of unknown cost the
// figure is only what is known, so it is said as the least it can be.
function headline(spend: Spend): string {
  const spent = `${spend.spent_known ? "" : "At least "}${usd(spend.spent_usd)} spent`;
  return spend.cap_usd === null
    ? `${spent} this month.`
    : `${spent} of ${usd(spend.cap_usd)} this month.`;
}

// Where the month ends if it goes on as it has, once a day of it has passed
// and every call's cost is known; before that there is too little to go on.
function projection(spend: Spend, now: number): string | null {
  const [start, end] = monthSpan(spend.month);
  const spent = Number(spend.spent_usd);
  const elapsed = now - start;
  if (!spend.spent_known || !(spent > 0) || elapsed < DAY_MS || now >= end) {
    return null;
  }
  const name = MONTHS[new Date(start).getUTCMonth()] ?? "the month";
  const ends = (spent * (end - start)) / elapsed;
  const near = `At this rate ${name} ends near ${usd(ends.toFixed(6))}`;
  if (spend.cap_usd === null) return `${near}.`;
  return ends > Number(spend.cap_usd)
    ? `${near}, over the cap.`
    : `${near}, within the cap.`;
}

// The month's cost a day at a time, as bars. Its words name each day that
// cost anything, since a screen reader is given them and not the drawing.
function CostByDay(props: { spend: Spend }) {
  const { spend } = props;
  const narrow = useMedia("(max-width: 560px)");
  const [start, end] = monthSpan(spend.month);
  const length = Math.round((end - start) / DAY_MS);
  const short = (MONTHS[new Date(start).getUTCMonth()] ?? "").slice(0, 3);
  const values = Array.from({ length }, () => 0);
  const said: string[] = [];
  for (const day of spend.days) {
    const number = Number(day.day.slice(8));
    if (!(number >= 1 && number <= length)) continue;
    values[number - 1] = Number(day.cost_usd);
    said.push(
      `${String(number)} ${short} ${spentText(day.cost_usd, day.cost_known)}`,
    );
  }
  const most = Math.max(...values);
  if (!(most > 0)) {
    return <p class="set-note">No day of this month has cost anything yet.</p>;
  }
  const ticks: BarTick[] = [0, length - 1].map((at) => ({
    at,
    words: `${String(at + 1)} ${short}`,
  }));
  return (
    <Bars
      // As shares of the dearest day, which then stands the chart's full
      // height however small the sums are; the words give the dollars.
      values={values.map((value) => (value / most) * 100)}
      ticks={ticks}
      // The drawing is scaled to its place, its words with it, so on a phone
      // it is drawn near the width it is shown at.
      width={narrow ? 300 : 760}
      height={86}
      label={`Cost by day in ${monthName(spend.month)}: ${said.join(", ")}`}
    />
  );
}

// What the hub still knows of the months before this one, newest first.
function EarlierMonths(props: { months: MonthSpend[] }) {
  if (props.months.length === 0) return null;
  return (
    <Section title="Earlier months">
      <Scroll label="Earlier months">
        <table class="set-table" aria-label="Earlier months">
          <thead>
            <tr>
              <th scope="col">Month</th>
              <th scope="col" class="set-num">
                Spent
              </th>
            </tr>
          </thead>
          <tbody>
            {props.months.map((month) => (
              <tr key={month.month}>
                <th scope="row">{monthName(month.month)}</th>
                <td class="set-num">
                  {spentText(month.cost_usd, month.cost_known)}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </Scroll>
    </Section>
  );
}

function SpendState(props: { spend: Spend }) {
  const { spend } = props;
  if (spend.state === "capped") return <Chip tone="amber">Cap reached</Chip>;
  if (spend.state === "warning") return <Chip tone="amber">Near a cap</Chip>;
  if (spend.cap_usd === null && spend.token_cap === null) {
    return <Chip>No cap set</Chip>;
  }
  return (
    <Chip tone="green">
      <CheckIcon />
      Within the caps
    </Chip>
  );
}

// Drawn only: the hub decides the state, this shows how far along the cap is.
function Meter(props: {
  used: number;
  cap: number;
  label: string;
  lit: boolean;
}) {
  const share =
    props.cap > 0 ? Math.min(1, Math.max(0, props.used / props.cap)) : 0;
  return (
    <div class="set-meter">
      <p>{props.label}</p>
      <div aria-hidden="true">
        <i
          class={props.lit ? "lit" : undefined}
          style={{ width: `${String(Math.round(share * 100))}%` }}
        />
      </div>
    </div>
  );
}

// The hub's six decimals, without the zeros past the cents.
function capText(cap: string | null): string {
  if (cap === null) return "";
  return cap.includes(".") ? cap.replace(/\.?0+$/, "") : cap;
}

function tokenBody(text: string): number | string | null {
  const typed = text.trim();
  if (typed === "") return null;
  // A figure that is not a whole number goes as typed, for the hub to refuse
  // in its own words.
  return /^\d+$/.test(typed) ? Number(typed) : typed;
}

// The caps by the hub's names.
const CAPS = { dollars: "monthly_cap_usd", tokens: "monthly_token_cap" };

export function Spending() {
  const [spend, setSpend] = useState<Spend | null>(null);
  const unsettled = unsettledIn(SPEND);
  const draft = useDraft<{ dollars: string; tokens: string }>((name) =>
    unsettled.has(CAPS[name]),
  );
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  // The caps as the hub last took them, which the fields are compared with.
  const [stored, setStored] = useState({ dollars: "", tokens: "" });
  const { dollars, tokens } = draft.over(stored);
  const [saved, setSaved] = useState(false);
  const { busy, error, setError, run } = useAction();

  function show(body: Spend) {
    setSpend(body);
    setStored({
      dollars: capText(body.cap_usd),
      tokens: body.token_cap === null ? "" : String(body.token_cap),
    });
  }

  const first = useRead(
    (signal) => readWithin<Spend>(SPEND, signal),
    show,
    () => kept<Spend>(SPEND),
  );

  if (spend === null) {
    return (
      <>
        <SettingsHead title="Spending">{STANDING}</SettingsHead>
        <Section title="This month">
          <Waiting
            words="Loading the spend."
            error={first.error}
            onRetry={first.again}
          />
        </Section>
      </>
    );
  }

  const differs = (name: "dollars" | "tokens") =>
    draft.over(stored)[name] !== stored[name] || draft.unsure.includes(name);
  const changed = differs("dollars") || differs("tokens");

  async function save() {
    setSaved(false);
    setFieldErrors({});
    const typed = dollars.trim();
    const sent = { dollars, tokens };
    // Only what the owner changed, so that the other cap is not put back to
    // what this page last read of it.
    const body = {
      ...(differs("dollars")
        ? { monthly_cap_usd: typed === "" ? null : typed }
        : {}),
      ...(differs("tokens") ? { monthly_token_cap: tokenBody(tokens) } : {}),
    };
    await run(async () => {
      try {
        // Nothing is left to send when the hub was found to have it already.
        if (Object.keys(body).length > 0)
          await changeInTime("PATCH", MODEL, body);
      } catch (refused) {
        if (refused instanceof ApiError && refused.fields !== undefined) {
          setFieldErrors(refused.fields);
        }
        setError(messageOf(refused));
        return;
      }
      setStored(sent);
      draft.settle(sent);
      setSaved(true);
      try {
        // The state is the hub's to say, so it is read again, not worked out.
        show(
          await inTime((signal) => readWithin<Spend>(SPEND, signal), UNREAD),
        );
      } catch (failed) {
        setError(messageOf(failed));
      }
    });
  }

  const lit = spend.state !== "ok";
  return (
    <>
      <SettingsHead title="Spending" heading={headline(spend)}>
        {projection(spend, Date.now()) ?? STANDING}
      </SettingsHead>
      <Section title="This month" aside={<SpendState spend={spend} />}>
        <div class="set-stack">
          <div class="set-figures">
            <Chip>
              Spent this month
              <b>{spentText(spend.spent_usd, spend.spent_known)}</b>
            </Chip>
            <Chip>
              Tokens this month
              <b>{count(spend.tokens)}</b>
            </Chip>
          </div>
          <div class="inset set-chart">
            <CostByDay spend={spend} />
          </div>
          {spend.cap_usd !== null && (
            <Meter
              used={Number(spend.spent_usd)}
              cap={Number(spend.cap_usd)}
              label={`${usd(spend.spent_usd)}${spend.spent_known ? "" : " known"} of ${usd(spend.cap_usd)}`}
              lit={lit}
            />
          )}
          {spend.token_cap !== null && (
            <Meter
              used={spend.tokens}
              cap={spend.token_cap}
              label={`${count(spend.tokens)} of ${count(spend.token_cap)} tokens`}
              lit={lit}
            />
          )}
          <ModelLine status={spend.model} />
        </div>
      </Section>
      <Section title="Caps">
        <form class="set-form" noValidate>
          <p class="set-words">
            Leave a cap empty for none. Once either is reached, Panoptes runs
            without the model until the month ends or the cap is raised.
          </p>
          {spend.model.model !== null && !spend.priced && (
            <p class="set-said warn">
              This model has no known price, so a cap in dollars needs its price
              (in Model providers) or a cap in tokens.
            </p>
          )}
          <div class="set-fields">
            <TextField
              label="Monthly cap in dollars"
              inputmode="decimal"
              value={dollars}
              hint="From 0.01 to 100000, in US dollars over the calendar month (UTC)."
              error={fieldErrors.monthly_cap_usd}
              onInput={(dollars) => {
                draft.edit({ dollars }, stored);
              }}
            />
            <TextField
              label="Monthly cap in tokens"
              inputmode="numeric"
              value={tokens}
              hint="From 1000 to 10000000000."
              error={fieldErrors.monthly_token_cap}
              onInput={(tokens) => {
                draft.edit({ tokens }, stored);
              }}
            />
          </div>
          <p class="set-note">
            A notice at 80 % and at the cap goes to the channels that take
            system notices, in{" "}
            <Link href="/settings/notifications">Notifications</Link>.
          </p>
          <ErrorAlert message={unlessSaved(error, changed)} />
          <SaveBar
            changed={changed}
            busy={busy}
            saved={saved}
            onSave={save}
            onDiscard={() => {
              draft.discard();
              setFieldErrors({});
              setError(null);
              setSaved(false);
            }}
          />
        </form>
      </Section>
      <EarlierMonths months={spend.months} />
    </>
  );
}
