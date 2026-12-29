import { useEffect, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { readWithin } from "../limit";
import { ModelLine, type ModelStatus } from "../model-status";
import { Button, ErrorAlert, useAction } from "../ui";
import { useTurn } from "../unsaved";
import { changeInTime, doubtsOf, unlessSaved } from "./change";
import { Section, Waiting, useRead } from "./parts";
import { MODEL, SPEND } from "./paths";

type Answer = { dry_run: boolean };

export function DryRun() {
  const [on, setOn] = useState<boolean | null>(null);
  const [status, setStatus] = useState<ModelStatus | null>(
    () => kept<{ model: ModelStatus }>(SPEND)?.model ?? null,
  );
  const [saved, setSaved] = useState<string | null>(null);
  const [asked, setAsked] = useState<boolean | null>(null);
  const { busy, error, run } = useAction();
  const inTurn = useTurn();
  const first = useRead(
    (signal) => readWithin<Answer>(MODEL, signal),
    (body) => {
      setOn(body.dry_run);
    },
    () => kept<Answer>(MODEL),
  );

  useEffect(() => {
    // Only for the hub's sentence when there is nothing to dry run with, so
    // a failure here leaves the page as it is.
    readKept<{ model: ModelStatus }>(SPEND).then(
      (body) => {
        setStatus(body.model);
      },
      () => undefined,
    );
  }, []);

  function turn(wanted: boolean) {
    if (busy) return;
    setSaved(null);
    setAsked(wanted);
    void run(async () => {
      const answer = await inTurn(() =>
        changeInTime<Answer>("PATCH", MODEL, { dry_run: wanted }),
      );
      setOn(answer.dry_run);
      setSaved(answer.dry_run ? "Dry run is on." : "Dry run is off.");
    });
  }

  if (on === null) {
    return (
      <Section title="Setting">
        <Waiting
          words="Loading the setting."
          error={first.error}
          onRetry={first.again}
        />
      </Section>
    );
  }

  const unsure = doubtsOf(MODEL).has("dry_run");
  return (
    <>
      <Section title="Setting">
        <div class="set-stack">
          {unsure ? (
            // A box would have to say one or the other, and give only one.
            <>
              <p>Whether dry run is on is not known. Set it again.</p>
              <div class="set-acts">
                {[true, false].map((wanted) => (
                  <Button
                    key={wanted}
                    disabled={busy}
                    onClick={() => {
                      turn(wanted);
                    }}
                  >
                    {wanted ? "Turn on" : "Turn off"}
                  </Button>
                ))}
              </div>
            </>
          ) : (
            <label class="set-check">
              <input
                type="checkbox"
                checked={on}
                onChange={(event) => {
                  // Held until the hub has answered, so that a refusal leaves
                  // the box as the setting is.
                  event.currentTarget.checked = on;
                  turn(!on);
                }}
              />
              Dry run
            </label>
          )}
          {status?.reason === "no_provider" && <ModelLine status={status} />}
          <ErrorAlert message={unlessSaved(error, unsure || on !== asked)} />
          <p role="status" aria-live="polite" class="set-said">
            {saved}
          </p>
        </div>
      </Section>
      <Section title="What it does">
        <div class="set-stack">
          <p>
            Each run builds the requests it would send to the model, after
            redaction and with the privacy level applied, and writes them to the
            hub's log instead of sending them. It needs no key and spends
            nothing. A provider and a model must be chosen first.
          </p>
          <p>
            Notifications are written to the hub's log too, test messages
            included, instead of being sent to their channels.
          </p>
        </div>
      </Section>
      <Section title="What it does not do">
        <div class="set-stack">
          <p>
            It is still a real run: it reads the logs from where the last run
            stopped and records the issues it finds. Hard rules still alert in
            Panoptes's own words; the rest wait to be assessed in a run with the
            model, and a dry run writes the same requests again each run until
            it is turned off.
          </p>
          <p>
            To print one run's requests instead, run{" "}
            <code>panoptes run-once --dry-run</code> inside the container.
          </p>
        </div>
      </Section>
    </>
  );
}
