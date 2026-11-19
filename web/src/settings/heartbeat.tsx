import { useEffect, useRef, useState } from "preact/hooks";
import type { FormEvent } from "preact/compat";

import { api } from "../api";
import { clock } from "../format";
import { Link } from "../router";
import {
  Button,
  ErrorAlert,
  messageOf,
  Panel,
  SaveBar,
  State,
  useAction,
} from "../ui";
import { ConfirmBox, SecretField, take } from "./channels";

type HeartbeatBody = {
  url_set: boolean;
  last_ms: number | null;
  ok: boolean | null;
  // The hub's fixed sentence for why the last ping failed.
  problem: string | null;
  failing_since_ms: number | null;
};

type TestAnswer = { ok: boolean; problem: string | null };

export type DashboardHeartbeat = {
  configured: boolean;
  last_ms: number | null;
  ok: boolean | null;
  failing_since_ms: number | null;
};

const NONE: HeartbeatBody = {
  url_set: false,
  last_ms: null,
  ok: null,
  problem: null,
  failing_since_ms: null,
};

export const HEARTBEAT_PATH = "/settings/heartbeat";

// Rendered only while the heartbeat fails: a monitor that is told nothing
// reports the hub as down, which the owner should hear from here first.
export function HeartbeatLine(props: {
  heartbeat: DashboardHeartbeat;
  now?: number;
}) {
  const { heartbeat } = props;
  if (!heartbeat.configured || heartbeat.ok !== false) return null;
  const since = heartbeat.failing_since_ms;
  const now = props.now ?? Date.now();
  return (
    <p class="stale">
      <State mark="new">Heartbeat failing</State>
      <span>
        {since === null
          ? "The heartbeat to your outside monitor has failed."
          : `The heartbeat to your outside monitor has failed since ${clock(since, now)}.`}{" "}
        <Link href={HEARTBEAT_PATH}>Heartbeat settings</Link>
      </span>
    </p>
  );
}

function Outcome(props: { ok: boolean | null; problem: string | null }) {
  return props.ok === true ? (
    <State mark="done">Answered</State>
  ) : (
    <State mark="new">{props.problem ?? "Did not answer"}</State>
  );
}

function LastPing(props: { body: HeartbeatBody }) {
  const { last_ms: last, ok, problem } = props.body;
  return (
    <div class="stack">
      <h3>Last ping</h3>
      {last === null ? (
        <p class="muted">No ping has been sent yet.</p>
      ) : (
        <p class="heartbeat-last">
          <time dateTime={new Date(last).toISOString()}>{clock(last)}</time>
          <Outcome ok={ok} problem={problem} />
        </p>
      )}
    </div>
  );
}

function Stored(props: {
  body: HeartbeatBody;
  onReplace: () => void;
  onChanged: (body: HeartbeatBody | null) => void;
}) {
  const [confirming, setConfirming] = useState(false);
  const [tested, setTested] = useState<TestAnswer | null>(null);
  const { busy, error, setError, run } = useAction();

  function remove() {
    void run(async () => {
      await api("DELETE", "/api/settings/heartbeat");
      props.onChanged(null);
    });
  }

  function test() {
    if (busy) return;
    setTested(null);
    void run(async () => {
      setTested(await api<TestAnswer>("POST", "/api/settings/heartbeat/test"));
      // The test is recorded as the last ping, so read it back.
      try {
        props.onChanged(
          await api<HeartbeatBody>("GET", "/api/settings/heartbeat"),
        );
      } catch {
        // The answer above stands, but the last ping shown is out of date.
        setError("The last ping could not be read again.");
      }
    });
  }

  return (
    <Panel title="Address">
      <div class="body stack">
        <div class="secret-row">
          <p>
            <b>Address set</b>
            <span>It is sealed on the hub and never shown again.</span>
          </p>
          {!confirming && (
            <div class="actions">
              <Button
                onClick={() => {
                  setError(null);
                  props.onReplace();
                }}
              >
                Replace address
              </Button>
              <Button
                onClick={() => {
                  setError(null);
                  setConfirming(true);
                }}
              >
                Remove address
              </Button>
            </div>
          )}
        </div>
        {confirming && (
          <ConfirmBox
            title="Remove the address?"
            onCancel={() => {
              setConfirming(false);
            }}
          >
            <p>
              Panoptes stops sending the heartbeat, and your monitor will report
              the hub as down.
            </p>
            <div class="actions">
              <Button disabled={busy} onClick={remove}>
                Remove
              </Button>
              <Button
                onClick={() => {
                  setConfirming(false);
                }}
              >
                Keep
              </Button>
            </div>
          </ConfirmBox>
        )}
        <div class="actions">
          <Button disabled={busy} onClick={test}>
            Send a test ping
          </Button>
          {/* Mounted empty, so that a screen reader announces what fills it. */}
          <p role="status" aria-live="polite" class="heartbeat-test">
            {tested !== null && (
              <Outcome ok={tested.ok} problem={tested.problem} />
            )}
          </p>
        </div>
        <ErrorAlert message={error} />
        <LastPing body={props.body} />
      </div>
    </Panel>
  );
}

function AddressForm(props: {
  replacing: boolean;
  onCancel: () => void;
  onSaved: (body: HeartbeatBody) => void;
}) {
  const field = useRef<HTMLInputElement>(null);
  const [typed, setTyped] = useState(false);
  const { busy, error, setError, run } = useAction();

  function submit(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    // Out of the field before the request goes, whatever comes back.
    const url = take(field);
    setTyped(false);
    void run(async () => {
      const body = await api<HeartbeatBody>("PUT", "/api/settings/heartbeat", {
        url,
      });
      props.onSaved(body);
    });
  }

  return (
    <form class="stack" onSubmit={submit} noValidate>
      <Panel title="Address">
        <div class="body stack">
          <SecretField
            label="Heartbeat address"
            inputRef={field}
            hint="The address your monitor gave you, starting with http:// or https://."
            onEdit={() => {
              setError(null);
              setTyped((field.current?.value ?? "") !== "");
            }}
          />
          <ErrorAlert message={error} />
          <SaveBar
            changed={typed}
            busy={busy}
            saved={false}
            label="Save address"
          />
          {props.replacing && (
            <div class="actions">
              <Button
                onClick={() => {
                  take(field);
                  props.onCancel();
                }}
              >
                Keep the current address
              </Button>
            </div>
          )}
        </div>
      </Panel>
    </form>
  );
}

export function HeartbeatPage() {
  const [body, setBody] = useState<HeartbeatBody | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [replacing, setReplacing] = useState(false);

  useEffect(() => {
    api<HeartbeatBody>("GET", "/api/settings/heartbeat").then(
      setBody,
      (failed: unknown) => {
        setLoadError(messageOf(failed));
      },
    );
  }, []);

  function changed(next: HeartbeatBody | null) {
    setReplacing(false);
    // Removing the address leaves nothing to ping, so nothing to report on.
    setBody(next ?? NONE);
  }

  return (
    <div class="stack">
      <Panel title="What it is">
        <div class="body stack">
          <p>
            After every pass Panoptes sends one request to this address, with
            nothing about your setup in it. If the requests stop, your monitor
            tells you.
          </p>
          <p>
            The address may hold a secret, so it is sealed on the hub and is
            never shown again. A redirect is not followed: give Panoptes the
            address your monitor redirects to.
          </p>
        </div>
      </Panel>
      {body === null ? (
        <Panel title="Address">
          <div class="body">
            {loadError === null && (
              <p role="status" class="muted">
                Loading the heartbeat.
              </p>
            )}
            <ErrorAlert message={loadError} />
          </div>
        </Panel>
      ) : body.url_set && !replacing ? (
        <Stored
          body={body}
          onReplace={() => {
            setReplacing(true);
          }}
          onChanged={changed}
        />
      ) : (
        <AddressForm
          replacing={body.url_set}
          onCancel={() => {
            setReplacing(false);
          }}
          onSaved={changed}
        />
      )}
    </div>
  );
}
