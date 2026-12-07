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

// The day alone, always with its date, for what happens once a day.
export function dateOf(ms: number, now: number = Date.now()): string {
  const at = new Date(ms);
  const date = `${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
  if (at.getFullYear() === new Date(now).getFullYear()) return date;
  return `${date} ${String(at.getFullYear())}`;
}

const MONTH_NAMES = [
  "January",
  "February",
  "March",
  "April",
  "May",
  "June",
  "July",
  "August",
  "September",
  "October",
  "November",
  "December",
];

// The day written out in full, for a sentence: "17 November".
export function longDate(ms: number, now: number = Date.now()): string {
  const at = new Date(ms);
  const year =
    at.getFullYear() === new Date(now).getFullYear()
      ? ""
      : ` ${String(at.getFullYear())}`;
  return `${String(at.getDate())} ${MONTH_NAMES[at.getMonth()] ?? ""}${year}`;
}

// Written out in full, for a sentence: "17 November at 09:12".
export function dayAt(ms: number, now: number = Date.now()): string {
  const at = new Date(ms);
  return `${longDate(ms, now)} at ${two(at.getHours())}:${two(at.getMinutes())}`;
}

function day(at: Date, today: Date): string {
  if (at.toDateString() === today.toDateString()) return "";
  const date = `${String(at.getDate())} ${MONTHS[at.getMonth()] ?? ""}`;
  if (at.getFullYear() === today.getFullYear()) return `${date} `;
  return `${date} ${String(at.getFullYear())} `;
}

// To the millisecond, for log lines that arrive several in a second.
export function precise(ms: number, now: number = Date.now()): string {
  const at = new Date(ms);
  const time = `${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
  const millis = String(at.getMilliseconds()).padStart(3, "0");
  return `${day(at, new Date(now))}${time}.${millis}`;
}

// The local time as an <input type="datetime-local"> holds it, to the second.
export function localInput(ms: number): string {
  const at = new Date(ms);
  const date = `${String(at.getFullYear())}-${two(at.getMonth() + 1)}-${two(at.getDate())}`;
  return `${date}T${two(at.getHours())}:${two(at.getMinutes())}:${two(at.getSeconds())}`;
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

// The same interval in a sentence, as the frame says how often the hub reads.
export function everyWords(seconds: number): string {
  if (seconds >= 3600 && seconds % 3600 === 0) {
    return plural(seconds / 3600, "hour");
  }
  if (seconds >= 60 && seconds % 60 === 0) {
    return plural(seconds / 60, "minute");
  }
  return plural(seconds, "second");
}

// How long something has lasted, as the "Since" column shows it.
export function lasting(ms: number, now: number): string {
  const seconds = Math.max(0, Math.floor((now - ms) / 1000));
  if (seconds < 60) return `${String(seconds)} s`;
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${String(minutes)} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${String(hours)} h`;
  return `${String(Math.floor(hours / 24))} d`;
}

// A usual rate, given per hour, in the unit that keeps it a whole number.
export function rate(perHour: number | null): string {
  if (perHour === null) return "not known yet";
  if (perHour <= 0) return "none";
  if (perHour >= 1) return `about ${count(Math.round(perHour))} an hour`;
  const perDay = Math.round(perHour * 24);
  if (perDay < 1) return "less than 1 a day";
  return `about ${count(perDay)} a day`;
}

// Below this `usd` says "under", which already says it is not exact.
const NEGLIGIBLE_USD = 0.0001;

// The API's six-decimal dollar string. Under a cent the leading zeros would
// hide the figure, so it keeps two significant digits.
export function usd(text: string): string {
  const dollars = Number(text);
  if (!Number.isFinite(dollars) || dollars <= 0) return "$0.00";
  if (dollars < NEGLIGIBLE_USD) return "under $0.0001";
  if (dollars < 0.01) {
    return `$${dollars.toFixed(Math.ceil(-Math.log10(dollars)) + 1)}`;
  }
  return `$${dollars.toFixed(2)}`;
}

// An estimate's amount, with "about" unless the amount is already "under".
export function approx(text: string): string {
  const dollars = Number(text);
  const written = usd(text);
  return dollars > 0 && dollars < NEGLIGIBLE_USD ? written : `about ${written}`;
}

// A sum the hub says holds a call of unknown cost would read as a bill of
// less than it was, or of nothing.
export function costText(text: string, known: boolean): string {
  return known ? usd(text) : "cost unknown";
}

export function times(n: number): string {
  return n === 1 ? "once" : `${count(n)} times`;
}

// The browser's own midnight, which is where its "today" starts.
export function midnight(now: number): number {
  const day = new Date(now);
  day.setHours(0, 0, 0, 0);
  return day.getTime();
}

export function plural(n: number, one: string, many = `${one}s`): string {
  return `${count(n)} ${n === 1 ? one : many}`;
}

const KINDS: Record<string, string> = {
  docker_local: "docker",
  docker_agent: "docker",
  home_assistant: "Home Assistant",
};

const KIND_NAMES: Record<string, string> = {
  docker_local: "Docker",
  docker_agent: "Docker",
  home_assistant: "Home Assistant",
};

// A kind of source as a heading or a tag would name it.
export function kindName(kind: string): string {
  return KIND_NAMES[kind] ?? kind;
}

// As the hub names a source in its own sentences: "docker · nas".
export function sourceLabel(kind: string | undefined, name: string): string {
  if (kind === undefined) return name;
  const label = KINDS[kind] ?? kind;
  // A source left with the name of its kind is not named twice.
  return name === label ? name : `${label} · ${name}`;
}
