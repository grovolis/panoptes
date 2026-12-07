// The owner's theme, kept in this browser only, since a theme belongs to a
// screen and not to the hub: nothing of it is sent there. Absent means
// Automatic. `public/theme.js` applies the same on every load, before the
// first paint; theme.test.ts holds the two to the same result.
export type Theme = "auto" | "light" | "dark";

export const THEME_KEY = "panoptes.theme";

// Storage can be refused (a private window, a blocked site), and then the
// page is Automatic.
export function storedTheme(): Theme {
  try {
    const value = window.localStorage.getItem(THEME_KEY);
    return value === "light" || value === "dark" ? value : "auto";
  } catch {
    return "auto";
  }
}

export function chooseTheme(theme: Theme) {
  try {
    if (theme === "auto") window.localStorage.removeItem(THEME_KEY);
    else window.localStorage.setItem(THEME_KEY, theme);
  } catch {
    // Not kept, but still applied to this page.
  }
  applyTheme(theme);
}

function applyTheme(theme: Theme) {
  const root = document.documentElement;
  if (theme === "auto") root.removeAttribute("data-theme");
  else root.setAttribute("data-theme", theme);
  document
    .querySelector('meta[name="color-scheme"]')
    ?.setAttribute("content", theme === "auto" ? "light dark" : theme);
  // The browser's frame takes the page colour of the theme on show.
  for (const meta of document.querySelectorAll<HTMLMetaElement>(
    'meta[name="theme-color"][data-scheme]',
  )) {
    const scheme = meta.dataset.scheme ?? "";
    meta.setAttribute(
      "media",
      theme === "auto"
        ? `(prefers-color-scheme: ${scheme})`
        : scheme === theme
          ? "all"
          : "not all",
    );
  }
}
