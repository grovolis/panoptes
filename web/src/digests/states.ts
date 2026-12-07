import type { Kind } from "../ui";

type Shown = [Kind, string];

const DELIVERED: Record<string, Shown> = {
  sent: ["ok", "Sent"],
  failed: ["needs", "Failed"],
  pending: ["quiet", "Waiting"],
  logged: ["aside", "Logged (dry run)"],
  none: ["aside", "Not sent"],
};

const CATEGORIES: Record<string, string> = {
  new: "New",
  worse: "Worse",
  open: "Still open",
  fixed: "Fixed",
};

export function deliveredState(delivered: string): Shown {
  return Object.hasOwn(DELIVERED, delivered)
    ? (DELIVERED[delivered] as Shown)
    : ["quiet", delivered];
}

// The word is the item's category. The mark says what the item asked of the
// owner when the digest was made: amber unless its verdict was that it could
// wait for the digest, or be ignored.
export function itemState(category: string, severity: string | null): Shown {
  if (!Object.hasOwn(CATEGORIES, category)) return ["quiet", category];
  const word = CATEGORIES[category] as string;
  if (category === "fixed") return ["resolved", word];
  if (severity === "digest" || severity === "ignore") return ["ongoing", word];
  return ["needs", word];
}
