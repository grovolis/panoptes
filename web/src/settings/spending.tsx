import { useEffect, useState } from "preact/hooks";

import { ApiError, api } from "../api";
import { count, usd } from "../format";
import { ModelLine, type ModelStatus } from "../model-status";
import { Link } from "../router";
import {
  ErrorAlert,
  Panel,
  SaveBar,
  State,
  TextField,
  messageOf,
  useAction,
} from "../ui";

type SpendState = "ok" | "warning" | "capped";

type MonthSpend = {
  month: string;
  cost_usd: string;
  cost_known: boolean;
  tokens: number;
};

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

// The hub's month is "YYYY-MM" in UTC.
function monthName(month: string): string {
  const [year, number] = month.split("-");
  const name = MONTHS[Number(number) - 1];
  return name === undefined ? month : `${name} ${year ?? ""}`;
}

function spentText(usdText: string, known: boolean): string {
  return known
    ? usd(usdText)
    : `cost unknown for some calls (${usd(usdText)} known)`;
}

// What the hub still knows of the months before this one, newest first.
function EarlierMonths(props: { months: MonthSpend[] }) {
  if (props.months.length === 0) return null;
  return (
    <Panel title="Earlier months">
      <table class="runs stack-sm" aria-label="Earlier months">
        <thead>
          <tr>
            <th scope="col">Month</th>
            <th scope="col" class="num">
              Spent
            </th>
          </tr>
        </thead>
        <tbody>
          {props.months.map((month) => (
            <tr key={month.month}>
              <td class="kind">{monthName(month.month)}</td>
              <td class="num" data-label="Spent">
                {spentText(month.cost_usd, month.cost_known)}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </Panel>
  );
}

function SpendState(props: { spend: Spend }) {
  const { spend } = props;
  if (spend.state === "capped") return <State mark="new">Cap reached</State>;
  if (spend.state === "warning") return <State mark="new">Near a cap</State>;
  if (spend.cap_usd === null && spend.token_cap === null) {
    return <State mark="quiet">No cap set</State>;
  }
  return <State mark="quiet">Within the caps</State>;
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
    <div class="meter">
      <p class="meter-label">{props.label}</p>
      <div class="track" aria-hidden="true">
        <span
          class={props.lit ? "fill lit" : "fill"}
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

export function Spending() {
  const [spend, setSpend] = useState<Spend | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [dollars, setDollars] = useState("");
  const [tokens, setTokens] = useState("");
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  // The caps as the hub last took them, which the fields are compared with.
  const [stored, setStored] = useState({ dollars: "", tokens: "" });
  const [saved, setSaved] = useState(false);
  const { busy, error, setError, run } = useAction();

  function show(body: Spend) {
    const caps = {
      dollars: capText(body.cap_usd),
      tokens: body.token_cap === null ? "" : String(body.token_cap),
    };
    setSpend(body);
    setStored(caps);
    setDollars(caps.dollars);
    setTokens(caps.tokens);
  }

  useEffect(() => {
    api<Spend>("GET", "/api/settings/spend").then(show, (failed: unknown) => {
      setLoadError(messageOf(failed));
    });
  }, []);

  if (spend === null) {
    return (
      <Panel title="This month">
        <div class="body">
          {loadError === null && (
            <p role="status" class="muted">
              Loading the spend.
            </p>
          )}
          <ErrorAlert message={loadError} />
        </div>
      </Panel>
    );
  }

  function submit(event: Event) {
    event.preventDefault();
    setSaved(false);
    setFieldErrors({});
    const typed = dollars.trim();
    const sent = { dollars, tokens };
    void run(async () => {
      try {
        await api("PATCH", "/api/settings/model", {
          monthly_cap_usd: typed === "" ? null : typed,
          monthly_token_cap: tokenBody(tokens),
        });
      } catch (refused) {
        if (refused instanceof ApiError && refused.fields !== undefined) {
          setFieldErrors(refused.fields);
        }
        setError(messageOf(refused));
        return;
      }
      setStored(sent);
      setSaved(true);
      try {
        // The state is the hub's to say, so it is read again, not worked out.
        show(await api<Spend>("GET", "/api/settings/spend"));
      } catch (failed) {
        setError(messageOf(failed));
      }
    });
  }

  const lit = spend.state !== "ok";
  return (
    <div class="stack">
      <Panel
        title={monthName(spend.month)}
        aside={<SpendState spend={spend} />}
      >
        <div class="body stack">
          <dl class="figures">
            <div>
              <dt>Spent this month</dt>
              <dd>{spentText(spend.spent_usd, spend.spent_known)}</dd>
            </div>
            <div>
              <dt>Tokens this month</dt>
              <dd>{count(spend.tokens)}</dd>
            </div>
          </dl>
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
      </Panel>
      <Panel title="Caps">
        <form onSubmit={submit} noValidate>
          <div class="body stack">
            <p class="muted">
              Leave a cap empty for none. Once either is reached, Panoptes runs
              without the model until the month ends or the cap is raised.
            </p>
            {spend.model.model !== null && !spend.priced && (
              <p class="notice">
                This model has no known price, so a cap in dollars needs its
                price (in Model providers) or a cap in tokens.
              </p>
            )}
            <div class="fields">
              <TextField
                label="Monthly cap in dollars"
                inputmode="decimal"
                value={dollars}
                hint="From 0.01 to 100000, in US dollars over the calendar month (UTC)."
                error={fieldErrors.monthly_cap_usd}
                onInput={setDollars}
              />
              <TextField
                label="Monthly cap in tokens"
                inputmode="numeric"
                value={tokens}
                hint="From 1000 to 10000000000."
                error={fieldErrors.monthly_token_cap}
                onInput={setTokens}
              />
            </div>
            <p class="hint">
              A notice at 80 % and at the cap goes to the channels that take
              system notices, in{" "}
              <Link href="/settings/notifications">Notifications</Link>.
            </p>
            <ErrorAlert message={error} />
          </div>
          <SaveBar
            changed={dollars !== stored.dollars || tokens !== stored.tokens}
            busy={busy}
            saved={saved}
          />
        </form>
      </Panel>
      <EarlierMonths months={spend.months} />
    </div>
  );
}
