import { clock } from "../format";
import type { Lane } from "./hosts";

const H = 3_600_000;
export const DAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

function firstOf(part: string): string {
  return Array.from(part)[0] ?? "";
}

// What a host's tile shows: the first letters of its first two words, or the
// first two characters of a name in one word. A numbered host (web-10,
// docker-host-02) takes the last digit of its number in place of the second,
// so that the hosts of one row tell apart. A name is the owner's, so it can be
// anything, down to nothing a tile could show.
export function hostInitials(name: string): string {
  const parts = name
    .split(/[\s\-_.]+/)
    .map((p) => p.replace(/[^\p{L}\p{N}]/gu, ""))
    .filter((p) => p !== "");
  const [first, second] = parts;
  if (first === undefined) return "?";
  const last = parts[parts.length - 1] ?? "";
  if (parts.length >= 2 && /^\d+$/.test(last)) {
    return (firstOf(first) + last.slice(-1)).toUpperCase();
  }
  const letters =
    second === undefined
      ? Array.from(first).slice(0, 2).join("")
      : firstOf(first) + firstOf(second);
  return letters.toUpperCase();
}

// The note written over a lane's hours from before the host was watched. A
// lane that starts with data, or never has any, needs none. Within the three
// days a lane shows, the weekday says which day; today's hours need no day.
export function watchedSince(
  lane: Lane,
  firstHourMs: number,
  now: number,
): string | null {
  const first = lane.events.findIndex((v) => v !== null);
  if (first <= 0) return null;
  const at = firstHourMs + first * H;
  const time = clock(at, at);
  if (new Date(at).toDateString() === new Date(now).toDateString()) {
    return `Watched since ${time}`;
  }
  return `Watched since ${DAYS[new Date(at).getDay()] ?? ""} ${time}`;
}
