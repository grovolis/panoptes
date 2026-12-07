// The theme the owner chose in this browser (Settings, Appearance), marked on
// the root before the first paint, so that the page never shows the other
// theme first. Nothing chosen leaves the page to follow the system.
// src/theme.ts does the same when the choice changes.
(function () {
  var theme = null;
  try {
    theme = window.localStorage.getItem("panoptes.theme");
  } catch {
    return;
  }
  if (theme !== "light" && theme !== "dark") return;
  document.documentElement.setAttribute("data-theme", theme);
  var scheme = document.querySelector('meta[name="color-scheme"]');
  if (scheme) scheme.setAttribute("content", theme);
  var frames = document.querySelectorAll(
    'meta[name="theme-color"][data-scheme]',
  );
  for (var i = 0; i < frames.length; i += 1) {
    frames[i].setAttribute(
      "media",
      frames[i].getAttribute("data-scheme") === theme ? "all" : "not all",
    );
  }
})();
