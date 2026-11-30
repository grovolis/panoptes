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

// One problem of a configuration file, named by its place in the file.
export type Problem = { place: string; sentence: string };

export class ApiError extends Error {
  status: number;
  detail: string;
  fields?: Record<string, string>;
  problems?: Problem[];

  constructor(status: number, detail: string, fields?: Record<string, string>) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
    if (fields !== undefined) this.fields = fields;
  }
}

// A refusal from these is a sign-in that failed, never a session that ended.
const SIGN_IN = new Set(["/api/auth/sign-in", "/api/auth/passkey/sign-in"]);
const NOT_VALID = "The request is not valid.";

// Whatever token the hub last handed out: with the sign-in state, a new
// session, or a second factor that opened one.
let csrf: string | undefined;
let signedOut: (() => void) | undefined;

export function onSignedOut(handler: () => void): void {
  signedOut = handler;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function fieldErrors(value: unknown): Record<string, string> | undefined {
  if (!isRecord(value)) return undefined;
  const fields: Record<string, string> = {};
  for (const [name, reason] of Object.entries(value)) {
    if (typeof reason === "string") fields[name] = reason;
  }
  return fields;
}

function problemsOf(value: unknown): Problem[] | undefined {
  if (!Array.isArray(value)) return undefined;
  return value.filter(
    (item): item is Problem =>
      isRecord(item) &&
      typeof item.place === "string" &&
      typeof item.sentence === "string",
  );
}

function refusal(status: number, data: unknown): ApiError {
  if (!isRecord(data)) {
    return new ApiError(status, `Unexpected response ${String(status)}`);
  }
  // A body the hub's framework refused before any route ran carries a list of
  // problems that is not meant to be shown as it stands.
  const detail = typeof data.detail === "string" ? data.detail : NOT_VALID;
  const refused = new ApiError(status, detail, fieldErrors(data.fields));
  const problems = problemsOf(data.problems);
  if (problems !== undefined) refused.problems = problems;
  return refused;
}

export async function api<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const headers: Record<string, string> = { Accept: "application/json" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (csrf !== undefined) headers["X-CSRF-Token"] = csrf;
  const response = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    ...(signal === undefined ? {} : { signal }),
  });
  if (response.status === 204) return undefined as T;

  let data: unknown;
  try {
    data = await response.json();
  } catch {
    data = undefined;
  }
  if (isRecord(data) && typeof data.csrf === "string") csrf = data.csrf;
  if (!response.ok) {
    if (response.status === 401 && !SIGN_IN.has(path)) signedOut?.();
    throw refusal(response.status, data);
  }
  return data as T;
}
