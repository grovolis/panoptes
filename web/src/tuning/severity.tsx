import {
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "preact/hooks";

import { api } from "../api";
import { ago, count } from "../format";
import { PinQuestion, quieter, Weigh } from "../issues/evidence";
import { Pattern } from "../pattern";
import { Link } from "../router";
import { statusWord } from "../states";
import { StreamOptions, useSources } from "../streams";
import { useToast } from "../toast";
import { Select } from "../fields";
import { Button, Chip, ErrorAlert, messageOf } from "../ui";
import {
  Act,
  Empty,
  Failed,
  type Named,
  on,
  originWords,
  Head,
  Panel,
  Reading,
  Table,
} from "./parts";
import { useRead } from "./read";

type Pin = "alert" | "digest" | "ignore";

type PinnedStream = {
  id: number;
  name: string;
  pin: Pin;
  // Who set it: the owner, or a suggestion the owner accepted.
  origin: string | null;
  source: Named;
};

type PinnedIssue = {
  id: number;
  title: string;
  pin: Pin;
  status: string;
  last_seen_ms: number;
  source: Named;
  stream: Named | null;
};

type Pins = {
  streams: PinnedStream[];
  issues: PinnedIssue[];
  issues_total: number;
};

const PINS: [Pin, string][] = [
  ["alert", "Always alert"],
  ["digest", "Digest only"],
  ["ignore", "Noise"],
];

const STALE =
  "The pins could not be read again, so these lists may be out of date.";

function pinName(pin: string): string {
  return PINS.find(([value]) => value === pin)?.[1] ?? pin;
}

function said(pin: Pin | null): string {
  return pin === null ? "Pin removed." : `Pinned to ${pinName(pin)}.`;
}

// The choice of a row. "As assessed" takes the pin away, and with it the row.
function PinSelect(props: {
  label: string;
  value: Pin;
  busy: boolean;
  onChange: (pin: Pin | null) => void;
}) {
  return (
    <Select
      aria-label={props.label}
      value={props.value}
      onChange={(event) => {
        // Left enabled while another change is on its way, so that the focus
        // stays where it is; a choice made meanwhile is put back.
        if (props.busy) {
          event.currentTarget.value = props.value;
          return;
        }
        const chosen = event.currentTarget.value;
        props.onChange(chosen === "" ? null : (chosen as Pin));
      }}
    >
      {PINS.map(([value, words]) => (
        <option key={value} value={value}>
          {words}
        </option>
      ))}
      <option value="">As assessed</option>
    </Select>
  );
}

function PinForm(props: { onPinned: () => void; onCancel: () => void }) {
  const sources = useSources();
  const [stream, setStream] = useState("");
  const [pin, setPin] = useState<Pin>("digest");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const toast = useToast();
  const live = useRef(true);
  const streamId = useId();
  const pinId = useId();

  useEffect(() => {
    live.current = true;
    document.getElementById(streamId)?.focus();
    return () => {
      live.current = false;
    };
  }, []);

  async function add() {
    if (busy) return;
    if (stream === "") {
      setError("Choose the stream to pin.");
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api("POST", `/api/streams/${stream}/pin`, { pin });
      if (!live.current) return;
      toast(said(pin));
      props.onPinned();
    } catch (caught) {
      if (live.current) setError(messageOf(caught));
    } finally {
      if (live.current) setBusy(false);
    }
  }

  return (
    <form
      class="inset tu-form"
      aria-label="Pin a stream"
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
      <div class="field">
        <label for={streamId}>Stream</label>
        <Select
          id={streamId}
          value={stream}
          onChange={(event) => {
            setStream(event.currentTarget.value);
          }}
        >
          <option value="">Choose a stream</option>
          {sources !== null && <StreamOptions sources={sources} />}
        </Select>
      </div>
      <div class="field">
        <label for={pinId}>Its issues</label>
        <Select
          id={pinId}
          value={pin}
          onChange={(event) => {
            setPin(event.currentTarget.value as Pin);
          }}
        >
          {PINS.map(([value, words]) => (
            <option key={value} value={value}>
              {words}
            </option>
          ))}
        </Select>
      </div>
      {stream !== "" && quieter(null, pin) && (
        <Weigh of={{ what: "pin", stream_id: Number(stream) }} />
      )}
      <ErrorAlert message={error} />
      <div class="tu-acts">
        <Button type="submit" primary disabled={busy}>
          Pin the stream
        </Button>
        <Button quiet onClick={props.onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  );
}

type Target =
  { what: "stream"; row: PinnedStream } | { what: "issue"; row: PinnedIssue };

// The pins that set how loud a stream's log issues or one issue are,
// whatever the model makes of them, each to change or take away.
export function Severity(props: { onChanged?: () => void }) {
  const [busy, setBusy] = useState(false);
  const [adding, setAdding] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // A choice that tells the owner less, asked about before it is made.
  const [asking, setAsking] = useState<(Target & { pin: Pin }) | null>(null);
  const { shown, stale, load, change } = useRead<Pins>(
    "/api/tuning/severity",
    busy || adding || asking !== null,
  );
  const toast = useToast();
  const live = useRef(true);
  const addButton = useRef<HTMLButtonElement | null>(null);
  const focusAdd = useRef(false);

  useLayoutEffect(() => {
    if (!focusAdd.current) return;
    focusAdd.current = false;
    addButton.current?.focus();
  });

  useEffect(() => {
    live.current = true;
    return () => {
      live.current = false;
    };
  }, []);

  function path(target: Target): string {
    const kind = target.what === "stream" ? "streams" : "issues";
    return `/api/${kind}/${String(target.row.id)}/pin`;
  }

  function choose(target: Target, pin: Pin | null) {
    if (pin === target.row.pin) {
      setAsking(null);
      return;
    }
    if (pin !== null && quieter(target.row.pin, pin)) {
      setAsking({ ...target, pin });
      return;
    }
    setAsking(null);
    void set(target, pin);
  }

  // What a row's field shows: the choice asked about, while it is.
  function picked(target: Target): Pin {
    return asking !== null &&
      asking.what === target.what &&
      asking.row.id === target.row.id
      ? asking.pin
      : target.row.pin;
  }

  function question(what: Target["what"]) {
    if (asking === null || asking.what !== what) return null;
    return (
      <PinQuestion
        key={`${what}-${String(asking.row.id)}-${asking.pin}`}
        pin={asking.pin}
        subject={
          asking.what === "stream"
            ? `everything on ${on(asking.row.name, asking.row.source.name)}`
            : "this issue"
        }
        of={
          asking.what === "stream"
            ? { stream: asking.row.id }
            : { issue: asking.row.id }
        }
        onPin={() => {
          setAsking(null);
          void set(asking, asking.pin);
        }}
        onCancel={() => {
          setAsking(null);
        }}
      />
    );
  }

  async function set(target: Target, pin: Pin | null) {
    if (busy) return;
    const before = target.row.pin;
    setBusy(true);
    setError(null);
    try {
      await api("POST", path(target), { pin });
      if (!live.current) return;
      change((was) =>
        target.what === "stream"
          ? {
              ...was,
              streams: was.streams.flatMap((row) =>
                row.id !== target.row.id
                  ? [row]
                  : pin === null
                    ? []
                    : // A pin set by hand is the owner's from then on.
                      [{ ...row, pin, origin: "owner" }],
              ),
            }
          : {
              ...was,
              issues: was.issues.flatMap((row) =>
                row.id !== target.row.id
                  ? [row]
                  : pin === null
                    ? []
                    : [{ ...row, pin }],
              ),
              issues_total: was.issues_total - (pin === null ? 1 : 0),
            },
      );
      toast(said(pin), () => {
        // Put back as it was, and read again, since the row may have gone.
        api("POST", path(target), { pin: before }).then(
          () => {
            props.onChanged?.();
            if (live.current) void load("after");
          },
          (caught: unknown) => {
            toast(messageOf(caught));
          },
        );
      });
      props.onChanged?.();
    } catch (caught) {
      if (live.current) {
        setError(messageOf(caught));
        // A refusal means the lists have moved on since they were read.
        void load("after");
      }
    } finally {
      if (live.current) setBusy(false);
    }
  }

  const pins = shown.kind === "shown" ? shown.data : null;
  const none =
    pins !== null && pins.streams.length === 0 && pins.issues.length === 0;
  const more = pins === null ? 0 : pins.issues_total - pins.issues.length;
  const now = Date.now();

  return (
    <section class="tuning" aria-label="Severity">
      <Head
        title="Severity"
        note={
          <>
            A pin sets how loud the issues of a stream, or one issue, are,
            whatever the model makes of them: always alert, digest only, or
            noise. One you set on a stream covers its container's problems too,
            such as a crash. One Panoptes suggested or is trying out covers log
            issues only.
          </>
        }
      >
        <Act
          primary
          expanded={adding}
          at={(el) => {
            addButton.current = el;
          }}
          onClick={() => {
            setAdding(!adding);
          }}
        >
          Pin a stream
        </Act>
      </Head>
      <Panel>
        {adding && (
          <PinForm
            onPinned={() => {
              focusAdd.current = true;
              setAdding(false);
              void load("after");
              props.onChanged?.();
            }}
            onCancel={() => {
              focusAdd.current = true;
              setAdding(false);
            }}
          />
        )}
        {shown.kind === "loading" && <Reading>Reading the pins.</Reading>}
        {shown.kind === "failed" && (
          <Failed
            message={shown.message}
            onRetry={() => {
              void load();
            }}
          />
        )}
        {none && (
          <Empty title="Nothing is pinned.">
            Every issue is as loud as it was assessed to be. Pin a stream here,
            or one issue from its own page.
          </Empty>
        )}
        {pins !== null && pins.streams.length > 0 && (
          <>
            <h3 class="tu-sub">Streams</h3>
            <Table label="Pinned streams">
              <thead>
                <tr>
                  <th scope="col">Stream</th>
                  <th scope="col">Its issues</th>
                  <th scope="col">Set by</th>
                </tr>
              </thead>
              <tbody>
                {pins.streams.map((row) => (
                  <tr key={row.id}>
                    <th scope="row">
                      <Link href={`/hosts/${String(row.source.id)}`}>
                        {on(row.name, row.source.name)}
                      </Link>
                    </th>
                    <td class="tu-pick">
                      <PinSelect
                        label={`Issues of ${on(row.name, row.source.name)}`}
                        value={picked({ what: "stream", row })}
                        busy={busy}
                        onChange={(pin) => {
                          choose({ what: "stream", row }, pin);
                        }}
                      />
                    </td>
                    <td>
                      <Chip>{originWords(row.origin)}</Chip>
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
            {question("stream")}
          </>
        )}
        {pins !== null && pins.issues.length > 0 && (
          <>
            <h3 class="tu-sub">Issues with a pin of their own</h3>
            <Table label="Pinned issues">
              <thead>
                <tr>
                  <th scope="col">Issue</th>
                  <th scope="col">On</th>
                  <th scope="col">Pinned to</th>
                  <th scope="col">State</th>
                  <th scope="col">Last seen</th>
                </tr>
              </thead>
              <tbody>
                {pins.issues.map((row) => (
                  <tr key={row.id}>
                    <th scope="row" class="tu-wide">
                      <Link class="tu-mono" href={`/issues/${String(row.id)}`}>
                        <Pattern text={row.title} />
                      </Link>
                    </th>
                    <td>
                      {row.stream === null
                        ? row.source.name
                        : on(row.stream.name, row.source.name)}
                    </td>
                    <td class="tu-pick">
                      <PinSelect
                        label={`Severity of ${row.title}`}
                        value={picked({ what: "issue", row })}
                        busy={busy}
                        onChange={(pin) => {
                          choose({ what: "issue", row }, pin);
                        }}
                      />
                    </td>
                    <td>
                      <Chip>{statusWord(row.status)}</Chip>
                    </td>
                    <td class="tu-quiet tu-nowrap">
                      {ago(row.last_seen_ms, now)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </Table>
            {question("issue")}
            {more > 0 && (
              <p class="tu-note">
                and {count(more)} more, seen longer ago; each shows its pin on
                its own page.
              </p>
            )}
          </>
        )}
        <ErrorAlert message={error} />
        {stale && pins !== null && (
          <Failed
            message={STALE}
            onRetry={() => {
              void load("after");
            }}
          />
        )}
      </Panel>
    </section>
  );
}
