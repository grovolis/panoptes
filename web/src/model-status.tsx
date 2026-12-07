import { Link } from "./router";

export type ModelStatus = {
  state: "on" | "off" | "dry_run" | "failing";
  reason: string | null;
  sentence: string | null;
  preset: string | null;
  model: string | null;
  priced: boolean;
  last_error: { kind: string; sentence: string; at_ms: number } | null;
};

const PROVIDERS = { name: "Model providers", href: "/settings/model" };
const SPENDING = { name: "Spending", href: "/settings/spending" };
const DRY_RUN = { name: "Dry run", href: "/settings/dry-run" };

// Where the owner can put right why the model is not used. The state decides
// for a provider that failed or a dry run, which have no gate reason of their
// own; a refused reservation is put right under the caps.
export function modelFix(
  status: ModelStatus,
): { name: string; href: string } | null {
  if (status.state === "failing") {
    return status.last_error?.kind === "capped" ? SPENDING : PROVIDERS;
  }
  if (status.state === "dry_run") return DRY_RUN;
  switch (status.reason) {
    case "no_provider":
    case "no_key":
    case "unreadable_key":
      return PROVIDERS;
    case "capped":
    case "needs_price":
      return SPENDING;
    case "dry_run":
      return DRY_RUN;
    default:
      return null;
  }
}

export function ModelLine(props: { status: ModelStatus }) {
  const { status } = props;
  if (status.state === "on" || status.sentence === null) return null;
  const link = modelFix(status);
  return (
    <p class="muted model-line">
      {status.sentence}
      {link !== null && (
        <>
          {" "}
          <Link href={link.href}>{link.name}</Link>
        </>
      )}
    </p>
  );
}
