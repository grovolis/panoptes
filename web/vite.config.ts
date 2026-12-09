import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync } from "node:fs";
import { join, relative, resolve } from "node:path";

import preact from "@preact/preset-vite";
import type { Plugin } from "vite";
import { defineConfig } from "vitest/config";

const WORKER = "sw";
const PUBLIC = resolve(import.meta.dirname, "public");

function publicFiles(dir: string): string[] {
  return readdirSync(dir)
    .filter((name) => !name.startsWith("."))
    .flatMap((name) => {
      const path = join(dir, name);
      return statSync(path).isDirectory() ? publicFiles(path) : [path];
    });
}

// Writes into the built service worker the files it keeps and a version that changes whenever
// any of them does, so that a browser installs the new worker after an upgrade and drops the old
// files. The scripts and styles are named by their content; the public files are not, so their
// bytes count towards the version.
function serviceWorker(): Plugin {
  return {
    name: "panoptes-service-worker",
    apply: "build",
    enforce: "post",
    generateBundle(_options, bundle) {
      const worker = bundle["sw.js"];
      if (worker?.type !== "chunk") {
        this.error("The build made no sw.js.");
      }
      const version = createHash("sha256");
      const built = Object.keys(bundle)
        .filter((name) => name !== "sw.js" && name !== "index.html")
        .filter((name) => !name.endsWith(".map"))
        .map((name) => `/${name}`);
      const kept = publicFiles(PUBLIC).map((path) => {
        version.update(readFileSync(path));
        return `/${relative(PUBLIC, path).split("\\").join("/")}`;
      });
      const files = [...built, ...kept].sort();
      version.update(files.join("\n"));
      const html = bundle["index.html"];
      if (html?.type === "asset") version.update(String(html.source));
      worker.code = worker.code
        .replaceAll("__PANOPTES_FILES__", JSON.stringify(files))
        .replaceAll(
          "__PANOPTES_VERSION__",
          JSON.stringify(version.digest("hex").slice(0, 16)),
        );
    },
  };
}

export default defineConfig({
  plugins: [preact(), serviceWorker()],
  build: {
    rolldownOptions: {
      input: {
        main: resolve(import.meta.dirname, "index.html"),
        [WORKER]: resolve(import.meta.dirname, "src/sw/worker.ts"),
      },
      output: {
        // At the root, so that it may look after every page of the app.
        entryFileNames: (chunk) =>
          chunk.name === WORKER ? "sw.js" : "assets/[name]-[hash].js",
      },
    },
  },
  server: {
    proxy: {
      "/api": "http://localhost:7266",
    },
  },
  test: {
    environment: "jsdom",
    setupFiles: ["./src/test-setup.ts"],
    unstubGlobals: true,
    // The stylesheet as text, for the tests of a rule that jsdom does not lay out.
    css: { include: [/style\.css\?raw$/] },
  },
});
