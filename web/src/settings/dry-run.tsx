import { useEffect, useState } from "preact/hooks";

import { api } from "../api";
import { ModelLine, type ModelStatus } from "../model-status";
import { Panel, ErrorAlert, messageOf, useAction } from "../ui";

type Answer = { dry_run: boolean };

export function DryRun() {
  const [on, setOn] = useState<boolean | null>(null);
  const [status, setStatus] = useState<ModelStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [saved, setSaved] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  useEffect(() => {
    api<Answer>("GET", "/api/settings/model").then(
      (body) => {
        setOn(body.dry_run);
      },
      (failed: unknown) => {
        setLoadError(messageOf(failed));
      },
    );
    // Only for the hub's sentence when there is nothing to dry run with, so
    // a failure here leaves the page as it is.
    api<{ model: ModelStatus }>("GET", "/api/settings/spend").then(
      (body) => {
        setStatus(body.model);
      },
      () => undefined,
    );
  }, []);

  function change(wanted: boolean) {
    if (busy) return;
    setSaved(null);
    void run(async () => {
      const answer = await api<Answer>("PATCH", "/api/settings/model", {
        dry_run: wanted,
      });
      setOn(answer.dry_run);
      setSaved(answer.dry_run ? "Dry run is on." : "Dry run is off.");
    });
  }

  if (on === null) {
    return (
      <Panel title="Setting">
        <div class="body">
          {loadError === null && (
            <p role="status" class="muted">
              Loading the setting.
            </p>
          )}
          <ErrorAlert message={loadError} />
        </div>
      </Panel>
    );
  }

  return (
    <div class="stack">
      <Panel title="Setting">
        <div class="body stack">
          <div class="field">
            <label class="check">
              <input
                type="checkbox"
                checked={on}
                onChange={(event) => {
                  // Held until the hub has answered, so that a refusal leaves
                  // the box as the setting is.
                  event.currentTarget.checked = on;
                  change(!on);
                }}
              />
              Dry run
            </label>
          </div>
          {status?.reason === "no_provider" && <ModelLine status={status} />}
          <ErrorAlert message={error} />
          <p role="status" aria-live="polite" class="result notice ok">
            {saved}
          </p>
        </div>
      </Panel>
      <Panel title="What it does">
        <div class="body stack">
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
      </Panel>
      <Panel title="What it does not do">
        <div class="body stack">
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
      </Panel>
    </div>
  );
}
