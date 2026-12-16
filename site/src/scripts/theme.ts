// The visitor's choice of theme, kept in this browser. The root's data-theme is set before the
// first paint by the inline script in the layout; this keeps the rest in step with it.

const KEY = "panoptes-site.theme";
type Theme = "light" | "dark";

const system = matchMedia("(prefers-color-scheme: dark)");

function chosen(): Theme | null {
  const value = document.documentElement.dataset.theme;
  return value === "light" || value === "dark" ? value : null;
}

function shown(): Theme {
  return chosen() ?? (system.matches ? "dark" : "light");
}

function apply(): void {
  const choice = chosen();
  // A media query that always or never matches makes the browser take the chosen take of each
  // picture, whatever the system says.
  const media = choice === "dark" ? "all" : choice === "light" ? "not all" : "(prefers-color-scheme: dark)";
  for (const source of document.querySelectorAll<HTMLSourceElement>("source[data-scheme=dark]")) {
    source.media = media;
  }
  const button = document.querySelector<HTMLButtonElement>("[data-theme-switch]");
  button?.setAttribute("aria-label", shown() === "dark" ? "Switch to the light theme" : "Switch to the dark theme");
}

document.querySelector("[data-theme-switch]")?.addEventListener("click", () => {
  const next: Theme = shown() === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try {
    localStorage.setItem(KEY, next);
  } catch {
    // Storage can be refused; the choice then lasts for this page only.
  }
  apply();
});

system.addEventListener("change", apply);
apply();
