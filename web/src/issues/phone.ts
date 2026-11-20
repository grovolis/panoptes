import { useEffect, useState } from "preact/hooks";

// The stylesheet's phone width, below which the list is laid out as a column.
export const PHONE = "(max-width: 719px)";

function matches(): boolean {
  return typeof window.matchMedia === "function"
    ? window.matchMedia(PHONE).matches
    : false;
}

// Whether the list is on a phone's width. A phone's row and head are built
// apart from the desktop's, since their parts are in another order, so this
// is read as the page is drawn rather than left to the stylesheet alone.
export function usePhone(): boolean {
  const [phone, setPhone] = useState(matches);
  useEffect(() => {
    if (typeof window.matchMedia !== "function") return;
    const query = window.matchMedia(PHONE);
    const change = () => {
      setPhone(query.matches);
    };
    change();
    query.addEventListener("change", change);
    return () => {
      query.removeEventListener("change", change);
    };
  }, []);
  return phone;
}
