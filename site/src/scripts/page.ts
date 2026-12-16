// The page's small behaviours: the phone's menu, copying the quick start, and the tour's tabs.

const menu = document.querySelector<HTMLDetailsElement>("details.menu");
// A link in the menu leads to a part of this page, so the menu would otherwise stay open over it.
menu?.addEventListener("click", (event) => {
  if ((event.target as Element).closest("a")) menu.open = false;
});
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && menu?.open) {
    menu.open = false;
    menu.querySelector("summary")?.focus();
  }
});

for (const button of document.querySelectorAll<HTMLButtonElement>("[data-copy]")) {
  // Clipboard access is missing on plain HTTP and in some embedded views; the button is then
  // left out rather than shown doing nothing.
  if (!navigator.clipboard) continue;
  button.hidden = false;
  button.addEventListener("click", async () => {
    const text = button.parentElement?.querySelector("code")?.textContent ?? "";
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      return;
    }
    button.textContent = "Copied";
    setTimeout(() => (button.textContent = "Copy"), 1600);
  });
}

// A phone cannot run the quick start, so it is offered a way to get the page to a computer:
// the system's own share sheet, where the browser has one.
for (const button of document.querySelectorAll<HTMLButtonElement>("[data-share]")) {
  if (!navigator.share) continue;
  button.hidden = false;
  button.addEventListener("click", () => {
    // Refused or dismissed, the sheet simply closes; there is nothing to report.
    navigator.share({ title: document.title, url: location.origin + location.pathname }).catch(() => {});
  });
}

for (const box of document.querySelectorAll<HTMLElement>("[data-tabs]")) {
  const tabs = [...box.querySelectorAll<HTMLButtonElement>("[role=tab]")];
  const panels = [...box.querySelectorAll<HTMLElement>("[role=tabpanel]")];

  const select = (tab: HTMLButtonElement, focus: boolean) => {
    for (const other of tabs) {
      const on = other === tab;
      other.setAttribute("aria-selected", String(on));
      other.tabIndex = on ? 0 : -1;
    }
    for (const panel of panels) panel.hidden = panel.id !== tab.getAttribute("aria-controls");
    if (focus) tab.focus();
  };

  for (const [index, tab] of tabs.entries()) {
    tab.addEventListener("click", () => select(tab, false));
    tab.addEventListener("keydown", (event) => {
      const step = { ArrowDown: 1, ArrowRight: 1, ArrowUp: -1, ArrowLeft: -1 }[event.key];
      const target =
        event.key === "Home" ? tabs[0] : event.key === "End" ? tabs[tabs.length - 1] : step ? tabs[(index + step + tabs.length) % tabs.length] : undefined;
      if (!target) return;
      event.preventDefault();
      select(target, true);
    });
  }
}
