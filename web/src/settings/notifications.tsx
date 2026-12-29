import { useState } from "preact/hooks";

import { SaveBar } from "../save-bar";
import { SelectField, TextField } from "../fields";
import { ErrorAlert, useAction } from "../ui";
import {
  ChannelForm,
  ChannelList,
  Leftover,
  type NotificationSettings,
  type NotificationsBody,
  SETTINGS,
  type TestOutcome,
  refusedFields,
  useChannels,
  whole,
} from "./channels";
import { changeInTime, unlessSaved, unsettledIn } from "./change";
import { Deliveries, useDeliveries } from "./deliveries";
import { ThisDevice } from "./device";
import { useDraft } from "./draft";
import { Section, Waiting } from "./parts";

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
  unsure: string[],
): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(form).filter(
      ([name, value]) =>
        stored[name as keyof NotificationSettings] !== value ||
        unsure.includes(name),
    ),
  );
}

// One panel's save: it sends only the fields that differ from what the hub
// last said, or of which it is not known what the hub has, and shows the hub's
// sentence under each field it refused.
function useSettingsSave(
  stored: NotificationSettings,
  unsure: string[],
  onSaved: (settings: NotificationSettings) => void,
) {
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saved, setSaved] = useState(false);
  const action = useAction();

  function changed(form: Record<string, unknown>): boolean {
    return Object.keys(changedOnly(form, stored, unsure)).length > 0;
  }

  async function save(form: Record<string, unknown>) {
    if (action.busy) return;
    setErrors({});
    const changes = changedOnly(form, stored, unsure);
    if (Object.keys(changes).length === 0) {
      action.setError(null);
      return;
    }
    setSaved(false);
    await action.run(async () => {
      let answer: NotificationsBody;
      try {
        answer = await changeInTime<NotificationsBody>(
          "PATCH",
          SETTINGS,
          changes,
        );
      } catch (caught) {
        const fields = refusedFields(caught);
        if (fields !== null) setErrors(fields);
        throw caught;
      }
      onSaved(answer.settings);
      setSaved(true);
    });
  }

  function discard() {
    setErrors({});
    action.setError(null);
    setSaved(false);
  }
  return { errors, saved, changed, save, discard, ...action };
}

// Under a panel's fields: the hub's refusal.
function SaveStatus(props: {
  error: string | null;
  errors: Record<string, string>;
  shown: string[];
}) {
  return (
    <>
      <ErrorAlert message={props.error} />
      <Leftover errors={props.errors} shown={props.shown} />
    </>
  );
}

// The fields of the two forms by the hub's names.
const ALERTS = {
  perHour: "alerts_per_hour",
  coolDown: "cool_down_minutes",
  baseUrl: "base_url",
};
const DIGEST = {
  time: "digest_time",
  zone: "digest_timezone",
  allClear: "all_clear",
};

function AlertSettings(props: {
  stored: NotificationSettings;
  onSaved: (own: Partial<NotificationSettings>) => void;
}) {
  const { stored } = props;
  const draft = useDraft<{
    perHour: string;
    coolDown: string;
    baseUrl: string;
  }>((name) => unsettledIn(SETTINGS).has(ALERTS[name]));
  const was = {
    perHour: String(stored.alerts_per_hour),
    coolDown: String(stored.cool_down_minutes),
    baseUrl: stored.base_url ?? "",
  };
  const shown = draft.over(was);
  const { perHour, coolDown, baseUrl } = shown;
  const saving = useSettingsSave(
    stored,
    draft.unsure.map((name) => ALERTS[name]),
    (settings) => {
      const { alerts_per_hour, cool_down_minutes, base_url } = settings;
      draft.settle(shown);
      props.onSaved({ alerts_per_hour, cool_down_minutes, base_url });
    },
  );
  const { errors } = saving;

  function form() {
    const typed = baseUrl.trim();
    return {
      alerts_per_hour: whole(perHour),
      cool_down_minutes: whole(coolDown),
      base_url: typed === "" ? null : typed,
    };
  }

  return (
    <Section title="Alerts">
      <form class="set-form" noValidate>
        <div class="set-fields">
          <TextField
            label="Alerts an hour"
            inputmode="numeric"
            value={perHour}
            hint="From 1 to 60. Past it, the streams that would alert wait and go out together in one message."
            error={errors.alerts_per_hour}
            onInput={(perHour) => {
              draft.edit({ perHour }, was);
            }}
          />
          <TextField
            label="Cool-down in minutes"
            inputmode="numeric"
            value={coolDown}
            hint="From 0 to 1440. After an alert, a stream does not alert again for this long."
            error={errors.cool_down_minutes}
            onInput={(coolDown) => {
              draft.edit({ coolDown }, was);
            }}
          />
          <TextField
            label="Hub address"
            value={baseUrl}
            placeholder="https://panoptes.example.org"
            hint="The address the hub is reached at, for the link to an issue in a message. Leave empty for no link."
            error={errors.base_url}
            onInput={(baseUrl) => {
              draft.edit({ baseUrl }, was);
            }}
          />
        </div>
        <SaveStatus
          error={unlessSaved(saving.error, saving.changed(form()))}
          errors={errors}
          shown={["alerts_per_hour", "cool_down_minutes", "base_url"]}
        />
        <SaveBar
          changed={saving.changed(form())}
          busy={saving.busy}
          saved={saving.saved}
          onSave={() => saving.save(form())}
          onDiscard={() => {
            draft.discard();
            saving.discard();
          }}
        />
      </form>
    </Section>
  );
}

function DigestSettings(props: {
  stored: NotificationSettings;
  onSaved: (own: Partial<NotificationSettings>) => void;
}) {
  const { stored } = props;
  const draft = useDraft<{ time: string; zone: string; allClear: boolean }>(
    (name) => unsettledIn(SETTINGS).has(DIGEST[name]),
  );
  const was = {
    time: stored.digest_time,
    zone: stored.digest_timezone,
    allClear: stored.all_clear,
  };
  const shown = draft.over(was);
  const { time, zone, allClear } = shown;
  const zones = timezones();

  const saving = useSettingsSave(
    stored,
    draft.unsure.map((name) => DIGEST[name]),
    (settings) => {
      const { digest_time, digest_timezone, all_clear } = settings;
      draft.settle(shown);
      props.onSaved({ digest_time, digest_timezone, all_clear });
    },
  );
  const { errors } = saving;

  function form() {
    return {
      digest_time: time.trim(),
      digest_timezone: zone.trim(),
      all_clear: allClear,
    };
  }
  const zoneHint = "The digest's time is read in this time zone.";

  // A zone the hub knows and the browser does not list is still offered.
  const listed =
    zones === null || zone === "" || zones.includes(zone)
      ? zones
      : [zone, ...zones];

  return (
    <Section title="Digest">
      <form class="set-form" noValidate>
        <div class="set-fields">
          <TextField
            label="Digest time"
            type="time"
            value={time}
            error={errors.digest_time}
            onInput={(time) => {
              draft.edit({ time }, was);
            }}
          />
          {listed === null ? (
            <TextField
              label="Time zone"
              value={zone}
              placeholder="Europe/London"
              hint="A name such as Europe/London. Leave empty for the hub's own time zone."
              error={errors.digest_timezone}
              onInput={(zone) => {
                draft.edit({ zone }, was);
              }}
            />
          ) : (
            <SelectField
              label="Time zone"
              value={zone}
              options={[
                ["", "The hub's own time zone"],
                ...listed.map((name): [string, string] => [name, name]),
              ]}
              hint={zoneHint}
              error={errors.digest_timezone}
              onChange={(zone) => {
                draft.edit({ zone }, was);
              }}
            />
          )}
        </div>
        <label class="set-check">
          <input
            type="checkbox"
            checked={allClear}
            onChange={(event) => {
              draft.edit({ allClear: event.currentTarget.checked }, was);
            }}
          />
          Send a digest on a day with nothing to report
        </label>
        {errors.all_clear !== undefined && (
          <p class="field-error">{errors.all_clear}</p>
        )}
        <SaveStatus
          error={unlessSaved(saving.error, saving.changed(form()))}
          errors={errors}
          shown={["digest_time", "digest_timezone", "all_clear"]}
        />
        <SaveBar
          changed={saving.changed(form())}
          busy={saving.busy}
          saved={saving.saved}
          onSave={() => saving.save(form())}
          onDiscard={() => {
            draft.discard();
            saving.discard();
          }}
        />
      </form>
    </Section>
  );
}

export function Notifications() {
  const channels = useChannels();
  const deliveries = useDeliveries();
  const { settings } = channels;

  if (settings === null) {
    return (
      <Section title="Channels">
        <Waiting
          words="Loading the notification settings."
          error={channels.error}
          onRetry={() => {
            void channels.reload();
          }}
        />
      </Section>
    );
  }

  // Each form takes only its own settings from an answer, which holds them
  // all: one changed meanwhile on another device would otherwise make the
  // other form look changed here, where nobody touched it.
  function onSaved(own: Partial<NotificationSettings>) {
    channels.setSettings((was) => (was === null ? was : { ...was, ...own }));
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
    <>
      {channels.dryRun && (
        <p class="set-said warn">
          Dry run is on: notifications are written to the hub's log instead of
          being sent.
        </p>
      )}
      <ThisDevice
        channels={channels.channels}
        onAdded={() => {
          void channels.reload();
        }}
        onRemove={onRemove}
        onTest={onTest}
      />
      <Section title="Channels">
        <ErrorAlert message={channels.error} />
        <ChannelList
          channels={channels.channels}
          onTest={onTest}
          onRemove={onRemove}
          onReplace={channels.replaceAddress}
          onAssign={(id, changes) => channels.update(id, changes)}
        />
      </Section>
      <Section title="Add a channel">
        <ChannelForm
          add={channels.add}
          onSaved={() => {
            // The hook's add has already put it in the list.
          }}
        />
      </Section>
      <AlertSettings stored={settings} onSaved={onSaved} />
      <DigestSettings stored={settings} onSaved={onSaved} />
      <Deliveries deliveries={deliveries.deliveries} error={deliveries.error} />
    </>
  );
}
