import { api } from "../api";
import { count } from "../format";
import type { Ref } from "./issue";
import type { IssueRow } from "./issue";

// One issue of a topic group, with what became of it this time.
export type Member = IssueRow & {
  resolved_ms: number | null;
  // Who made its latest resolve, when it is resolved.
  resolved_by: "owner" | "assistant" | "hub" | null;
};

// The issues of one host that share a topic, under every tab, as its pane
// shows them: the open ones first, the most urgent first, then those resolved
// since the earliest open one began. The topic is a model's, shown as text.
export type Group = {
  source: Ref;
  topic: string;
  began_ms: number | null;
  open: number;
  resolved: number;
  members: Member[];
};

export function readTopicGroup(id: number | string, signal?: AbortSignal) {
  return api<Group>(
    "GET",
    `/api/issues/${String(id)}/group`,
    undefined,
    signal,
  );
}

export function openOf(group: Group): Member[] {
  return group.members.filter((member) => member.status !== "resolved");
}

export function total(group: Group): number {
  return group.open + group.resolved;
}

// "1 of 4 resolved".
export function doneWords(group: Group): string {
  return `${count(group.resolved)} of ${count(total(group))} resolved`;
}

// The services a group's issues are logged by, in the order first met, and
// its host: "app and worker on web-1".
export function placeWords(group: Group): string {
  const names: string[] = [];
  for (const member of group.members) {
    const name = member.stream?.name;
    if (name !== undefined && !names.includes(name)) names.push(name);
  }
  if (names.length === 0) return group.source.name;
  const services =
    names.length === 1
      ? names[0]
      : `${names.slice(0, -1).join(", ")} and ${names.at(-1) ?? ""}`;
  return `${services ?? ""} on ${group.source.name}`;
}

// What the group's buttons say, so that each names what it acts on: the
// whole group, or what is left of it.
export type GroupScope = {
  kind: "group";
  // How many are open, which the buttons act on.
  open: number;
  // Whether any is resolved already, which makes the rest "the other".
  some: boolean;
  // Every open one is muted, so the group can be unmuted as one.
  muted: boolean;
  // How many of the open ones are log patterns that can be ignored.
  ignorable: number;
};

export function scopeOf(group: Group): GroupScope {
  const open = openOf(group);
  return {
    kind: "group",
    open: open.length,
    some: group.resolved > 0,
    muted: open.length > 0 && open.every((member) => member.muted),
    ignorable: open.filter(
      (member) => member.kind === "log" && member.stream !== null,
    ).length,
  };
}

export function resolveWords(scope: GroupScope): string {
  if (scope.open === 1)
    return scope.some ? "Resolve the last one" : "Resolve it";
  return scope.some
    ? `Resolve the other ${count(scope.open)}`
    : `Resolve all ${count(scope.open)}`;
}

export function muteWords(scope: GroupScope): string {
  if (scope.open === 1) {
    return scope.some ? "Mute the last one for a day" : "Mute it for a day";
  }
  return `Mute all ${count(scope.open)} for a day`;
}

export function ignoreWords(scope: GroupScope): string {
  return scope.ignorable === 1
    ? "Ignore this pattern…"
    : "Ignore these patterns…";
}

// "Resolved 21:12 by you", for a member the owner or the hub resolved.
export function resolvedWords(
  member: Member,
  clockOf: (ms: number) => string,
): string {
  if (member.resolved_ms === null) return "";
  const by =
    member.resolved_by === "owner"
      ? " by you"
      : member.resolved_by === "assistant"
        ? " by an assistant"
        : ", as it stopped";
  return `Resolved ${clockOf(member.resolved_ms)}${by}.`;
}
