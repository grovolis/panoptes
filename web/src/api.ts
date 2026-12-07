import { forgetKept } from "./kept";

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

// Not async: a read the app makes lands in the same tick it always did.
function send(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body: unknown,
  signal: AbortSignal | undefined,
  accept: string,
): Promise<Response> {
  const headers: Record<string, string> = { Accept: accept };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (csrf !== undefined) headers["X-CSRF-Token"] = csrf;
  return fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
    ...(signal === undefined ? {} : { signal }),
  });
}

async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json();
  } catch {
    return undefined;
  }
}

function refused(path: string, response: Response, data: unknown): ApiError {
  if (response.status === 401 && !SIGN_IN.has(path)) {
    forgetKept();
    signedOut?.();
  }
  return refusal(response.status, data);
}

export async function api<T>(
  method: "GET" | "POST" | "PUT" | "PATCH" | "DELETE",
  path: string,
  body?: unknown,
  signal?: AbortSignal,
): Promise<T> {
  const response = await send(method, path, body, signal, "application/json");
  if (response.status === 204) return undefined as T;

  let data: unknown;
  try {
    data = await response.json();
  } catch {
    data = undefined;
  }
  if (isRecord(data) && typeof data.csrf === "string") {
    // Each session has its own token, so a new one is another session,
    // perhaps another account's, which must not see what this one read.
    if (csrf !== undefined && data.csrf !== csrf) forgetKept();
    csrf = data.csrf;
  }
  if (!response.ok) throw refused(path, response, data);
  return data as T;
}

// A file the hub sends, with the name it suggests: the one place that reads a
// response that is not JSON. A refusal is still the hub's JSON sentence.
export async function apiFile(
  method: "POST",
  path: string,
  body?: unknown,
): Promise<{ blob: Blob; filename: string | null }> {
  const response = await send(method, path, body, undefined, "*/*");
  if (!response.ok) throw refused(path, response, await readJson(response));
  const named = /filename="([^"\\]+)"/.exec(
    response.headers.get("Content-Disposition") ?? "",
  );
  return { blob: await response.blob(), filename: named?.[1] ?? null };
}
