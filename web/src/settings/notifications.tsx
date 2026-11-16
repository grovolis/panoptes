import { useState } from "preact/hooks";

import { api } from "../api";
import { Button, ErrorAlert, Panel, TextField, useAction } from "../ui";
import {
  ChannelForm,
  ChannelList,
  Leftover,
  type NotificationSettings,
  type NotificationsBody,
  SETTINGS,
  SelectField,
  type TestOutcome,
  refusedFields,
  useChannels,
  whole,
} from "./channels";
import { Deliveries, useDeliveries } from "./deliveries";

// The wizard and the page share the channel pieces; either file gives them.
export {
  type Assignment,
  type Channel,
  ChannelForm,
  ChannelList,
  type TestOutcome,
  TestResult,
  useChannels,
} from "./channels";

function timezones(): string[] | null {
  try {
    return Intl.supportedValuesOf("timeZone");
  } catch {
    return null;
  }
}

function changedOnly(
  form: Record<string, unknown>,
  stored: NotificationSettings,
): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(form).filter(
      ([name, value]) => stored[name as keyof NotificationSettings] !== value,
    ),
  );
}

// One panel's Save: it sends only the fields that differ from what the hub
// last said, and shows the hub's sentence under each field it refused.
function useSettingsSave(
  stored: NotificationSettings,
  onSaved: (settings: NotificationSettings) => void,
  savedWords: string,
) {
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [result, setResult] = useState<string | null>(null);
  const action = useAction();

  function save(form: Record<string, unknown>) {
    if (action.busy) return;
    setResult(null);
    setErrors({});
    const changes = changedOnly(form, stored);
    if (Object.keys(changes).length === 0) {
      action.setError(null);
      setResult("Nothing has changed.");
      return;
    }
    void action.run(async () => {
      let answer: NotificationsBody;
      try {
        answer = await api<NotificationsBody>("PATCH", SETTINGS, changes);
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      onSaved(answer.settings);
      setResult(savedWords);
    });
  }
  return { errors, result, save, ...action };
}

// Under a panel's fields: the hub's refusal, and whether the Save took.
function SaveStatus(props: {
  error: string | null;
  result: string | null;
  errors: Record<string, string>;
  shown: string[];
}) {
  return (
    <>
      <ErrorAlert message={props.error} />
      <Leftover errors={props.errors} shown={props.shown} />
      <p role="status" aria-live="polite" class="result notice ok">
        {props.result}
      </p>
    </>
  );
}

function AlertSettings(props: {
  stored: NotificationSettings;
  onSaved: (settings: NotificationSettings) => void;
}) {
  const { stored } = props;
  const [perHour, setPerHour] = useState(String(stored.alerts_per_hour));
  const [coolDown, setCoolDown] = useState(String(stored.cool_down_minutes));
  const [baseUrl, setBaseUrl] = useState(stored.base_url ?? "");
  const saving = useSettingsSave(
    stored,
    (settings) => {
      setPerHour(String(settings.alerts_per_hour));
      setCoolDown(String(settings.cool_down_minutes));
      setBaseUrl(settings.base_url ?? "");
      props.onSaved(settings);
    },
    "Alert settings saved.",
  );
  const { errors } = saving;

  return (
    <Panel title="Alerts">
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          const typed = baseUrl.trim();
          saving.save({
            alerts_per_hour: whole(perHour),
            cool_down_minutes: whole(coolDown),
            base_url: typed === "" ? null : typed,
          });
        }}
      >
        <div class="body stack">
          <div class="fields">
            <TextField
              label="Alerts an hour"
              inputmode="numeric"
              value={perHour}
              hint="From 1 to 60. Past it, the streams that would alert wait and go out together in one message."
              error={errors.alerts_per_hour}
              onInput={setPerHour}
            />
            <TextField
              label="Cool-down in minutes"
              inputmode="numeric"
              value={coolDown}
              hint="From 0 to 1440. After an alert, a stream does not alert again for this long."
              error={errors.cool_down_minutes}
              onInput={setCoolDown}
            />
          </div>
          <TextField
            label="Base URL"
            value={baseUrl}
            placeholder="https://panoptes.example.org"
            hint="Used for the link to an issue. Leave empty for no link."
            error={errors.base_url}
            onInput={setBaseUrl}
          />
          <SaveStatus
            error={saving.error}
            result={saving.result}
            errors={errors}
            shown={["alerts_per_hour", "cool_down_minutes", "base_url"]}
          />
        </div>
        <div class="panel-actions">
          <Button type="submit" primary disabled={saving.busy}>
            Save alert settings
          </Button>
        </div>
      </form>
    </Panel>
  );
}

function DigestSettings(props: {
  stored: NotificationSettings;
  onSaved: (settings: NotificationSettings) => void;
}) {
  const { stored } = props;
  const [time, setTime] = useState(stored.digest_time);
  const [zone, setZone] = useState(stored.digest_timezone);
  const [allClear, setAllClear] = useState(stored.all_clear);
  const zones = timezones();
  const saving = useSettingsSave(
    stored,
    (settings) => {
      setTime(settings.digest_time);
      setZone(settings.digest_timezone);
      setAllClear(settings.all_clear);
      props.onSaved(settings);
    },
    "Digest settings saved.",
  );
  const { errors } = saving;
  const zoneHint = "The digest's time is read in this timezone.";

  // A zone the hub knows and the browser does not list is still offered.
  const listed =
    zones === null || zone === "" || zones.includes(zone)
      ? zones
      : [zone, ...zones];

  return (
    <Panel title="Digest">
      <form
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          saving.save({
            digest_time: time.trim(),
            digest_timezone: zone.trim(),
            all_clear: allClear,
          });
        }}
      >
        <div class="body stack">
          <div class="fields">
            <TextField
              label="Digest time"
              value={time}
              placeholder="08:00"
              hint="24-hour, as HH:MM."
              error={errors.digest_time}
              onInput={setTime}
            />
            {listed === null ? (
              <TextField
                label="Timezone"
                value={zone}
                placeholder="Europe/London"
                hint="A name such as Europe/London. Leave empty for the hub's own timezone."
                error={errors.digest_timezone}
                onInput={setZone}
              />
            ) : (
              <SelectField
                label="Timezone"
                value={zone}
                options={[
                  ["", "The hub's own timezone"],
                  ...listed.map((name): [string, string] => [name, name]),
                ]}
                hint={zoneHint}
                error={errors.digest_timezone}
                onChange={setZone}
              />
            )}
          </div>
          <label class="check">
            <input
              type="checkbox"
              checked={allClear}
              onChange={(event) => {
                setAllClear(event.currentTarget.checked);
              }}
            />
            Send a digest on a day with nothing to report
          </label>
          {errors.all_clear !== undefined && (
            <p class="field-error">{errors.all_clear}</p>
          )}
          <SaveStatus
            error={saving.error}
            result={saving.result}
            errors={errors}
            shown={["digest_time", "digest_timezone", "all_clear"]}
          />
        </div>
        <div class="panel-actions">
          <Button type="submit" primary disabled={saving.busy}>
            Save digest settings
          </Button>
        </div>
      </form>
    </Panel>
  );
}

export function Notifications() {
  const channels = useChannels();
  const deliveries = useDeliveries();
  const { settings } = channels;

  if (settings === null) {
    return (
      <Panel title="Channels">
        <div class="body">
          {channels.error === null && (
            <p role="status" class="muted">
              Loading the notification settings.
            </p>
          )}
          <ErrorAlert message={channels.error} />
        </div>
      </Panel>
    );
  }

  async function onTest(id: number): Promise<TestOutcome> {
    const outcome = await channels.test(id);
    void deliveries.reload();
    return outcome;
  }

  async function onRemove(id: number): Promise<void> {
    await channels.remove(id);
    void deliveries.reload();
  }

  return (
    <div class="stack">
      {channels.dryRun && (
        <p class="notice">
          Dry run is on: notifications are written to the hub's log instead of
          being sent.
        </p>
      )}
      <Panel title="Channels">
        {channels.error !== null && (
          <div class="body">
            <ErrorAlert message={channels.error} />
          </div>
        )}
        <ChannelList
          channels={channels.channels}
          onTest={onTest}
          onRemove={onRemove}
          onReplace={channels.replaceAddress}
          onAssign={(id, changes) => channels.update(id, changes)}
        />
      </Panel>
      <Panel title="Add a channel">
        <ChannelForm
          add={channels.add}
          onSaved={() => {
            // The hook's add has already put it in the list.
          }}
        />
      </Panel>
      <AlertSettings stored={settings} onSaved={channels.setSettings} />
      <DigestSettings stored={settings} onSaved={channels.setSettings} />
      <Deliveries deliveries={deliveries.deliveries} error={deliveries.error} />
    </div>
  );
}
