import { createContext } from "preact";
import { useContext, useEffect, useState } from "preact/hooks";

// The stylesheet's phone width, below which the list is laid out as a column.
export const PHONE = "(max-width: 719px)";

// The list's own reading of the width, given to its rows so that a long list
// holds one listener rather than one for each row.
export const OnPhone = createContext<boolean | null>(null);

function matches(): boolean {
  return typeof window.matchMedia === "function"
    ? window.matchMedia(PHONE).matches
    : false;
}

function useWidth(on: boolean): boolean {
  const [phone, setPhone] = useState(() => on && matches());
  useEffect(() => {
    if (!on || typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(PHONE);
    const change = () => {
      setPhone(query.matches);
    };
    change();
    query.addEventListener("change", change);
    return () => {
      query.removeEventListener("change", change);
    };
  }, [on]);
  return phone;
}

// Whether the list is on a phone's width. A phone's row and head are built
// apart from the desktop's, since their parts are in another order, so this
// is read as the page is drawn rather than left to the stylesheet alone.
// Inside the list it is the list's reading; on its own it reads the width.
export function usePhone(): boolean {
  const given = useContext(OnPhone);
  const own = useWidth(given === null);
  return given ?? own;
}
