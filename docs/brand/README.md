# Panoptes brand kit

Log-eye mark, Graphite palette, Geist Bold wordmark (outlined, so no font is needed to display it).

## Folders

- `svg/` — vector masters
  - `mark-*.svg` — symbol only (ink for light backgrounds, night-ink for dark)
  - `mark-attention-*.svg` — symbol with the amber centre (attention state only)
  - `mark-currentcolor.svg` — inherits CSS `color`; use inline in the site
  - `lockup-*.svg` — symbol + wordmark
  - `wordmark-*.svg` — wordmark only
  - `app-icon-*.svg` — rounded-square app icons
- `favicon/` — copy these to the site root
- `png/` — raster exports (1024 px marks, 2000 px lockups, app icons, social image); `social-preview-1280x640.png` is the GitHub repository's social preview, set by hand in the repository's settings
- `colors.css` — palette as CSS custom properties

## Favicon markup

```html
<link rel="icon" href="/favicon.ico" sizes="48x48">
<link rel="icon" href="/favicon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="/apple-touch-icon.png">
<link rel="manifest" href="/site.webmanifest">
<meta name="theme-color" content="#0a0b0d">
<meta property="og:image" content="/og-image-1200x630.png">
```

Swap in `favicon-attention.svg` / `.ico` when something needs attention.

## Rules

- Amber (#f5a524) is the signal colour: attention state only, never in the permanent logo.
- Below 48 px use the simplified favicon drawing, not the full mark.
- Wordmark: Geist 700, letter-spacing -0.035em. Geist is licensed under the SIL Open Font License.
