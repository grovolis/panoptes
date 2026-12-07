import type { RefObject } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { get, passkeysWork } from "../auth/webauthn";
import type { Via } from "./account";
import { Button } from "../ui";
import { SecretField, take } from "./channels";

export const CODE_LABEL = "Code from your authenticator or a recovery code";

type Started = { challenge_id: string; options: unknown };

// What a session the proxy opened gives in place of the password: a code, or a
// passkey's answer, which the hub spends once.
export type Factor =
  { code: string } | { passkey: { challenge_id: string; credential: unknown } };

// The code is emptied from its field as it is read. A cancelled ceremony is the
// owner's own choice, so it gives null and nothing is said.
export async function takeFactor(
  code: RefObject<HTMLInputElement | null>,
  withPasskey: boolean,
  except?: number,
): Promise<Factor | null> {
  if (!withPasskey) return { code: take(code) };
  const started = await api<Started>("POST", "/api/auth/passkey/options", {
    purpose: "confirm",
    ...(except === undefined ? {} : { except }),
  });
  const credential = await get(started.options);
  if (credential === null) return null;
  return { passkey: { challenge_id: started.challenge_id, credential } };
}

export function FactorField(props: {
  inputRef: RefObject<HTMLInputElement | null>;
  withPasskey: boolean;
  // A passkey made at this address that the browser can use.
  canPasskey: boolean;
  // The button that runs the form, named in the sentence about the device.
  action: string;
  onSwitch: () => void;
}) {
  const back = useRef(false);
  // Typing carries on in the field that has just appeared.
  useEffect(() => {
    if (!props.withPasskey && back.current) {
      back.current = false;
      props.inputRef.current?.focus();
    }
  }, [props.withPasskey]);

  return (
    <div class="set-stack">
      {props.withPasskey ? (
        <p class="set-note">
          Your device asks for your passkey when you press {props.action}.
        </p>
      ) : (
        <SecretField label={CODE_LABEL} inputRef={props.inputRef} />
      )}
      {(props.canPasskey || props.withPasskey) && (
        <div class="set-acts">
          <Button
            onClick={() => {
              back.current = props.withPasskey;
              props.onSwitch();
            }}
          >
            {props.withPasskey ? "Use a code instead" : "Use a passkey instead"}
          </Button>
        </div>
      )}
    </div>
  );
}

// What confirms the owner: the password, or on a session the proxy opened a
// code or a passkey, read from its field as the request goes.
export function useConfirmation(session: { via: Via; passkey: boolean }) {
  const proxy = session.via === "proxy";
  const password = useRef<HTMLInputElement>(null);
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);

  async function confirmed(): Promise<object | null> {
    if (proxy) return takeFactor(code, withPasskey);
    return { password: take(password) };
  }

  // Called, not mounted as a component of its own, so that a render keeps the
  // fields and what is typed in them.
  function fields(action: string) {
    return proxy ? (
      <FactorField
        inputRef={code}
        withPasskey={withPasskey}
        canPasskey={session.passkey && passkeysWork()}
        action={action}
        onSwitch={() => {
          setWithPasskey(!withPasskey);
        }}
      />
    ) : (
      <SecretField
        label="Password"
        inputRef={password}
        autocomplete="current-password"
      />
    );
  }

  return { confirmed, fields };
}
