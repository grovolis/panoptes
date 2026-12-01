import type { Mark } from "./ui";

type Shown = [Mark, string];

const NEEDS: Record<string, Shown> = {
  unreachable: ["down", "Unreachable"],
  hard_rule: ["down", "Serious"],
  worse: ["worse", "Worse"],
  urgent: ["new", "Urgent"],
  returned: ["new", "Returned"],
  new: ["new", "New"],
  untriaged: ["new", "Not assessed yet"],
  unread: ["new", "Not read"],
  silent: ["quiet", "Silent"],
  digest: ["quiet", "Digest"],
};

const SOURCES: Record<string, Shown> = {
  healthy: ["quiet", "Quiet"],
  attention: ["new", "Attention"],
  unreachable: ["down", "Unreachable"],
  not_read: ["quiet", "Not read yet"],
  off: ["quiet", "Off"],
};

const STREAMS: Record<string, Shown> = {
  attention: ["new", "Attention"],
  unread: ["new", "Not read"],
  silent: ["quiet", "Silent"],
  reading: ["quiet", "Reading"],
  ignored: ["quiet", "Ignored"],
  no_logs: ["quiet", "No logs"],
  gone: ["quiet", "Gone"],
  not_read: ["quiet", "Not read yet"],
};

const DELIVERED: Record<string, Shown> = {
  sent: ["done", "Sent"],
  failed: ["new", "Failed"],
  pending: ["quiet", "Waiting"],
  logged: ["quiet", "Logged (dry run)"],
  none: ["quiet", "Not sent"],
};

// A digest's categories. A still-open item is quiet when it waits for the
// digest, as an open issue is.
const DIGEST_ITEMS: Record<string, Shown> = {
  new: ["new", "New"],
  worse: ["worse", "Worse"],
  open: ["new", "Still open"],
  fixed: ["done", "Fixed"],
};

const RULES: Record<string, Shown> = {
  problem: ["new", "Problem"],
};

const STATUSES: Record<string, string> = {
  new: "New",
  untriaged: "Not assessed yet",
  open: "Open",
  worse: "Worse",
  returned: "Returned",
  resolved: "Resolved",
};

// A state the hub added after this page was built still shows, in its own words.
function shown(table: Record<string, Shown>, value: string): Shown {
  return Object.hasOwn(table, value)
    ? (table[value] as Shown)
    : ["quiet", value];
}

export function needState(reason: string): Shown {
  return shown(NEEDS, reason);
}

export function sourceState(state: string): Shown {
  return shown(SOURCES, state);
}

export function streamState(state: string): Shown {
  return shown(STREAMS, state);
}

export function deliveredState(delivered: string): Shown {
  return shown(DELIVERED, delivered);
}

export function digestItemState(
  category: string,
  severity: string | null,
): Shown {
  if (category === "open" && (severity === "digest" || severity === "ignore")) {
    return ["quiet", "Still open"];
  }
  return shown(DIGEST_ITEMS, category);
}

export function learningState(learning: boolean): Shown {
  return learning ? ["quiet", "Learning"] : ["done", "Finished"];
}

export function reachState(reachable: boolean | null): Shown {
  if (reachable === true) return ["quiet", "Reachable"];
  if (reachable === false) return ["down", "Not reachable"];
  return ["quiet", "Not checked yet"];
}

export function ruleState(state: string): Shown {
  return shown(RULES, state);
}

export function statusWord(status: string): string {
  return Object.hasOwn(STATUSES, status)
    ? (STATUSES[status] as string)
    : status;
}

export function issueState(issue: {
  status: string;
  hard_rule: boolean;
  severity: string | null;
}): Shown {
  const { status, severity } = issue;
  const word = statusWord(status);
  if (!Object.hasOwn(STATUSES, status)) return ["quiet", word];
  if (status === "resolved") return ["done", word];
  if (issue.hard_rule) return ["down", word];
  if (status === "worse") return ["worse", word];
  if (status === "open" && severity === "digest") return ["quiet", "Digest"];
  if (status === "open" && severity === "ignore") return ["quiet", "Noise"];
  return ["new", word];
}
