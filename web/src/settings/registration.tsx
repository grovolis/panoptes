import type { Ref, RefObject } from "preact";
import { useRef, useState } from "preact/hooks";

import { api } from "../api";
import { Button, ErrorAlert, useAction } from "../ui";
import { ConfirmBox, RowButton } from "./channels";
import { type Connector, ConnectorRow, type Session } from "./clients";
import { useConfirmation } from "./factor";
import { Section } from "./parts";

export function Registration(props: {
  session: Session;
  on: boolean;
  clients: Connector[];
  onSwitched: (on: boolean) => void;
  onRemoved: () => Promise<void>;
  listPlace: RefObject<HTMLElement | null>;
}) {
  const [open, setOpen] = useState(false);
  const trigger = useRef<HTMLButtonElement>(null);
  const confirmation = useConfirmation(props.session);
  const { busy, error, run } = useAction();
  const next = !props.on;

  function close() {
    setOpen(false);
    trigger.current?.focus();
  }

  function submit(event: Event) {
    event.preventDefault();
    if (busy) return;
    void run(async () => {
      const confirmed = await confirmation.confirmed();
      if (confirmed === null) return;
      const answer = await api<{ registration: boolean }>(
        "POST",
        "/api/access/registration",
        { on: next, ...confirmed },
      );
      props.onSwitched(answer.registration);
      close();
    });
  }

  return (
    <Section title="Registration">
      <div class="set-stack">
        <p class="set-words">
          Lets a program Panoptes does not know register itself as a client, for
          an assistant that cannot use a connector or a token. While it is on,
          any program that can reach either port where OAuth is offered can
          register, the public port above all, up to 20 at a time; none can
          reach the hub until you allow it on the page it sends you to. Turn it
          on to connect such an assistant, then off again.
        </p>
        <p>{props.on ? "Registration is on." : "Registration is off."}</p>
        {props.clients.length === 0 ? (
          <p
            class="set-words"
            tabIndex={-1}
            ref={props.listPlace as Ref<HTMLParagraphElement>}
          >
            No client has registered itself.
          </p>
        ) : (
          <ul
            class="set-rows"
            aria-label="Registered clients"
            tabIndex={-1}
            ref={props.listPlace as Ref<HTMLUListElement>}
          >
            {props.clients.map((client) => (
              <ConnectorRow
                key={client.client_id}
                client={client}
                registered
                onRemoved={props.onRemoved}
              />
            ))}
          </ul>
        )}
        <div class="set-acts">
          <RowButton
            label={next ? "Turn registration on" : "Turn registration off"}
            expanded={open}
            buttonRef={trigger}
            onClick={() => {
              if (open) close();
              else setOpen(true);
            }}
          >
            {next ? "Turn registration on" : "Turn registration off"}
          </RowButton>
        </div>
        {open && (
          <ConfirmBox
            title={next ? "Turn registration on?" : "Turn registration off?"}
            onCancel={close}
          >
            <form class="set-stack" onSubmit={submit}>
              <p>
                {next
                  ? "Programs may then register themselves until you turn it off. Unused registrations go after a day."
                  : "This ends nothing you allowed. No program can register, and no registered client can be allowed again, until you turn it back on."}
              </p>
              {confirmation.fields(next ? "Turn on" : "Turn off")}
              <ErrorAlert message={error} />
              <div class="set-acts">
                <Button type="submit" primary disabled={busy}>
                  {next ? "Turn on" : "Turn off"}
                </Button>
                <Button onClick={close}>Cancel</Button>
              </div>
            </form>
          </ConfirmBox>
        )}
      </div>
    </Section>
  );
}
