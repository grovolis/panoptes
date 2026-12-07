// The owner's own words for why, kept in the issue's history. The hub takes
// no longer a reason, and none at all when the field is left empty.
export const MAX_REASON = 300;

export function reasonOf(value: string): string | undefined {
  const text = value.trim();
  return text === "" ? undefined : text;
}
