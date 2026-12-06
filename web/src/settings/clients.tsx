import { useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, dateOf } from "../format";
import { Button, CopyButton, ErrorAlert, useAction } from "../ui";
import type { Via } from "./account";
import { ConfirmBox, RowButton } from "./channels";

export type Session = { via: Via; passkey: boolean };

// A connector a cloud assistant signs in through, or a client that registered
// itself; public, so its id is shown.
export type Connector = {
  client_id: string;
  name: string;
  redirect_uris: string[];
  created_ms: number;
  last_used_ms: number | null;
};

export function ConnectorRow(props: {
  client: Connector;
  onRemoved: () => Promise<void>;
  // A client that registered itself chose its own name, and has nothing to paste anywhere.
  registered?: boolean;
}) {
  const { client } = props;
  const registered = props.registered === true;
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const { busy, error, run } = useAction();

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function remove() {
    if (busy) return;
    void run(async () => {
      await api("DELETE", `/api/access/clients/${client.client_id}`);
      await props.onRemoved();
    });
  }

  return (
    <li class="channel">
      <div class="channel-head">
        <span class="channel-name">{client.name}</span>
      </div>
      <p class="channel-meta muted">
        {registered && <span>It named itself</span>}
        <span>
          Client ID <span class="mono client-id">{client.client_id}</span>
        </span>
        {client.redirect_uris.map((uri) => (
          <span key={uri}>
            Sends you back to <span class="mono client-id">{uri}</span>
          </span>
        ))}
        <span>Made {dateOf(client.created_ms)}</span>
        <span>
          {client.last_used_ms === null
            ? "Never used"
            : `Last used ${clock(client.last_used_ms)}`}
        </span>
      </p>
      <div class="actions">
        {!registered && (
          <CopyButton text={client.client_id} label="Copy client ID" />
        )}
        <RowButton
          label={`Remove ${client.name}`}
          expanded={open}
          buttonRef={trigger}
          onClick={() => {
            if (open) close();
            else setOpen(true);
          }}
        >
          Remove
        </RowButton>
      </div>
      {open && (
        <ConfirmBox title={`Remove ${client.name}?`} onCancel={close}>
          <p>
            Every assistant signed in through it is refused from its next call,
            and its client ID stops working.{" "}
            {registered
              ? "To connect again, it registers once more."
              : "Add a new connector to connect again."}
          </p>
          <ErrorAlert message={error} />
          <div class="actions">
            <Button primary disabled={busy} onClick={remove}>
              {registered ? "Remove client" : "Remove connector"}
            </Button>
            <Button onClick={close}>Cancel</Button>
          </div>
        </ConfirmBox>
      )}
    </li>
  );
}
