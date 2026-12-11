import type { Ahead } from "./ahead";
import { DIGESTS } from "./digests/digests";
import { hostsFirstReads } from "./hosts/page";
import { readIssuesAhead } from "./issues/page";
import { SERVICES } from "./logs/services";
import { match } from "./router";
import {
  ACCESS,
  DIAGNOSTICS,
  HEARTBEAT,
  MODEL,
  PIPELINE,
  PRESETS,
  PREVIEW,
  SPEND,
  VOLUME,
} from "./settings/paths";
import { SETTINGS as NOTIFICATIONS } from "./settings/channels";
import { DOCTOR, RUNS } from "./settings/status";
import { readTodayAhead } from "./today/reads";
import { tuningFirstReads } from "./tuning/page";

// Each page's first reads, by its address, for reading it ahead of the click
// that opens it. Only what the page reads before it can draw: what it reads
// later, or only on the owner's ask, is left to the page.
const SETTINGS: Record<string, string[]> = {
  "/settings": [RUNS, DOCTOR],
  "/settings/model": [PRESETS, MODEL],
  "/settings/volume": [VOLUME, PIPELINE, MODEL, PREVIEW],
  "/settings/spending": [SPEND],
  "/settings/notifications": [NOTIFICATIONS, `${NOTIFICATIONS}/deliveries`],
  "/settings/heartbeat": [HEARTBEAT],
  "/settings/dry-run": [MODEL, SPEND],
  "/settings/watching": [PIPELINE],
  "/settings/diagnostics": [DIAGNOSTICS, PRESETS],
  "/settings/access": [ACCESS],
};

export function firstReadsOf(href: string): Ahead[] {
  // Only the app's own addresses: another site's page is not the app's to
  // read.
  if (!href.startsWith("/") || href.startsWith("//")) return [];
  const [path = "/", search = ""] = href.split("#")[0]?.split("?") ?? [];
  const query = new URLSearchParams(search);
  if (path === "/") return [readTodayAhead];
  if (match("/issues", path) !== null) return [() => readIssuesAhead(query)];
  // An issue's pane reads its issue first, or its topic group's pane the
  // group, under the addresses the panes read.
  const issue = match("/issues/:id", path);
  if (issue !== null && /^\d+$/.test(issue.id ?? "")) {
    const id = issue.id ?? "";
    return [
      query.get("as") === "group"
        ? `/api/issues/${id}/group`
        : `/api/issues/${id}`,
    ];
  }
  if (match("/hosts", path) !== null) return hostsFirstReads(query);
  const host = match("/hosts/:id", path);
  if (host !== null && /^\d+$/.test(host.id ?? "")) {
    return [`/api/sources/${host.id ?? ""}/changes`];
  }
  if (match("/logs", path) !== null) return [SERVICES];
  if (match("/tuning", path) !== null) return tuningFirstReads();
  if (match("/digests", path) !== null) return [DIGESTS];
  return SETTINGS[path] ?? [];
}
