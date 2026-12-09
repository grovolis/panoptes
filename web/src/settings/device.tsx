import { useEffect, useRef, useState } from "preact/hooks";

import {
  deviceName,
  hubKey,
  subscribe,
  thisDevice,
  unsubscribe,
  unsupported,
  type Unsupported,
} from "../push";
import { Button, ErrorAlert, messageOf, useAction } from "../ui";
import { type Channel, type TestOutcome, TestResult } from "./channels";
import { Section } from "./parts";

// How long the app waits for its service worker before saying it could not start.
const WORKER_WAIT_MS = 10_000;

type Why = Unsupported | "worker";

type Status =
  | { kind: "checking" }
  | { kind: "unsupported"; why: Why }
  | { kind: "blocked" }
  | { kind: "off" }
  | { kind: "on"; channel: Channel };

// What the panel asks of the browser, given by the tests in place of the real one.
export type DeviceHost = {
  unsupported: () => Unsupported | null;
  permission: () => NotificationPermission;
  registration: () => Promise<ServiceWorkerRegistration | null>;
  name: string;
};

function readyWorker(): Promise<ServiceWorkerRegistration | null> {
  return Promise.race([
    navigator.serviceWorker.ready,
    new Promise<null>((done) => {
      window.setTimeout(() => {
        done(null);
      }, WORKER_WAIT_MS);
    }),
  ]);
}

const BROWSER: DeviceHost = {
  unsupported: () => unsupported(),
  permission: () => Notification.permission,
  registration: readyWorker,
  name: deviceName(navigator.userAgent, navigator.maxTouchPoints),
};

export const WHY: Record<Why, string> = {
  https:
    "This browser offers notifications only to a hub served over HTTPS, as for passkeys.",
  "home-screen":
    "On iPhone and iPad, notifications come only to Panoptes on the Home Screen. Tap Share, then Add to Home Screen, open Panoptes from there and turn them on here.",
  browser: "This browser cannot take notifications from Panoptes.",
  worker:
    "Panoptes could not start in the background here. Reload the page and try again.",
};

export const BLOCKED =
  "Notifications from Panoptes are blocked in this browser. Allow them in its settings for this site, then reload the page.";

export function ThisDevice(props: {
  channels: Channel[];
  // The list is read again once this device joins it.
  onAdded: () => void;
  onRemove: (id: number) => Promise<void>;
  onTest: (id: number) => Promise<TestOutcome>;
  host?: DeviceHost;
}) {
  const host = props.host ?? BROWSER;
  const [status, setStatus] = useState<Status>({ kind: "checking" });
  const [outcome, setOutcome] = useState<TestOutcome | null>(null);
  const action = useAction();
  // Held from the first look, so that a tap subscribes at once: Safari asks for permission only
  // while it is still handling the tap.
  const registration = useRef<ServiceWorkerRegistration | null>(null);
  const key = useRef<string | null>(null);

  useEffect(() => {
    let live = true;
    async function look(): Promise<Status> {
      const why = host.unsupported();
      if (why !== null) return { kind: "unsupported", why };
      if (host.permission() === "denied") return { kind: "blocked" };
      const found = await host.registration();
      if (found === null) return { kind: "unsupported", why: "worker" };
      registration.current = found;
      key.current = await hubKey();
      const channel = await thisDevice(found, key.current);
      return channel === null ? { kind: "off" } : { kind: "on", channel };
    }
    look().then(
      (next) => {
        if (live) setStatus(next);
      },
      (caught: unknown) => {
        if (!live) return;
        setStatus({ kind: "off" });
        action.setError(messageOf(caught));
      },
    );
    return () => {
      live = false;
    };
  }, []);

  // Removed from the list below, it no longer reaches this device.
  const listed =
    status.kind === "on"
      ? props.channels.find((c) => c.id === status.channel.id)
      : undefined;
  const shown: Status =
    status.kind === "on" && listed === undefined ? { kind: "off" } : status;

  function turnOn() {
    const found = registration.current;
    const held = key.current;
    if (action.busy || found === null || held === null) return;
    setOutcome(null);
    void action.run(async () => {
      try {
        const channel = await subscribe(found, held, host.name);
        setStatus({ kind: "on", channel });
        props.onAdded();
      } catch (caught) {
        if (host.permission() === "denied") {
          setStatus({ kind: "blocked" });
          return;
        }
        throw caught;
      }
    });
  }

  function turnOff(channel: Channel) {
    const found = registration.current;
    if (action.busy || found === null) return;
    setOutcome(null);
    void action.run(async () => {
      await unsubscribe(found);
      await props.onRemove(channel.id);
      setStatus({ kind: "off" });
    });
  }

  function test(channel: Channel) {
    if (action.busy) return;
    setOutcome(null);
    void action.run(async () => {
      setOutcome(await props.onTest(channel.id));
    });
  }

  return (
    <Section title="This device">
      {shown.kind === "checking" && (
        <p role="status" class="set-said">
          Checking whether this device can take notifications.
        </p>
      )}
      {shown.kind === "unsupported" && <p class="set-said">{WHY[shown.why]}</p>}
      {shown.kind === "blocked" && <p class="set-said warn">{BLOCKED}</p>}
      {shown.kind === "off" && (
        <div class="set-secret">
          <p>
            <b>Notifications are off on this device.</b>
            <span>
              Turned on, alerts come to it as notifications, even with Panoptes
              closed.
            </span>
          </p>
          <div class="set-acts">
            <Button primary disabled={action.busy} onClick={turnOn}>
              Turn on notifications
            </Button>
          </div>
        </div>
      )}
      {shown.kind === "on" && listed !== undefined && (
        <div class="set-secret">
          <p>
            <b>This device gets notifications as {listed.name}.</b>
            <span>What it takes is set under Channels.</span>
          </p>
          <div class="set-acts">
            <Button
              disabled={action.busy}
              onClick={() => {
                test(listed);
              }}
            >
              Send a test
            </Button>
            <Button
              disabled={action.busy}
              onClick={() => {
                turnOff(listed);
              }}
            >
              Turn off on this device
            </Button>
          </div>
        </div>
      )}
      <TestResult outcome={outcome} />
      <ErrorAlert message={action.error} />
    </Section>
  );
}
