const MONTHS = [
  "Jan",
  "Feb",
  "Mar",
  "Apr",
  "May",
  "Jun",
  "Jul",
  "Aug",
  "Sep",
  "Oct",
  "Nov",
  "Dec",
];

export function ago(ms: number, now: number): string {
  const seconds = Math.floor((now - ms) / 1000);
  if (seconds < 1) return "just now";
  if (seconds < 60) return `${String(seconds)} s ago`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${String(minutes)} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${String(hours)} h ago`;
  return `${String(Math.floor(hours / 24))} d ago`;
}

function two(n: number): string {
  return String(n).padStart(2, "0");
}

// Built by hand rather than with Intl, whose en-GB month names have changed
// between versions ("Sep" and "Sept").
export function clock(ms: number, now: number = Date.now()): string {
  const at = new Date(ms);
  const today = new Date(now);
  const time = `${two(at.getHours())}:${two(at.getMinutes())}`;
  if (at.toDateString() === today.toDateString()) return time;
  const day = `${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
  if (at.getFullYear() === today.getFullYear()) return `${day} ${time}`;
  return `${day} ${String(at.getFullYear())} ${time}`;
}

export function count(n: number): string {
  return n.toLocaleString("en-GB");
}

export function every(seconds: number): string {
  if (seconds >= 3600 && seconds % 3600 === 0) {
    return `${String(seconds / 3600)} h`;
  }
  if (seconds >= 60 && seconds % 60 === 0) return `${String(seconds / 60)} min`;
  return `${String(seconds)} s`;
}
