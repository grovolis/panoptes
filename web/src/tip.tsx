import { useEffect } from "preact/hooks";

import { usePath } from "./router";

// The words of whatever carries `data-tip`, shown above it while it is
// pointed at or holds the keyboard's focus. One listener for the whole app,
// mounted once in App, so that a strip of hundreds of cells adds none. The
// words are set as text, and hidden from a screen reader, which has them from
// the element's own name.
export function Tips() {
  const path = usePath();
  useEffect(() => {
    let tip: HTMLElement | null = null;

    function hide() {
      tip?.remove();
      tip = null;
    }

    function show(event: Event) {
      hide();
      const target = event.target;
      if (!(target instanceof Element)) return;
      const owner = target.closest<HTMLElement>("[data-tip]");
      const words = owner?.dataset.tip;
      if (owner === null || words === undefined || words === "") return;
      tip = document.createElement("div");
      tip.className = "tip";
      tip.setAttribute("aria-hidden", "true");
      tip.textContent = words;
      document.body.appendChild(tip);
      const at = owner.getBoundingClientRect();
      const own = tip.getBoundingClientRect();
      const left = at.left + at.width / 2 - own.width / 2;
      const room = window.innerWidth - own.width - 8;
      tip.style.left = `${String(Math.max(8, Math.min(room, left)))}px`;
      // Under it when there is no room above.
      const above = at.top - own.height - 8;
      tip.style.top = `${String(above < 8 ? at.bottom + 8 : above)}px`;
    }

    function onKey(event: KeyboardEvent) {
      if (event.key === "Escape") hide();
    }

    document.addEventListener("mouseover", show);
    document.addEventListener("focusin", show);
    document.addEventListener("focusout", hide);
    document.addEventListener("keydown", onKey);
    // The words would otherwise stay where the cell was.
    window.addEventListener("scroll", hide, true);
    return () => {
      hide();
      document.removeEventListener("mouseover", show);
      document.removeEventListener("focusin", show);
      document.removeEventListener("focusout", hide);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", hide, true);
    };
    // A page that changes under a tip takes it along: a finger that tapped a
    // link never leaves it, as a pointer does.
  }, [path]);
  return null;
}
