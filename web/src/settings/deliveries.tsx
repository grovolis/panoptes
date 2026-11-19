import type { ComponentChildren } from "preact";
import { useEffect, useId, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock, count } from "../format";
import { ErrorAlert, messageOf, State } from "../ui";
import { SETTINGS } from "./channels";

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
  if (status === "sent") return <State mark="done">Sent</State>;
  if (status === "failed") return <State mark="new">Failed</State>;
  if (status === "logged") return <State mark="quiet">Logged (dry run)</State>;
  if (status === "sending") return <State mark="quiet">Sending</State>;
  return attempts > 0 ? (
    <State mark="new">Waiting to retry</State>
  ) : (
    <State mark="quiet">Waiting</State>
  );
}

export function Deliveries(props: {
  deliveries: Delivery[] | null;
  error: string | null;
  // Diagnostics names the panel for what it is about and says first how many failed.
  heading?: string;
  lead?: ComponentChildren;
}) {
  const heading = useId();
  const { deliveries } = props;
  return (
    <section class="panel surface" aria-labelledby={heading}>
      <header>
        <h2 id={heading}>{props.heading ?? "Recent deliveries"}</h2>
      </header>
      {props.lead}
      {deliveries === null ? (
        <div class="body">
          {props.error === null && (
            <p role="status" class="muted">
              Loading the deliveries.
            </p>
          )}
          <ErrorAlert message={props.error} />
        </div>
      ) : deliveries.length === 0 ? (
        <p class="empty">Nothing has been sent yet.</p>
      ) : (
        <table class="runs deliveries stack-sm" aria-labelledby={heading}>
          <thead>
            <tr>
              <th scope="col">When</th>
              <th scope="col">What</th>
              <th scope="col">Channel</th>
              <th scope="col">Status</th>
              <th scope="col" class="num">
                Attempts
              </th>
            </tr>
          </thead>
          {deliveries.map((d) => (
            <tbody key={d.id}>
              <tr class={d.error === null ? undefined : "has-errors"}>
                <td class="kind">
                  <time dateTime={new Date(d.created_ms).toISOString()}>
                    {clock(d.created_ms)}
                  </time>
                </td>
                <td class="what">
                  {d.title}
                  <span class="sub">{DELIVERY_KINDS[d.kind]}</span>
                </td>
                <td data-label="Channel">{d.channel ?? "A removed channel"}</td>
                <td>
                  <StatusWord delivery={d} />
                </td>
                <td class="num" data-label="Attempts">
                  {count(d.attempts)}
                </td>
              </tr>
              {d.error !== null && (
                <tr class="run-errors">
                  <td colSpan={5}>
                    <p class="muted">{d.error}</p>
                  </td>
                </tr>
              )}
            </tbody>
          ))}
        </table>
      )}
    </section>
  );
}

export function useDeliveries() {
  const [deliveries, setDeliveries] = useState<Delivery[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const live = useRef(true);

  async function reload() {
    try {
      const found = await api<{ deliveries: Delivery[] }>("GET", DELIVERIES);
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
