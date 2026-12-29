import { gzipSync } from "node:zlib";

import { build, type Rolldown } from "vite";
import { expect, test } from "vitest";

// What a first load fetches before anything is drawn: the entry and the chunks it imports, in
// bytes once gzipped, as the hub sends them at the least. The pages are built apart (`pages.ts`)
// and stay out of it; a page imported from the frame again would bring its code back into every
// first load. Set at the size after the pages were split, 35.6 kB, with a tenth to spare.
// The same build comes out about 50 bytes larger on CI's Linux than on macOS,
// so the limit keeps enough room above either figure to hold on both.
const FIRST_LOAD_GZIPPED = 39_200;

test("the first load stays small", { timeout: 60_000 }, async () => {
  // Built as `npm run build` builds it, not as the tests run: Vite takes the
  // environment's NODE_ENV, which under the tests keeps the code for
  // development in.
  const environment = process.env.NODE_ENV;
  process.env.NODE_ENV = "production";
  let built: Awaited<ReturnType<typeof build>>;
  try {
    built = await build({
      root: import.meta.dirname,
      logLevel: "silent",
      build: { write: false },
    });
  } finally {
    process.env.NODE_ENV = environment;
  }
  const outputs = (
    Array.isArray(built) ? built : [built]
  ) as Rolldown.RolldownOutput[];
  const chunks = new Map(
    outputs
      .flatMap((output) => output.output)
      .filter((file) => file.type === "chunk")
      .map((chunk) => [chunk.fileName, chunk]),
  );
  const entry = [...chunks.values()].find(
    (chunk) => chunk.isEntry && chunk.name === "main",
  );
  expect(entry).toBeDefined();
  const first = new Set<string>();
  const visit = (name: string) => {
    if (first.has(name)) return;
    first.add(name);
    for (const imported of chunks.get(name)?.imports ?? []) visit(imported);
  };
  visit(entry?.fileName ?? "");
  const gzipped = [...first].reduce(
    (sum, name) => sum + gzipSync(chunks.get(name)?.code ?? "").length,
    0,
  );
  expect(gzipped).toBeLessThan(FIRST_LOAD_GZIPPED);
  // The pages are loaded apart from it.
  expect(chunks.size).toBeGreaterThan(first.size + 5);
});
