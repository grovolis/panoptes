import { createHash } from "node:crypto";
import { readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { extname, join, relative, resolve } from "node:path";
import { brotliCompressSync, constants, gzipSync } from "node:zlib";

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

// Text that compresses; images and fonts are compressed already.
const COMPRESSED = new Set([".js", ".css", ".svg", ".json", ".txt", ".map"]);

// Writes a brotli and a gzip copy beside each of the built scripts and styles,
// once at build time and at the strongest setting, so that the hub serves the
// smaller copy a browser accepts without compressing anything as it answers.
// After the bundle is written, so that the service worker's list holds only
// the files a browser asks for by name.
function precompressed(): Plugin {
  let assets: string | null = null;
  return {
    name: "panoptes-precompressed",
    apply: "build",
    configResolved(config) {
      // A build kept in memory, as the size test's, writes no copies.
      assets = config.build.write
        ? resolve(config.root, config.build.outDir, config.build.assetsDir)
        : null;
    },
    closeBundle() {
      if (assets === null) return;
      for (const name of readdirSync(assets)) {
        if (!COMPRESSED.has(extname(name))) continue;
        const path = join(assets, name);
        const bytes = readFileSync(path);
        const br = brotliCompressSync(bytes, {
          params: {
            [constants.BROTLI_PARAM_QUALITY]: constants.BROTLI_MAX_QUALITY,
            [constants.BROTLI_PARAM_SIZE_HINT]: bytes.length,
          },
        });
        const gz = gzipSync(bytes, { level: constants.Z_BEST_COMPRESSION });
        // A copy no smaller than the file would only cost the hub a look.
        if (br.length < bytes.length) writeFileSync(`${path}.br`, br);
        if (gz.length < bytes.length) writeFileSync(`${path}.gz`, gz);
      }
    },
  };
}

export default defineConfig({
  plugins: [preact(), serviceWorker(), precompressed()],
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
