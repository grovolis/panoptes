import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { kept, readKept } from "../kept";
import { dateOf } from "../format";
import { Link } from "../router";
import { Button, ErrorAlert, messageOf, State, useTitle } from "../ui";
import { DIGESTS } from "./paths";
import { deliveredState } from "./states";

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

export function Delivered(props: { delivered: string }) {
  const [kind, word] = deliveredState(props.delivered);
  return <State kind={kind}>{word}</State>;
}

// The first page of digests, which a page opened again draws at once.
export { DIGESTS };

function useDigests() {
  const [had] = useState(() => kept<{ digests: DigestRow[] }>(DIGESTS));
  const [digests, setDigests] = useState<DigestRow[] | null>(
    had?.digests ?? null,
  );
  const [more, setMore] = useState((had?.digests.length ?? 0) >= PAGE);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);

  async function read(before: number | null) {
    const query = before === null ? "" : `?before_id=${String(before)}`;
    setBusy(true);
    try {
      const path = `${DIGESTS}${query}`;
      // Only the first page is kept: a later one is read on the owner's ask.
      const found =
        before === null
          ? await readKept<{ digests: DigestRow[] }>(path)
          : await api<{ digests: DigestRow[] }>("GET", path);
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
  useTitle("Digests");
  return (
    <div class="dg">
      <header class="dg-head">
        <div>
          <h1>Digests</h1>
          <p class="dg-lede">
            Each day's digest as it was made, the newest first.
          </p>
        </div>
        <p class="dg-tools">
          <Link class="dg-more" href="/">
            Back to Today
          </Link>
        </p>
      </header>
      {digests === null ? (
        error === null ? (
          <div class="panel dg-panel">
            <p role="status" class="dg-wait">
              Reading the digests.
            </p>
          </div>
        ) : (
          <div class="panel dg-panel dg-failed">
            <ErrorAlert message={error} />
            <Button
              onClick={() => {
                void read(null);
              }}
            >
              Try again
            </Button>
          </div>
        )
      ) : digests.length === 0 ? (
        <div class="panel dg-panel">
          <p class="dg-wait">No digest has been made yet.</p>
        </div>
      ) : (
        <div class="panel dg-list">
          <table class="dg-table dg-days">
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
                  <td>
                    <Link href={`/digests/${String(digest.id)}`}>
                      {dateOf(digest.period_end_ms)}
                    </Link>
                  </td>
                  <td>{KINDS[digest.kind] ?? digest.kind}</td>
                  <td>
                    <Delivered delivered={digest.delivered} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
          {(more || error !== null) && last !== undefined && (
            <div class="dg-foot">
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
        </div>
      )}
    </div>
  );
}
