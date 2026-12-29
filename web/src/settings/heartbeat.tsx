import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { kept, readKept } from "../kept";
import { readWithin } from "../limit";
import { clock } from "../format";
import { SaveBar } from "../save-bar";
import { Button, ErrorAlert, State, useAction } from "../ui";
import { ConfirmBox, SecretField, take } from "./channels";
import { useTurn } from "../unsaved";
import { changeInTime } from "./change";
import { Section, Waiting, useRead } from "./parts";
import { HEARTBEAT } from "./paths";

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

function Outcome(props: { ok: boolean | null; problem: string | null }) {
  return props.ok === true ? (
    <State kind="ok">Answered</State>
  ) : (
    <State kind="needs">{props.problem ?? "Did not answer"}</State>
  );
}

function LastPing(props: { body: HeartbeatBody }) {
  const { last_ms: last, ok, problem } = props.body;
  return (
    <div class="set-stack">
      <h3>Last ping</h3>
      {last === null ? (
        <p class="set-words">No ping has been sent yet.</p>
      ) : (
        <p class="set-ping">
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
  const inTurn = useTurn();

  function remove() {
    void run(async () => {
      await inTurn(() => changeInTime("DELETE", HEARTBEAT));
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
        props.onChanged(await readKept<HeartbeatBody>(HEARTBEAT));
      } catch {
        // The answer above stands, but the last ping shown is out of date.
        setError("The last ping could not be read again.");
      }
    });
  }

  return (
    <Section title="Address">
      <div class="set-stack">
        <div class="set-secret">
          <p>
            <b>Address set</b>
            <span>It is sealed on the hub and never shown again.</span>
          </p>
          {!confirming && (
            <div class="set-acts">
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
            <div class="set-acts">
              <Button disabled={busy} onClick={remove}>
                Remove
              </Button>
              <Button
                onClick={() => {
                  setConfirming(false);
                }}
              >
                Cancel
              </Button>
            </div>
          </ConfirmBox>
        )}
        <div class="set-acts">
          <Button disabled={busy} onClick={test}>
            Send a test ping
          </Button>
          {/* Mounted empty, so that a screen reader announces what fills it. */}
          <p role="status" aria-live="polite" class="set-ping">
            {tested !== null && (
              <Outcome ok={tested.ok} problem={tested.problem} />
            )}
          </p>
        </div>
        <ErrorAlert message={error} />
        <LastPing body={props.body} />
      </div>
    </Section>
  );
}

// The field is emptied as it is sent, so there is nothing left to try again.
const TYPE_AGAIN =
  "The hub did not answer, so the address may not be saved. Type it again.";

function AddressForm(props: {
  replacing: boolean;
  onTyped: () => void;
  onCancel: () => void;
  onSaved: (body: HeartbeatBody) => void;
}) {
  const field = useRef<HTMLInputElement>(null);
  // The field itself, which still holds the address when the page is left
  // before its turn to be saved comes.
  const held = useRef<HTMLInputElement | null>(null);
  const [typed, setTyped] = useState(false);
  const { busy, error, setError, run } = useAction();

  // An address stored where there was none is the one that had no answer.
  useEffect(() => {
    if (props.replacing && error === TYPE_AGAIN && !typed) props.onCancel();
  }, [props.replacing]);

  async function save() {
    if (busy) return;
    // Out of the field before the request goes, whatever comes back.
    const url = take(held);
    setTyped(false);
    await run(async () => {
      const body = await changeInTime<HeartbeatBody>(
        "PUT",
        HEARTBEAT,
        { url },
        TYPE_AGAIN,
      );
      props.onSaved(body);
    });
  }

  return (
    <Section title="Address">
      <form class="set-form" noValidate>
        <SecretField
          label="Heartbeat address"
          inputRef={field}
          hint="The address your monitor gave you, starting with http:// or https://."
          onEdit={() => {
            setError(null);
            held.current = field.current;
            setTyped((field.current?.value ?? "") !== "");
            props.onTyped();
          }}
        />
        <ErrorAlert message={error} />
        <SaveBar
          changed={typed}
          busy={busy}
          saved={false}
          onSave={save}
          onDiscard={() => {
            take(field);
            setTyped(false);
            setError(null);
          }}
        />
        {props.replacing && (
          <div class="set-acts">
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
      </form>
    </Section>
  );
}

export function HeartbeatPage() {
  const [body, setBody] = useState<HeartbeatBody | null>(null);
  const [replacing, setReplacing] = useState(false);
  const first = useRead(
    (signal) => readWithin<HeartbeatBody>(HEARTBEAT, signal),
    setBody,
    () => kept<HeartbeatBody>(HEARTBEAT),
  );

  function changed(next: HeartbeatBody | null) {
    setReplacing(false);
    // Removing the address leaves nothing to ping, so nothing to report on.
    setBody(next ?? NONE);
  }

  return (
    <>
      <Section title="What it is">
        <div class="set-stack">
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
      </Section>
      {body === null ? (
        <Section title="Address">
          <Waiting
            words="Loading the heartbeat."
            error={first.error}
            onRetry={first.again}
          />
        </Section>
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
          // An address stored meanwhile does not take away the one typed.
          onTyped={() => {
            setReplacing(true);
          }}
          onCancel={() => {
            setReplacing(false);
          }}
          onSaved={changed}
        />
      )}
    </>
  );
}
