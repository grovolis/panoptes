import { useEffect, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { readWithin } from "../limit";
import { clock, costText, count, lasting, plural } from "../format";
import { ModelLine, type ModelStatus } from "../model-status";
import { Link } from "../router";
import { State } from "../ui";
import { Deliveries, type Delivery } from "./deliveries";
import { type DashboardHeartbeat, HEARTBEAT_PATH } from "./heartbeat";
import { NoiseFigures } from "./noise";
import { MiniBar, Scroll, Section, Waiting, useRead } from "./parts";
import { DIAGNOSTICS, PRESETS } from "./paths";

type Run = {
  id: number;
  started_ms: number;
  finished_ms: number | null;
  events_read: number;
  candidates: number;
  new_issues: number;
  triaged: number;
  cost_usd: string;
  cost_known: boolean;
  digest_items: number;
  alerts: number;
  errors: string[];
};

type DiagnosticsBody = {
  model: ModelStatus;
  runs: Run[];
  deliveries: { failed_24h: number; latest: Delivery[] };
  heartbeat: DashboardHeartbeat;
};

function Provider(props: { model: ModelStatus; names: Map<string, string> }) {
  const { model } = props;
  const found = model.last_error;
  const preset = model.preset ?? "";
  return (
    <Section title="Provider">
      <div class="set-stack">
        {model.state === "on" ? (
          <p>
            {`The model is in use: ${model.model ?? ""} through ${props.names.get(preset) ?? preset}.`}
          </p>
        ) : (
          <ModelLine status={model} />
        )}
        <p>
          {found === null
            ? "No provider error since the last run that reached the provider."
            : `Last provider error: ${found.sentence} ${clock(found.at_ms)}.`}
        </p>
      </div>
    </Section>
  );
}

function tookOf(run: Run, newest: boolean): string {
  if (run.finished_ms !== null) return lasting(run.started_ms, run.finished_ms);
  return newest ? "Running" : "Did not finish";
}

function tookMs(run: Run): number {
  return run.finished_ms === null ? 0 : run.finished_ms - run.started_ms;
}

// How long each run took and how much it read are drawn beside their
// figures, each against the most of the runs listed, so that a slow run or a
// burst of lines shows without reading down the column.
function Runs(props: { runs: Run[] }) {
  const longest = Math.max(0, ...props.runs.map(tookMs));
  const most = Math.max(0, ...props.runs.map((run) => run.events_read));
  return (
    <Section title="Recent runs">
      {props.runs.length === 0 ? (
        <p class="set-empty">No run has finished yet.</p>
      ) : (
        <Scroll label="Recent runs, a table">
          <table class="set-table set-wide">
            <thead>
              <tr>
                <th scope="col">Started</th>
                <th scope="col">Took</th>
                <th scope="col">Lines read</th>
                <th scope="col" class="set-num">
                  New issues
                </th>
                <th scope="col" class="set-num">
                  Triaged
                </th>
                <th scope="col" class="set-num">
                  Cost
                </th>
                <th scope="col" class="set-num">
                  Digest items
                </th>
                <th scope="col" class="set-num">
                  Alerts
                </th>
              </tr>
            </thead>
            {props.runs.map((run, index) => (
              <tbody key={run.id}>
                <tr class={run.errors.length > 0 ? "set-told" : undefined}>
                  <td>
                    <time dateTime={new Date(run.started_ms).toISOString()}>
                      {clock(run.started_ms)}
                    </time>
                  </td>
                  <td>
                    <span class="set-barred">
                      <span>{tookOf(run, index === 0)}</span>
                      {run.finished_ms !== null && (
                        <MiniBar value={tookMs(run)} most={longest} />
                      )}
                    </span>
                  </td>
                  <td>
                    <span class="set-barred">
                      <span>{count(run.events_read)}</span>
                      <MiniBar value={run.events_read} most={most} />
                    </span>
                  </td>
                  <td class="set-num">{count(run.new_issues)}</td>
                  <td class="set-num">{count(run.triaged)}</td>
                  <td class="set-num">
                    {costText(run.cost_usd, run.cost_known)}
                  </td>
                  <td class="set-num">{count(run.digest_items)}</td>
                  <td class="set-num">{count(run.alerts)}</td>
                </tr>
                {run.errors.length > 0 && (
                  <tr class="set-under">
                    <td colSpan={8}>
                      {run.errors.map((sentence, i) => (
                        <p key={`${String(i)}-${sentence}`}>{sentence}</p>
                      ))}
                    </td>
                  </tr>
                )}
              </tbody>
            ))}
          </table>
        </Scroll>
      )}
    </Section>
  );
}

function Heartbeat(props: { heartbeat: DashboardHeartbeat }) {
  const {
    configured,
    last_ms: last,
    ok,
    failing_since_ms: since,
  } = props.heartbeat;
  return (
    <Section title="Heartbeat">
      <div class="set-stack">
        {!configured ? (
          <p>
            <State kind="quiet">Not set</State>
          </p>
        ) : last === null ? (
          <p>No ping has been sent yet.</p>
        ) : (
          <p class="set-ping">
            <span>Last ping</span>
            <time dateTime={new Date(last).toISOString()}>{clock(last)}</time>
            {ok === true ? (
              <State kind="ok">Answered</State>
            ) : (
              <State kind="needs">Failed</State>
            )}
          </p>
        )}
        {configured && ok === false && since !== null && (
          <p class="set-words">{`The pings have failed since ${clock(since)}.`}</p>
        )}
        <p class="set-words">
          <Link href={HEARTBEAT_PATH}>Heartbeat</Link>
        </p>
      </div>
    </Section>
  );
}

function Notifications(props: { failed: number; latest: Delivery[] }) {
  const said =
    props.failed === 0
      ? "No delivery has failed in the last 24 hours."
      : `${plural(props.failed, "delivery", "deliveries")} failed in the last 24 hours.`;
  return (
    <Deliveries
      heading="Notifications"
      deliveries={props.latest}
      error={null}
      lead={
        <p class="set-words">
          {said} <Link href="/settings/notifications">Notifications</Link>
        </p>
      }
    />
  );
}

// The presets' names by id, for the sentence of a run that names one.
function namesOf(
  body: { presets: { id: string; name: string }[] } | undefined,
): Map<string, string> {
  return new Map((body?.presets ?? []).map((p) => [p.id, p.name]));
}

export function Diagnostics() {
  const [found, setFound] = useState<DiagnosticsBody | null>(null);
  const [names, setNames] = useState<Map<string, string>>(() =>
    namesOf(kept(PRESETS)),
  );
  const first = useRead(
    (signal) => readWithin<DiagnosticsBody>(DIAGNOSTICS, signal),
    setFound,
    () => kept<DiagnosticsBody>(DIAGNOSTICS),
  );

  useEffect(() => {
    // The names only make the sentence kinder, so a failure leaves the ids.
    readKept<{ presets: { id: string; name: string }[] }>(PRESETS).then(
      (body) => {
        setNames(namesOf(body));
      },
      () => undefined,
    );
  }, []);

  if (found === null) {
    return (
      <Section title="Provider">
        <Waiting
          words="Loading the diagnostics."
          error={first.error}
          onRetry={first.again}
        />
      </Section>
    );
  }
  return (
    <>
      <Provider model={found.model} names={names} />
      <Runs runs={found.runs} />
      <Section title="Noise">
        <NoiseFigures />
      </Section>
      <Heartbeat heartbeat={found.heartbeat} />
      <Notifications
        failed={found.deliveries.failed_24h}
        latest={found.deliveries.latest}
      />
    </>
  );
}
