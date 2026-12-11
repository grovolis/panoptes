import type { ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { clock, count } from "../format";
import { ErrorAlert, messageOf, State } from "../ui";
import { SETTINGS } from "./channels";
import { Scroll, Section } from "./parts";

const DELIVERIES = `${SETTINGS}/deliveries`;

export type Delivery = {
  id: number;
  created_ms: number;
  kind: "alert" | "digest" | "notice" | "test";
  title: string;
  channel: string | null;
  status: "pending" | "sending" | "sent" | "failed" | "logged";
  attempts: number;
  sent_ms: number | null;
  error: string | null;
};

const DELIVERY_KINDS: Record<Delivery["kind"], string> = {
  alert: "Alert",
  digest: "Digest",
  notice: "Notice",
  test: "Test",
};

function StatusWord(props: { delivery: Delivery }) {
  const { status, attempts } = props.delivery;
  if (status === "sent") return <State kind="ok">Sent</State>;
  if (status === "failed") return <State kind="needs">Failed</State>;
  if (status === "logged") return <State kind="quiet">Logged (dry run)</State>;
  if (status === "sending") return <State kind="quiet">Sending</State>;
  return attempts > 0 ? (
    <State kind="needs">Waiting to retry</State>
  ) : (
    <State kind="quiet">Waiting</State>
  );
}

export function Deliveries(props: {
  deliveries: Delivery[] | null;
  error: string | null;
  // Diagnostics names the panel for what it is about and says first how many failed.
  heading?: string;
  lead?: ComponentChildren;
}) {
  const { deliveries } = props;
  const heading = props.heading ?? "Recent deliveries";
  return (
    <Section title={heading}>
      {props.lead}
      {deliveries === null ? (
        <>
          {props.error === null && (
            <p role="status" class="set-note">
              Loading the deliveries.
            </p>
          )}
          <ErrorAlert message={props.error} />
        </>
      ) : deliveries.length === 0 ? (
        <p class="set-empty">Nothing has been sent yet.</p>
      ) : (
        <Scroll label={`${heading}, a table`}>
          <table class="set-table set-wide" aria-label={heading}>
            <thead>
              <tr>
                <th scope="col">When</th>
                <th scope="col">What</th>
                <th scope="col">Channel</th>
                <th scope="col">Status</th>
                <th scope="col" class="set-num">
                  Attempts
                </th>
              </tr>
            </thead>
            {deliveries.map((d) => (
              <tbody key={d.id}>
                <tr class={d.error === null ? undefined : "set-told"}>
                  <td>
                    <time dateTime={new Date(d.created_ms).toISOString()}>
                      {clock(d.created_ms)}
                    </time>
                  </td>
                  <td class="set-what">
                    {d.title}
                    <span>{DELIVERY_KINDS[d.kind]}</span>
                  </td>
                  <td>{d.channel ?? "A removed channel"}</td>
                  <td>
                    <StatusWord delivery={d} />
                  </td>
                  <td class="set-num">{count(d.attempts)}</td>
                </tr>
                {d.error !== null && (
                  <tr class="set-under">
                    <td colSpan={5}>
                      <p>{d.error}</p>
                    </td>
                  </tr>
                )}
              </tbody>
            ))}
          </table>
        </Scroll>
      )}
    </Section>
  );
}

export function useDeliveries() {
  // What this session last read, drawn while the page reads again.
  const [deliveries, setDeliveries] = useState<Delivery[] | null>(
    () => kept<{ deliveries: Delivery[] }>(DELIVERIES)?.deliveries ?? null,
  );
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);

  async function reload() {
    try {
      const found = await readKept<{ deliveries: Delivery[] }>(DELIVERIES);
      if (!live.current) return;
      setDeliveries(found.deliveries);
      setError(null);
    } catch (failed) {
      if (live.current) setError(messageOf(failed));
    }
  }

  useEffect(() => {
    live.current = true;
    void reload();
    return () => {
      live.current = false;
    };
  }, []);

  return { deliveries, error, reload };
}
