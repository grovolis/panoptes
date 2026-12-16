import sitemap from "@astrojs/sitemap";
import { defineConfig } from "astro/config";

export default defineConfig({
  site: "https://panoptes.rovolis.net",
  integrations: [sitemap()],
  // The stylesheet stays a file, never written into the page, so that the policy in
  // public/_headers can refuse inline styles.
  build: { inlineStylesheets: "never" },
  vite: {
    // The screenshots, the brand marks and the fonts are read where the repository keeps them
    // (docs/ and web/), so that the site cannot drift from the app it describes.
    server: { fs: { allow: [".."] } },
    // The tab icon stays a file of its own with an address, where a small one would otherwise be
    // written into the page.
    build: { assetsInlineLimit: 0 },
  },
});
