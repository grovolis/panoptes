import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { clock, costText, count, lasting, plural } from "../format";
import { ModelLine, type ModelStatus } from "../model-status";
import { NoiseTable } from "../noise";
import { Link } from "../router";
import { ErrorAlert, Panel, State, messageOf } from "../ui";
import { Deliveries, type Delivery } from "./deliveries";
import { type DashboardHeartbeat, HEARTBEAT_PATH } from "./heartbeat";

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
    <Panel title="Provider">
      <div class="body stack">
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
    </Panel>
  );
}

function tookOf(run: Run, newest: boolean): string {
  if (run.finished_ms !== null) return lasting(run.started_ms, run.finished_ms);
  return newest ? "Running" : "Did not finish";
}

function Runs(props: { runs: Run[] }) {
  return (
    <Panel title="Recent runs">
      {props.runs.length === 0 ? (
        <p class="empty">No run has finished yet.</p>
      ) : (
        <table class="runs stack-sm">
          <thead>
            <tr>
              <th scope="col">Started</th>
              <th scope="col">Took</th>
              <th scope="col" class="num">
                Events
              </th>
              <th scope="col" class="num">
                New issues
              </th>
              <th scope="col" class="num">
                Triaged
              </th>
              <th scope="col" class="num">
                Cost
              </th>
              <th scope="col" class="num">
                Digest items
              </th>
              <th scope="col" class="num">
                Alerts
              </th>
            </tr>
          </thead>
          {props.runs.map((run, index) => (
            <tbody key={run.id}>
              <tr class={run.errors.length > 0 ? "has-errors" : undefined}>
                <td class="kind">
                  <time dateTime={new Date(run.started_ms).toISOString()}>
                    {clock(run.started_ms)}
                  </time>
                </td>
                <td data-label="Took">{tookOf(run, index === 0)}</td>
                <td class="num" data-label="Events">
                  {count(run.events_read)}
                </td>
                <td class="num" data-label="New issues">
                  {count(run.new_issues)}
                </td>
                <td class="num" data-label="Triaged">
                  {count(run.triaged)}
                </td>
                <td class="num" data-label="Cost">
                  {costText(run.cost_usd, run.cost_known)}
                </td>
                <td class="num" data-label="Digest items">
                  {count(run.digest_items)}
                </td>
                <td class="num" data-label="Alerts">
                  {count(run.alerts)}
                </td>
              </tr>
              {run.errors.length > 0 && (
                <tr class="run-errors">
                  <td colSpan={8}>
                    {run.errors.map((sentence, i) => (
                      <p key={`${String(i)}-${sentence}`} class="muted">
                        {sentence}
                      </p>
                    ))}
                  </td>
                </tr>
              )}
            </tbody>
          ))}
        </table>
      )}
    </Panel>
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
    <Panel title="Heartbeat">
      <div class="body stack">
        {!configured ? (
          <p>
            <State mark="quiet">Not set</State>
          </p>
        ) : last === null ? (
          <p>No ping has been sent yet.</p>
        ) : (
          <p class="heartbeat-last">
            <span>Last ping</span>
            <time dateTime={new Date(last).toISOString()}>{clock(last)}</time>
            {ok === true ? (
              <State mark="done">Answered</State>
            ) : (
              <State mark="new">Failed</State>
            )}
          </p>
        )}
        {configured && ok === false && since !== null && (
          <p class="muted">{`The pings have failed since ${clock(since)}.`}</p>
        )}
        <p>
          <Link href={HEARTBEAT_PATH}>Heartbeat settings</Link>
        </p>
      </div>
    </Panel>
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
        <div class="body">
          <p>
            {said}{" "}
            <Link href="/settings/notifications">Notification settings</Link>
          </p>
        </div>
      }
    />
  );
}

export function Diagnostics() {
  const [found, setFound] = useState<DiagnosticsBody | null>(null);
  const [names, setNames] = useState<Map<string, string>>(new Map());
  const [loadError, setLoadError] = useState<string | null>(null);

  useEffect(() => {
    api<DiagnosticsBody>("GET", "/api/diagnostics").then(
      setFound,
      (failed: unknown) => {
        setLoadError(messageOf(failed));
      },
    );
    // The names only make the sentence kinder, so a failure leaves the ids.
    api<{ presets: { id: string; name: string }[] }>(
      "GET",
      "/api/settings/presets",
    ).then(
      (body) => {
        setNames(new Map(body.presets.map((p) => [p.id, p.name])));
      },
      () => undefined,
    );
  }, []);

  if (found === null) {
    return (
      <Panel title="Provider">
        <div class="body">
          {loadError === null && (
            <p role="status" class="muted">
              Loading the diagnostics.
            </p>
          )}
          <ErrorAlert message={loadError} />
        </div>
      </Panel>
    );
  }
  return (
    <div class="stack">
      <Provider model={found.model} names={names} />
      <Runs runs={found.runs} />
      <Panel title="Noise">
        <NoiseTable />
      </Panel>
      <Heartbeat heartbeat={found.heartbeat} />
      <Notifications
        failed={found.deliveries.failed_24h}
        latest={found.deliveries.latest}
      />
    </div>
  );
}
