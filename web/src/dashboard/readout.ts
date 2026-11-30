import { clock, count, dateOf } from "../format";
import type { Lane } from "./hosts";
import { DAYS } from "./tiles";

const H = 3_600_000;

export type Readout = {
  when: string;
  lines: string;
  state: string;
  tone: "quiet" | "warm" | "red";
};

const STATES: Record<string, [string, Readout["tone"]]> = {
  now: ["Needed attention", "warm"],
  earlier: ["An issue was open", "quiet"],
  maintenance: ["Maintenance", "quiet"],
  alerted: ["Alert sent, since resolved", "quiet"],
  down: ["Unreachable", "red"],
};

// What one hour of a lane says, in words. The index is the hour's place in
// the lane's own hours, whatever the screen shows of them.
export function cellReadout(
  lane: Lane,
  index: number,
  firstHourMs: number,
  now: number,
): Readout {
  const at = firstHourMs + index * H;
  const when = `${DAYS[new Date(at).getDay()] ?? ""} ${dateOf(at, now)}, ${clock(at, at)}`;
  const events = lane.events[index] ?? null;
  // An hour before the host was watched can carry no mark of its own.
  if (events === null) {
    return {
      when,
      lines: "No lines",
      state: "Not watched yet",
      tone: "quiet",
    };
  }
  const lines = `${count(events)} ${events === 1 ? "line" : "lines"}`;
  const [state, tone] = STATES[lane.marks[index] ?? ""] ?? ["Quiet", "quiet"];
  return { when, lines, state, tone };
}
