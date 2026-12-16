// The theme the visitor chose in this browser, marked on the root before the first paint, so
// that the page never shows the other one first. A file of its own, not a script in the page,
// so that the policy in _headers can refuse every inline script. src/scripts/theme.ts keeps the
// rest in step when the choice changes.
(function () {
  try {
    var theme = localStorage.getItem("panoptes-site.theme");
    if (theme === "light" || theme === "dark") document.documentElement.dataset.theme = theme;
  } catch (e) {
    // Storage can be refused; the page then follows the system.
  }
})();
