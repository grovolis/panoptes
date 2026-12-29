// What the hub says of the hosts and their services, as this page reads it.

export type Ref = { id: number; name: string };

export type Pin = "alert" | "digest" | "ignore";
// `trial` is a pin Panoptes set by itself and has not yet kept.
export type PinOrigin = "owner" | "suggestion" | "trial";

export type StreamView = {
  id: number;
  name: string;
  key: string;
  state: string;
  // Its container is no longer listed, since `last_listed_ms`.
  gone: boolean;
  events_per_hour: number;
  last_event_ms: number | null;
  open_issues: number;
  no_logs: string | null;
  error: string | null;
  pin: Pin | null;
  pin_origin: PinOrigin | null;
  // What runs: a container's image, or the label of a Home Assistant part.
  image?: string;
  // Home Assistant's own version of the part; null for a container.
  version?: string | null;
  first_seen_ms?: number;
  last_listed_ms?: number;
};

export type SourceView = {
  id: number;
  name: string;
  network: string | null;
  kind: string;
  enabled: boolean;
  state: string;
  error: string | null;
  events_per_hour: number;
  last_read_ms: number | null;
  open_issues: number;
  // When Panoptes first read the host, null until it has.
  first_read_ms: number | null;
  created_ms?: number;
  // Docker's and the kernel's, as the host last said them.
  versions?: Record<string, string>;
  streams: StreamView[];
};

// A period, or a window of maintenance, as the hub returns it; a period
// still going has no end.
export type Stretch = { start_ms: number; end_ms: number | null };
export type HostReach = {
  source_id: number;
  outages: Stretch[];
  maintenance: Stretch[];
};
export type ReachBody = { from_ms: number; now_ms: number; hosts: HostReach[] };

export type TroubleIssue = {
  id: number;
  title: string;
  // Written by a model: shown only as text.
  topic: string | null;
  kind: string;
  level: number | null;
  status: string;
  // Its group of the Issues page by its own state; null once resolved.
  bucket: string | null;
  source: Ref;
  stream: Ref | null;
  // The hours it was seen in, as offsets from the first, and how often in
  // each of them.
  seen: number[];
  counts: number[];
  baseline_per_hour: number | null;
  // Since when it has needed the owner, while it does.
  needs_from_ms: number | null;
};

// A window of maintenance on one service: the hours its issues there were
// seen in.
export type TroubleWindow = {
  id: number;
  words: string;
  source: Ref;
  stream: Ref | null;
  issues: number;
  seen: number[];
};

export type TroubleBody = {
  first_hour_ms: number;
  hours: number;
  issues: TroubleIssue[];
  // How many more were seen in the hours than are held.
  more: number;
  maintenance: TroubleWindow[];
  // Every service watched, so that the page can say how many had no trouble.
  services: number;
};

// A change the hub tells of since a time; this page reads those of services.
export type Change = {
  kind: string;
  at_ms: number;
  source: Ref;
  stream: Ref | null;
  image: string | null;
  from: string | null;
  to: string | null;
};

// Each of a host's streams with its lines read in each clock hour, the
// current one last.
export type HoursBody = {
  first_hour_ms: number;
  hours: number;
  streams: { id: number; events: number[] }[];
};

// What the hub says each host asks of the owner now: the most pressing thing
// that needs them, and how many of its issues can wait.
export type Lane = {
  source_id: number;
  need: { reason: string; title: string; stream: string | null } | null;
  can_wait: number;
};

// Whether a host's services are shown before the owner has folded or unfolded
// it: where something needs them, and where the pane is open on it.
export function startsOpen(
  host: { id: number; needs: boolean },
  chosenHost: number | null,
): boolean {
  return host.needs || host.id === chosenHost;
}
