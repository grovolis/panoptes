import { useEffect, useId, useRef, useState } from "preact/hooks";

import { kept, readKept } from "../kept";
import { count } from "../format";
import { SearchIcon } from "../icons";
import { Link } from "../router";
import { Select } from "../fields";
import { ErrorAlert, messageOf } from "../ui";
import { SERVICES } from "./paths";

export type Service = {
  id: number;
  name: string;
  gone: boolean;
  // Its lines in the last hour.
  events_per_hour?: number;
};

export type Host = {
  id: number;
  name: string;
  kind: string;
  streams: Service[];
};

export type Listed =
  | { kind: "loading" }
  | { kind: "failed"; message: string }
  | { kind: "listed"; hosts: Host[] };

export { SERVICES };

// Every host with its services and each one's lines an hour, read once when
// the page opens and again when asked.
export function useServices(): { listed: Listed; reload: () => void } {
  // The list this session last had, until this visit's read lands; a read
  // that fails leaves it.
  const [listed, setListed] = useState<Listed>(() => {
    const had = kept<{ sources: Host[] }>(SERVICES);
    return had === undefined
      ? { kind: "loading" }
      : { kind: "listed", hosts: had.sources };
  });
  const [turn, setTurn] = useState(0);
  useEffect(() => {
    const controller = new AbortController();
    readKept<{ sources: Host[] }>(SERVICES, controller.signal).then(
      (body) => {
        setListed({ kind: "listed", hosts: body.sources });
      },
      (caught: unknown) => {
        if (controller.signal.aborted) return;
        setListed((was) =>
          was.kind === "listed"
            ? was
            : { kind: "failed", message: messageOf(caught) },
        );
      },
    );
    return () => {
      controller.abort();
    };
  }, [turn]);
  return {
    listed,
    reload: () => {
      setListed({ kind: "loading" });
      setTurn((n) => n + 1);
    },
  };
}

// The hosts with the services whose logs can be read: a gone container's
// cannot, so it is not offered, and a host left with none has no place.
function hostsOf(listed: Listed): Host[] {
  if (listed.kind !== "listed") return [];
  return listed.hosts
    .map((host) => ({ ...host, streams: host.streams.filter((s) => !s.gone) }))
    .filter((host) => host.streams.length > 0);
}

// Whether there is any service to read, once they are known.
export function noServices(listed: Listed): boolean {
  return listed.kind === "listed" && hostsOf(listed).length === 0;
}

// A service by its number in the address, with its host, once they are
// known; a gone one too, so that the page can say what the address named.
export function serviceOf(
  listed: Listed,
  stream: string,
): { host: Host; service: Service } | null {
  for (const host of listed.kind === "listed" ? listed.hosts : []) {
    const service = host.streams.find((s) => String(s.id) === stream);
    if (service !== undefined) return { host, service };
  }
  return null;
}

function Rate(props: { service: Service }) {
  const { service } = props;
  if (service.events_per_hour === undefined) return null;
  return (
    <span class="rate">
      {count(service.events_per_hour)}
      <span class="sr">
        {service.events_per_hour === 1 ? " line an hour" : " lines an hour"}
      </span>
    </span>
  );
}

function HostServices(props: {
  host: Host;
  services: Service[];
  chosen: string;
  hrefOf: (id: number) => string;
}) {
  const id = useId();
  return (
    <>
      <p class="label logs-host" id={id}>
        {props.host.name}
      </p>
      <ul aria-labelledby={id}>
        {props.services.map((service) => (
          <li key={service.id}>
            <Link
              href={props.hrefOf(service.id)}
              aria-current={
                String(service.id) === props.chosen ? "true" : undefined
              }
            >
              <span>{service.name}</span>
              <Rate service={service} />
            </Link>
          </li>
        ))}
      </ul>
    </>
  );
}

// The services under their hosts, each with its lines an hour, and a box that
// narrows them by a service's or a host's name.
export function ServiceTree(props: {
  listed: Listed;
  chosen: string;
  hrefOf: (id: number) => string;
  onRetry: () => void;
}) {
  const { listed } = props;
  const [typed, setTyped] = useState("");
  const name = typed.trim().toLowerCase();
  const hosts = hostsOf(listed);
  const found = hosts
    .map((host) => ({
      host,
      // A host's name finds every service on it.
      services: host.name.toLowerCase().includes(name)
        ? host.streams
        : host.streams.filter((s) => s.name.toLowerCase().includes(name)),
    }))
    .filter((group) => group.services.length > 0);
  const tree = useRef<HTMLElement>(null);
  const known = listed.kind === "listed";
  // A page opened on a service far down a long list shows where it is.
  useEffect(() => {
    const current = tree.current?.querySelector('[aria-current="true"]');
    // jsdom has no layout, and so no scrolling.
    if (current != null && "scrollIntoView" in current) {
      current.scrollIntoView({ block: "nearest" });
    }
  }, [known, props.chosen]);
  return (
    <nav class="panel logs-tree" aria-label="Services" ref={tree}>
      <span class="search-field logs-find">
        <SearchIcon />
        <input
          class="input"
          type="search"
          placeholder="Find a service"
          aria-label="Find a service"
          spellcheck={false}
          autocapitalize="off"
          value={typed}
          onInput={(event) => {
            setTyped(event.currentTarget.value);
          }}
        />
      </span>
      {listed.kind === "loading" && (
        <p class="logs-none" role="status">
          Reading the services.
        </p>
      )}
      {listed.kind === "failed" && (
        <div class="logs-none">
          <ErrorAlert message={listed.message} />
          <button type="button" class="btn" onClick={props.onRetry}>
            Try again
          </button>
        </div>
      )}
      {listed.kind === "listed" && hosts.length === 0 && (
        <p class="logs-none">
          No services yet. <Link href="/hosts">Add a host</Link> to read its
          logs.
        </p>
      )}
      {hosts.length > 0 && found.length === 0 && (
        <p class="logs-none">No service or host by that name.</p>
      )}
      {found.map(({ host, services }) => (
        <HostServices
          key={host.id}
          host={host}
          services={services}
          chosen={props.chosen}
          hrefOf={props.hrefOf}
        />
      ))}
    </nav>
  );
}

// Where there is no room for the list: the same services in a select, grouped
// by host. A service the list does not hold, or not yet, is still chosen, and
// so is a gone one the address names.
export function ServicePicker(props: {
  listed: Listed;
  chosen: string;
  describedBy?: string | undefined;
  onChoose: (stream: string) => void;
  onRetry: () => void;
}) {
  const { listed, chosen } = props;
  const found = serviceOf(listed, chosen);
  return (
    <div class="logs-picker">
      <Select
        aria-label="Service"
        aria-describedby={props.describedBy}
        value={chosen}
        onChange={(event) => {
          props.onChoose(event.currentTarget.value);
        }}
      >
        {chosen === "" && <option value="">Choose a service</option>}
        {chosen !== "" && found === null && (
          <option value={chosen}>Service {chosen}</option>
        )}
        {found?.service.gone === true && (
          <option value={chosen}>{found.service.name} (gone)</option>
        )}
        {hostsOf(listed).map((host) => (
          <optgroup key={host.id} label={host.name}>
            {host.streams.map((service) => (
              <option key={service.id} value={String(service.id)}>
                {service.name}
              </option>
            ))}
          </optgroup>
        ))}
      </Select>
      {listed.kind === "failed" && (
        <div class="logs-failed">
          <ErrorAlert message={listed.message} />
          <button type="button" class="btn" onClick={props.onRetry}>
            Try again
          </button>
        </div>
      )}
    </div>
  );
}
