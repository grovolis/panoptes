import { useEffect, useRef, useState } from "preact/hooks";

import { api } from "../api";
import { clock } from "../format";
import { useToast } from "../toast";
import { SelectField } from "../fields";
import { Button, Chip, ErrorAlert, messageOf } from "../ui";
import {
  Act,
  Empty,
  Failed,
  originWords,
  Head,
  Panel,
  Reading,
  Table,
} from "./parts";
import { useRead } from "./read";

type Host = { id: number; name: string };

type Dependency = {
  id: number;
  host: Host;
  on: Host;
  origin: "owner" | "suggestion";
  created_ms: number;
};

type Listing = { dependencies: Dependency[]; hosts: Host[] };

const INTRO =
  "Hosts that rely on another, such as a media server on the storage it reads from. Problems on both that begin within minutes of each other are told as one story, with the host relied on as where to look first, even when neither's logs name the other. Nothing here quietens an alert.";

function AddForm(props: {
  hosts: Host[];
  busy: boolean;
  onAdded: () => void;
  onCancel: () => void;
}) {
  const first = props.hosts[0]?.id ?? 0;
  const second = props.hosts[1]?.id ?? first;
  const [host, setHost] = useState(String(first));
  const [on, setOn] = useState(String(second));
  const [error, setError] = useState<string | null>(null);
  const [working, setWorking] = useState(false);
  const toast = useToast();
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  const options: [string, string][] = props.hosts.map((h) => [
    String(h.id),
    h.name,
  ]);

  async function add() {
    if (working || props.busy) return;
    setWorking(true);
    setError(null);
    try {
      await api("POST", "/api/dependencies", {
        source_id: Number(host),
        on_source_id: Number(on),
      });
      if (!live.current) return;
      toast("Dependency added.");
      props.onAdded();
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
    } finally {
      if (live.current) setWorking(false);
    }
  }

  return (
    <form
      class="inset tu-form"
      aria-label="Add a dependency"
      onSubmit={(event) => {
        event.preventDefault();
        void add();
      }}
      onKeyDown={(event) => {
        if (event.key !== "Escape") return;
        event.preventDefault();
        props.onCancel();
      }}
    >
      <SelectField
        label="This host"
        value={host}
        options={options}
        onChange={setHost}
      />
      <SelectField
        label="Depends on"
        value={on}
        options={options}
        onChange={setOn}
      />
      <ErrorAlert message={error} />
      <div class="tu-acts">
        <Button
          type="submit"
          primary
          disabled={working || props.busy || host === on}
        >
          Add the dependency
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

export function Dependencies(props: { onChanged?: () => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const { shown, stale, load, change } = useRead<Listing>(
    "/api/dependencies",
    busy || adding,
  );
  const toast = useToast();
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  async function remove(found: Dependency) {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await api<undefined>("DELETE", `/api/dependencies/${String(found.id)}`);
      if (!live.current) return;
      change((was) => ({
        ...was,
        dependencies: was.dependencies.filter((d) => d.id !== found.id),
      }));
      toast("Dependency removed.");
      props.onChanged?.();
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        void load("after");
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const data = shown.kind === "shown" ? shown.data : null;
  const rows = data?.dependencies ?? null;
  const enough = (data?.hosts.length ?? 0) >= 2;

  return (
    <section class="tuning" aria-label="Dependencies">
      <Head title="Dependencies" note={<>{INTRO}</>}>
        {data !== null && (
          <Act
            primary
            busy={!enough}
            expanded={adding}
            onClick={() => {
              setAdding(!adding);
            }}
          >
            Add a dependency
          </Act>
        )}
      </Head>
      <Panel>
        {adding && data !== null && (
          <AddForm
            hosts={data.hosts}
            busy={busy}
            onAdded={() => {
              setAdding(false);
              void load("after");
              props.onChanged?.();
            }}
            onCancel={() => {
              setAdding(false);
            }}
          />
        )}
        {shown.kind === "loading" && (
          <Reading>Reading the dependencies.</Reading>
        )}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {rows !== null && rows.length === 0 && (
          <Empty title="No dependencies yet.">
            Add one, or accept one that Panoptes suggests when two hosts keep
            having problems in the same order.
          </Empty>
        )}
        {rows !== null && rows.length > 0 && (
          <Table label="Dependencies">
            <thead>
              <tr>
                <th scope="col">Host</th>
                <th scope="col">Depends on</th>
                <th scope="col">From</th>
                <th scope="col">Added</th>
                <th scope="col">
                  <span class="sr">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {rows.map((found) => (
                <tr key={found.id}>
                  <th scope="row">{found.host.name}</th>
                  <td class="tu-wide">{found.on.name}</td>
                  <td>
                    <Chip>{originWords(found.origin)}</Chip>
                  </td>
                  <td class="tu-quiet tu-nowrap">{clock(found.created_ms)}</td>
                  <td class="tu-do">
                    <Act
                      small
                      label={`Remove that ${found.host.name} depends on ${found.on.name}`}
                      busy={busy}
                      onClick={() => {
                        void remove(found);
                      }}
                    >
                      Remove
                    </Act>
                  </td>
                </tr>
              ))}
            </tbody>
          </Table>
        )}
        <ErrorAlert message={error} />
        {stale && rows !== null && (
          <Failed
            message="The dependencies could not be read again, so this list may be out of date."
            onRetry={() => {
              void load();
            }}
          />
        )}
      </Panel>
    </section>
  );
}
