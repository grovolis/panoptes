# The Panoptes website

The public website at [panoptes.rovolis.net](https://panoptes.rovolis.net): one page that says what Panoptes is, shows it and tells a visitor how to run it. It is built with [Astro](https://astro.build/) to static files and is no part of the container image.

```sh
npm ci
npm run dev        # the site with hot reload
npm run build      # static files in dist/
npm test           # builds, then checks what was built
npm run typecheck
```

From the repository root, `make site` builds it, and `make typecheck` and `make test` include it.

## Where things are

- Every word of the home page is in `src/content.ts`. The version it shows is read from the repository's `pyproject.toml`.
- The screenshots come from `docs/images/`, the brand marks from `docs/brand/` and Red Hat Mono from `web/public/fonts/`. They are read where they are, so a screenshot retaken by `make screenshots` reaches the site with its next build. Red Hat Text and Display are the site's own, in `src/assets/fonts/` with their licence.
- On a phone the page has a shape of its own: shorter words (the `short` and `phone` entries in `src/content.ts`), the app's phone screenshots in a row to swipe, and lists where the desktop has tiles and a table.
- The page follows the visitor's light or dark setting, and the button in its navigation chooses one by hand, kept in that browser.
- It loads nothing from another origin and sets no cookies, and no script or style is written into a page. `public/_headers` gives a host that reads it (Cloudflare, Netlify) the security headers and long caching for the hashed files. `tests/built.test.mjs` holds the built pages to all of that, and to what a search engine is promised.
