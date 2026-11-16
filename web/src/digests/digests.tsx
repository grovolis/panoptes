import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { dateOf } from "../format";
import { Link } from "../router";
import { Badge, Button, ErrorAlert, messageOf, PageHead, Panel } from "../ui";

export type DigestRow = {
  id: number;
  period_start_ms: number;
  period_end_ms: number;
  created_ms: number;
  kind: string;
  delivered: string;
};

// The hub's page size: a shorter page is the last.
const PAGE = 30;

export const KINDS: Record<string, string> = {
  summary: "Summary",
  list: "List",
  all_clear: "All clear",
};

const DELIVERED: Record<string, ["ok" | "att" | "neu", string]> = {
  sent: ["ok", "Sent"],
  failed: ["att", "Failed"],
  pending: ["neu", "Waiting"],
  logged: ["neu", "Logged (dry run)"],
  none: ["neu", "Not sent"],
};

export function DeliveredBadge(props: { delivered: string }) {
  const [tone, word] = DELIVERED[props.delivered] ?? ["neu", props.delivered];
  return <Badge tone={tone}>{word}</Badge>;
}

function useDigests() {
  const [digests, setDigests] = useState<DigestRow[] | null>(null);
  const [more, setMore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);

  async function read(before: number | null) {
    const query = before === null ? "" : `?before_id=${String(before)}`;
    setBusy(true);
    try {
      const found = await api<{ digests: DigestRow[] }>(
        "GET",
        `/api/digests${query}`,
      );
      if (!live.current) return;
      setDigests((had) => [
        ...(before === null ? [] : (had ?? [])),
        ...found.digests,
      ]);
      setMore(found.digests.length >= PAGE);
      setError(null);
    } catch (failed) {
      if (live.current) setError(messageOf(failed));
    } finally {
      if (live.current) setBusy(false);
    }
  }

  useEffect(() => {
    live.current = true;
    void read(null);
    return () => {
      live.current = false;
    };
  }, []);

  return { digests, more, error, busy, read };
}

export function Digests() {
  const { digests, more, error, busy, read } = useDigests();
  const last = digests?.at(-1);
  return (
    <>
      <PageHead title="Digests" />
      {digests === null ? (
        <Panel title="Past digests">
          <div class="body">
            {error === null && (
              <p role="status" class="muted">
                Reading the digests.
              </p>
            )}
            <ErrorAlert message={error} />
            {error !== null && (
              <div class="actions">
                <Button
                  onClick={() => {
                    void read(null);
                  }}
                >
                  Try again
                </Button>
              </div>
            )}
          </div>
        </Panel>
      ) : digests.length === 0 ? (
        <Panel title="Past digests">
          <p class="empty">No digest has been made yet.</p>
        </Panel>
      ) : (
        <Panel title="Past digests">
          <table class="digests stack-sm">
            <thead>
              <tr>
                <th scope="col">Period ending</th>
                <th scope="col">Kind</th>
                <th scope="col">Delivered</th>
              </tr>
            </thead>
            <tbody>
              {digests.map((digest) => (
                <tr key={digest.id}>
                  <td class="kind">
                    <Link href={`/digests/${String(digest.id)}`}>
                      {dateOf(digest.period_end_ms)}
                    </Link>
                  </td>
                  <td data-label="Kind">{KINDS[digest.kind] ?? digest.kind}</td>
                  <td>
                    <DeliveredBadge delivered={digest.delivered} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {(more || error !== null) && last !== undefined && (
            <div class="panel-foot">
              <ErrorAlert message={error} />
              {more && (
                <Button
                  disabled={busy}
                  onClick={() => {
                    void read(last.id);
                  }}
                >
                  Load older
                </Button>
              )}
            </div>
          )}
        </Panel>
      )}
    </>
  );
}
