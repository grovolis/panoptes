export type Health = {
  status: "ok" | "degraded";
  version: string;
  checks: { database: "ok" | "error" };
};

export async function fetchHealth(): Promise<Health> {
  const response = await fetch("/api/health");
  // The hub answers 503 with a full body when degraded. Any other status
  // (a proxy error page, say) carries no health report.
  if (response.status !== 200 && response.status !== 503) {
    throw new Error(`Unexpected response ${String(response.status)}`);
  }
  return (await response.json()) as Health;
}
