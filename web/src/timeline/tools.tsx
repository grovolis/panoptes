import { useEffect, useState } from "preact/hooks";

import { Select } from "../fields";
import {
  BellIcon,
  ChangeIcon,
  ChevronRightIcon,
  IssuesIcon,
  PreviousIcon,
  ZoomInIcon,
  ZoomOutIcon,
} from "../icons";
import { kept, readKept } from "../kept";
import { RoundButton } from "../ui";
import { type Lanes, moved, zoomed } from "./lanes-model";
import { type Choice, KINDS } from "./model";

// The hosts the owner can choose between, as the Hosts page lists them.
export const HOSTS_READ = "/api/sources";

type Host = { id: number; name: string; enabled: boolean };

export function useHosts(): Host[] {
  const [hosts, setHosts] = useState<Host[]>(
    () => kept<{ sources: Host[] }>(HOSTS_READ)?.sources ?? [],
  );
  useEffect(() => {
    let live = true;
    readKept<{ sources: Host[] }>(HOSTS_READ).then(
      (found) => {
        if (live) setHosts(found.sources);
      },
      () => {
        // The choice of host is offered from what is known; the page reads
        // without it.
      },
    );
    return () => {
      live = false;
    };
  }, []);
  return hosts;
}

const KIND_ICONS = {
  all: null,
  issues: <IssuesIcon />,
  changes: <ChangeIcon />,
  alerts: <BellIcon />,
};

export function Kinds(props: {
  choice: Choice;
  choose: (change: Partial<Choice>) => void;
}) {
  return (
    <div class="tl-kinds glass" role="group" aria-label="Kind of event">
      {KINDS.map(([kind, words]) => (
        <button
          key={kind}
          type="button"
          aria-pressed={kind === props.choice.kind}
          onClick={() => {
            if (kind !== props.choice.kind) props.choose({ kind });
          }}
        >
          {KIND_ICONS[kind]}
          {words}
        </button>
      ))}
    </div>
  );
}

export function HostChoice(props: {
  choice: Choice;
  hosts: Host[];
  choose: (change: Partial<Choice>) => void;
}) {
  const { choice } = props;
  return (
    <label class="tl-where glass">
      <span class="sr">Host</span>
      <Select
        inline
        value={choice.host === null ? "" : String(choice.host)}
        onChange={(event) => {
          const { value } = event.currentTarget;
          props.choose({
            host: value === "" ? null : Number(value),
            service: null,
          });
        }}
      >
        <option value="">All hosts</option>
        {props.hosts
          .filter((host) => host.enabled || host.id === choice.host)
          .map((host) => (
            <option key={host.id} value={String(host.id)}>
              {host.name}
            </option>
          ))}
      </Select>
    </label>
  );
}

// The buttons that move the lanes' window and, where there is the width for a
// longer one, change how long it is.
export function Move(props: {
  lanes: Lanes;
  // When the window begins, and since when the hub keeps anything.
  from: number;
  keptSince: number;
  now: number;
  // What a change of its length keeps in view.
  around: number | null;
  zoom: boolean;
  onMove: (lanes: Lanes) => void;
}) {
  const { lanes, now, keptSince, around, onMove } = props;
  return (
    <div class="tl-move" role="group" aria-label="Move the lanes">
      <RoundButton
        glass
        label="Earlier"
        disabled={props.from <= keptSince}
        onClick={() => {
          onMove(moved(lanes, -1, now, keptSince));
        }}
      >
        <PreviousIcon />
      </RoundButton>
      <RoundButton
        glass
        label="Later"
        disabled={lanes.to === null}
        onClick={() => {
          onMove(moved(lanes, 1, now, keptSince));
        }}
      >
        <ChevronRightIcon />
      </RoundButton>
      {props.zoom && (
        <>
          <RoundButton
            glass
            label="Zoom out"
            disabled={lanes.span === 168}
            onClick={() => {
              onMove(zoomed(lanes, 1, now, keptSince, around));
            }}
          >
            <ZoomOutIcon />
          </RoundButton>
          <RoundButton
            glass
            label="Zoom in"
            disabled={lanes.span === 1}
            onClick={() => {
              onMove(zoomed(lanes, -1, now, keptSince, around));
            }}
          >
            <ZoomInIcon />
          </RoundButton>
        </>
      )}
    </div>
  );
}
