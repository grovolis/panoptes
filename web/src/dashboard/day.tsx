import { useId } from "preact/hooks";

import { clock, costText, count } from "../format";
import { ModelLine } from "../model-status";
import { Link } from "../router";
import type { DashboardBody } from "./dashboard";

const DAY = 86_400_000;

// Which digest takes what can wait: by its time alone within a day, else
// with its date.
function digestWords(ms: number | null, now: number): string {
  if (ms === null) return "The next digest covers them";
  const when = ms - now < DAY ? clock(ms, ms) : clock(ms, now);
  return `The digest at ${when} covers them`;
}

// The day's figures: what can wait for the digest, the lines read, what was
// sent to the model and the alerts sent, over the timeline's 24 hours.
export function Day(props: { body: DashboardBody; now: number }) {
  const id = useId();
  const { pipeline, model } = props.body;
  const waiting = props.body.can_wait.length + props.body.can_wait_more;
  const unused = model.state !== "on" && model.sentence !== null;
  const cost = costText(pipeline.model_cost_usd, pipeline.model_cost_known);
  return (
    <section class="ov-panel ov-day" aria-labelledby={id}>
      <h2 id={id}>
        Handled today <small>without you</small>
      </h2>
      <div class="ov-waits">
        {waiting > 0 ? (
          <>
            <b>{count(waiting)} can wait</b>
            <Link href="/issues?severity=digest">
              {digestWords(props.body.next_digest_ms, props.now)}
            </Link>
          </>
        ) : (
          <span>Nothing is waiting for the digest.</span>
        )}
      </div>
      <div class="ov-figs">
        <span>
          <b>{count(pipeline.events_read)}</b>lines read
        </span>
        <span>
          <b>{count(pipeline.triaged)}</b>sent to the model
        </span>
        <span>
          <b>{count(pipeline.alerts)}</b>
          {pipeline.alerts === 1 ? "alert sent" : "alerts sent"}
        </span>
      </div>
      {unused ? (
        <div class="ov-offnet">
          <ModelLine status={model} />
        </div>
      ) : (
        <p class="ov-offnet">
          {pipeline.triaged > 0
            ? `Only the ${count(pipeline.triaged)} new patterns left your network, at a cost of ${cost}.`
            : "Nothing left your network."}
        </p>
      )}
    </section>
  );
}
