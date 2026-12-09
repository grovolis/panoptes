// What the service worker does with each request and each push, kept apart from the worker so
// that the tests can reach it. The worker keeps only the app's own files: never an answer of
// the hub's, which holds what was read from logs and stays in memory only (`kept.ts`).

export const CACHE_PREFIX = "panoptes-";

// Paths that belong to the hub and to programs, never to the app.
const HUB_ROOTS = ["/api/", "/mcp", "/oauth/", "/.well-known/"];

export type Handling = "file" | "page" | null;

export function handling(
  url: URL,
  origin: string,
  method: string,
  navigate: boolean,
  files: ReadonlySet<string>,
): Handling {
  if (method !== "GET" || url.origin !== origin) return null;
  if (HUB_ROOTS.some((root) => url.pathname.startsWith(root))) return null;
  // A file that names itself by its content, or one of the app's few others, from the cache.
  if (files.has(url.pathname) && url.search === "") return "file";
  // A page from the hub while it answers, and the app's own page while it does not, so that
  // the app opens and says that the hub cannot be reached.
  if (navigate) return "page";
  return null;
}

export type Shown = { title: string; body: string; path: string };

const FALLBACK: Shown = {
  title: "Panoptes",
  body: "Something needs your attention.",
  path: "/",
};

// A path on the app's own address, and nothing that could leave it.
export function safePath(value: unknown): string {
  if (typeof value !== "string") return "/";
  if (
    !value.startsWith("/") ||
    value.startsWith("//") ||
    value.includes("\\")
  ) {
    return "/";
  }
  return value;
}

// What a push says, read as the hub writes it. A browser that shows nothing for a push may
// stop delivering them, so anything unreadable is still shown, in the app's own words.
export function shown(data: unknown): Shown {
  if (typeof data !== "object" || data === null) return FALLBACK;
  const found = data as Record<string, unknown>;
  const title = typeof found.title === "string" ? found.title : "";
  const body = typeof found.body === "string" ? found.body : "";
  if (title === "" && body === "") return FALLBACK;
  return {
    title: title === "" ? FALLBACK.title : title,
    body,
    path: safePath(found.path),
  };
}
