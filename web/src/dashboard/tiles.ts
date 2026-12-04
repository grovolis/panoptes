function firstOf(part: string): string {
  return Array.from(part)[0] ?? "";
}

// What a host's tile shows: the first letters of its first two words, or the
// first two characters of a name in one word. A numbered host (web-10,
// docker-host-02) takes the last digit of its number in place of the second,
// so that the hosts of one row tell apart. A name is the owner's, so it can be
// anything, down to nothing a tile could show.
export function hostInitials(name: string): string {
  const parts = name
    .split(/[\s\-_.]+/)
    .map((p) => p.replace(/[^\p{L}\p{N}]/gu, ""))
    .filter((p) => p !== "");
  const [first, second] = parts;
  if (first === undefined) return "?";
  const last = parts[parts.length - 1] ?? "";
  if (parts.length >= 2 && /^\d+$/.test(last)) {
    return (firstOf(first) + last.slice(-1)).toUpperCase();
  }
  const letters =
    second === undefined
      ? Array.from(first).slice(0, 2).join("")
      : firstOf(first) + firstOf(second);
  return letters.toUpperCase();
}
