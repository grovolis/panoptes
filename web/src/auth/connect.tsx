import { useEffect, useId, useState } from "preact/hooks";

import { api, ApiError } from "../api";
import { Gate, GateNote } from "../brand";
import type { Via } from "../settings/account";
import { useConfirmation } from "../settings/factor";
import { Button, SelectField, useAction } from "../ui";

type Scope = "read" | "logs" | "act" | "owner";
type Privacy = "standard" | "strict";

type Asked = {
  // Sent back with the answer, so that it is for this request and no other.
  id: string;
  client: {
    name: string;
    client_id: string;
    kind: "document" | "connector" | "registered";
  };
  redirect_uri: string;
  resource: string;
  scopes: Scope[];
  // The hub's own level, offered first.
  privacy: Privacy;
  expires_ms: number;
};

const KIND_WORDS: Record<Asked["client"]["kind"], string> = {
  document: "A program Panoptes knows by the address of its published details",
  connector: "A connector you made in Settings, Access",
  registered: "A client that registered itself with this hub",
};

// Where the browser goes once the owner has answered: the client's own
// callback, which the hub chose from the ones it allows. Held here so that a
// test can see the address without the page leaving.
export const away = {
  go(url: string) {
    window.location.assign(url);
  },
};

type Answered = { redirect: string };

export function Connect(props: { session: { via: Via; passkey: boolean } }) {
  const [asked, setAsked] = useState<Asked | null | "gone" | "unreadable">(
    null,
  );
  const [logs, setLogs] = useState(false);
  const [act, setAct] = useState(false);
  const [owner, setOwner] = useState(false);
  const [privacy, setPrivacy] = useState<Privacy>("standard");
  const confirmation = useConfirmation(props.session);
  const { busy, error, run } = useAction();
  const heading = useId();
  const hint = useId();

  useEffect(() => {
    api<Asked>("GET", "/api/oauth/consent").then(
      (found) => {
        setAsked(found);
        setPrivacy(found.privacy);
      },
      (refused: unknown) => {
        setAsked(
          refused instanceof ApiError && refused.status === 404
            ? "gone"
            : "unreadable",
        );
      },
    );
  }, []);

  function answer(allow: boolean) {
    if (busy || asked === null || typeof asked === "string") return;
    void run(async () => {
      let body: object = { id: asked.id, allow: false };
      if (allow) {
        const confirmed = await confirmation.confirmed();
        // A cancelled passkey is the owner's own choice, so nothing is said.
        if (confirmed === null) return;
        body = {
          id: asked.id,
          allow: true,
          scopes: [
            ...(logs ? ["logs"] : []),
            ...(act ? ["act"] : []),
            ...(owner ? ["owner"] : []),
          ],
          privacy,
          ...confirmed,
        };
      }
      const answered = await api<Answered>("POST", "/api/oauth/consent", body);
      away.go(answered.redirect);
    });
  }

  if (asked === null) {
    return (
      <Gate title="Connect an assistant" wide>
        <div class="gate-part">
          <p role="status" class="gate-wait">
            Reading the request.
          </p>
        </div>
      </Gate>
    );
  }
  if (typeof asked === "string") {
    return (
      <Gate title="Connect an assistant" wide>
        <div class="gate-part">
          <h1>Connect an assistant</h1>
          <GateNote
            message={
              asked === "gone"
                ? "There is no request to connect waiting in this browser. It was answered, ran out after ten minutes, or its client was removed. Start again from the assistant."
                : "The hub could not read the request. Try again shortly."
            }
            role="status"
          />
        </div>
      </Gate>
    );
  }

  const offered = new Set(asked.scopes);
  return (
    <Gate title="Connect an assistant" wide>
      <form
        aria-labelledby={heading}
        onSubmit={(event) => {
          event.preventDefault();
          answer(true);
        }}
      >
        <h1 id={heading}>Connect an assistant</h1>
        <p class="gate-lede">
          A program calling itself <strong>{asked.client.name}</strong> asks to
          reach this hub. It chose that name itself, so check the details below.
        </p>
        {asked.scopes.includes("owner") && (
          // A scheme like the app's callback is not exclusive: a program on
          // this device could register it and ask under the app's client ID.
          <p class="gate-warn" role="note">
            Tick Owner only if you started this sign-in from the Panoptes app on
            your phone, just now. Another program could call itself the Panoptes
            app.
          </p>
        )}
        {asked.client.kind === "registered" && (
          // Any program that reached the hub while registration was on could
          // be behind this, whatever name it chose.
          <p class="gate-warn" role="note">
            Anyone who can reach this hub could have registered this. Allow it
            only if you started this sign-in yourself, just now.
          </p>
        )}
        <dl class="gate-facts">
          <dt>Client ID</dt>
          <dd class="gate-word">{asked.client.client_id}</dd>
          <dt>Known as</dt>
          <dd>{KIND_WORDS[asked.client.kind]}</dd>
          <dt>Sends you back to</dt>
          <dd class="gate-word">{asked.redirect_uri}</dd>
          <dt>For</dt>
          <dd class="gate-word">{asked.resource}</dd>
        </dl>
        <fieldset class="gate-set">
          <legend>What it may do</legend>
          <label class="gate-check">
            <input
              type="checkbox"
              checked
              disabled
              aria-describedby={`${hint}-read`}
            />
            Read
          </label>
          <p id={`${hint}-read`} class="hint">
            What needs attention, issues, stories, digests and the doctor's
            checks. Every assistant may.
          </p>
          {offered.has("logs") && (
            <>
              <label class="gate-check">
                <input
                  type="checkbox"
                  checked={logs}
                  aria-describedby={`${hint}-logs`}
                  onChange={(event) => {
                    setLogs(event.currentTarget.checked);
                  }}
                />
                Logs
              </label>
              <p id={`${hint}-logs`} class="hint">
                Recent log lines and an issue's stored samples, redacted. Text
                in logs can try to steer an assistant, so allow this only for
                one you watch.
              </p>
            </>
          )}
          {offered.has("act") && (
            <>
              <label class="gate-check">
                <input
                  type="checkbox"
                  checked={act}
                  aria-describedby={`${hint}-act`}
                  onChange={(event) => {
                    setAct(event.currentTarget.checked);
                  }}
                />
                Act
              </label>
              <p id={`${hint}-act`} class="hint">
                Notes and acknowledgements in an issue's history, a pass asked
                for now, proposals you decide in Tuning and, with Logs, an
                assessment previewed at the model's cost. None of these can keep
                an alert from being sent.
              </p>
            </>
          )}
          {offered.has("owner") && (
            <>
              <label class="gate-check">
                <input
                  type="checkbox"
                  checked={owner}
                  aria-describedby={`${hint}-owner`}
                  onChange={(event) => {
                    setOwner(event.currentTarget.checked);
                  }}
                />
                Owner
              </label>
              <p id={`${hint}-owner`} class="hint">
                What you do in the web app: settle, mute and ignore issues, and
                decide what Tuning holds. Not settings, sources, notification
                channels or sign-in. The hub gives this only to the Panoptes
                app.
              </p>
            </>
          )}
        </fieldset>
        {!owner && (
          <SelectField
            label="Privacy"
            value={privacy}
            options={[
              ["standard", "Standard"],
              ["strict", "Strict"],
            ]}
            onChange={(value) => {
              setPrivacy(value === "strict" ? "strict" : "standard");
            }}
            hint={`The stricter of this and the hub's own level applies. The hub's is ${asked.privacy === "strict" ? "Strict" : "Standard"}.`}
          />
        )}
        {confirmation.fields("Allow")}
        <GateNote message={error} />
        <div class="gate-acts">
          <Button type="submit" primary disabled={busy}>
            Allow
          </Button>
          <Button
            disabled={busy}
            onClick={() => {
              answer(false);
            }}
          >
            Deny
          </Button>
        </div>
      </form>
    </Gate>
  );
}
