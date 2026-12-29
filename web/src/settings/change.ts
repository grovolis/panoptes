import { api } from "../api";
import { written } from "../kept";
import { inTime, NoAnswer } from "../limit";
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

function letGo(changed: string) {
  for (const [under, reads] of MADE_OLD) {
    if (changed.startsWith(under)) written(...reads);
  }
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
  letGo(path);
  return answer;
}

// The same, for a change that takes its turn among the others, which one the
// hub never answers must not hold up.
export async function changeInTime<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  try {
    return await inTime(
      (signal) => change<T>(method, path, body, signal),
      "The hub did not answer, so the change may not be saved. Try again.",
    );
  } catch (failed) {
    // The hub may have taken it all the same.
    if (failed instanceof NoAnswer) letGo(path);
    throw failed;
  }
}
