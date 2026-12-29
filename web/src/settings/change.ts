import { api } from "../api";
import { written } from "../kept";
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

// Changes a setting. What was kept of it goes once the hub has taken the
// change, so that a page opened again starts from the truth.
export async function change<T>(
  method: "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
): Promise<T> {
  const answer = await api<T>(method, path, body);
  for (const [under, reads] of MADE_OLD) {
    if (path.startsWith(under)) written(...reads);
  }
  return answer;
}
