import { useRef, useState } from "preact/hooks";

import { apiFile } from "../api";
import { passkeysWork } from "../auth/webauthn";
import { Button, ErrorAlert, useAction } from "../ui";
import type { Via } from "./account";
import { FactorField, takeFactor } from "./factor";
import { Section } from "./parts";

const FALLBACK_NAME = "panoptes-config.yaml";

// The browser keeps the file where the owner's downloads go; nothing of it is
// held on the page afterwards.
function save(blob: Blob, name: string) {
  const href = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = href;
  link.download = name;
  link.click();
  // After the click's task, since WebKit has cancelled a download revoked within it.
  setTimeout(() => {
    URL.revokeObjectURL(href);
  }, 0);
}

export function RebuildPage(props: { via: Via; passkey: boolean }) {
  // A session the proxy opened may not know the password, and the file names
  // the owner's hosts, so it confirms with a code or a passkey first.
  const proxy = props.via === "proxy";
  const code = useRef<HTMLInputElement>(null);
  const [withPasskey, setWithPasskey] = useState(false);
  const [saved, setSaved] = useState<string | null>(null);
  const { busy, error, run } = useAction();

  function submit(event: Event) {
    event.preventDefault();
    setSaved(null);
    void run(async () => {
      let confirmed: object | undefined;
      if (proxy) {
        const factor = await takeFactor(code, withPasskey);
        if (factor === null) return;
        confirmed = factor;
      }
      const file = await apiFile("POST", "/api/settings/export", confirmed);
      const name = file.filename ?? FALLBACK_NAME;
      save(file.blob, name);
      setSaved(name);
    });
  }

  return (
    <Section title="Export the configuration">
      <form class="set-form" onSubmit={submit}>
        <p>
          The file holds your settings, hosts, channels, pins and ignore rules.
          It holds no password, key, token or channel address, and none of the
          history: issues, logs, digests and spending stay here.
        </p>
        {proxy && (
          <FactorField
            inputRef={code}
            withPasskey={withPasskey}
            canPasskey={props.passkey && passkeysWork()}
            action="Export"
            onSwitch={() => {
              setWithPasskey(!withPasskey);
            }}
          />
        )}
        <ErrorAlert message={error} />
        {saved !== null && (
          <p role="status" class="set-said">
            {`Saved as ${saved}.`}
          </p>
        )}
        <div class="set-acts">
          <Button type="submit" primary disabled={busy}>
            Export
          </Button>
        </div>
      </form>
    </Section>
  );
}
