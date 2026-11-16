import preact from "@preact/preset-vite";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [preact()],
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
