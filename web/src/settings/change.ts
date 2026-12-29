import { api } from "../api";
import { written } from "../kept";
import { inTimeOrStop } from "../unsaved";
import {
  HEARTBEAT,
  MODEL,
  NOTIFICATIONS,
  PIPELINE,
  PREVIEW,
  SPEND,
  VOLUME,
} from "./paths";

// The reads whose answers a change under each address makes old: a setting is
// told by more pages than the one that changes it.
const MADE_OLD: [string, string[]][] = [
  [MODEL, [MODEL, SPEND, PREVIEW, NOTIFICATIONS]],
  [PIPELINE, [PIPELINE, VOLUME, PREVIEW]],
  [VOLUME, [PIPELINE, VOLUME, PREVIEW]],
  [NOTIFICATIONS, [NOTIFICATIONS]],
  [HEARTBEAT, [HEARTBEAT]],
];

function madeOld(changed: string): string[] {
  return MADE_OLD.filter(([under]) => changed.startsWith(under)).flatMap(
    ([, reads]) => reads,
  );
}

// The changes on their way, each the reads it makes old and the settings in it.
const sending = new Set<{ reads: string[]; names: string[] }>();

// The settings of a read, by the hub's names, that are being changed: a value
// typed back meanwhile is not what the hub will have.
export function unsettledIn(read: string): Set<string> {
  return new Set(
    [...sending]
      .filter((one) => one.reads.includes(read))
      .flatMap((one) => one.names),
  );
}

// Changes a setting. What was kept of it goes once the hub has taken the
// change, so that a page opened again starts from the truth.
export async function change<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const answer = await api<T>(method, path, body, signal);
  written(...madeOld(path));
  return answer;
}

// The same, for a change that takes its turn among the others: with no answer
// in time none goes after it.
export function changeInTime<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  const sent = { reads: madeOld(path), names: Object.keys(body ?? {}) };
  return inTimeOrStop(async (signal) => {
    sending.add(sent);
    try {
      return await change<T>(method, path, body, signal);
    } finally {
      sending.delete(sent);
    }
  });
}
