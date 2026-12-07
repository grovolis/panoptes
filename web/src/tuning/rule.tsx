import { Pattern } from "../pattern";
import { Link } from "../router";
import { type Named, on } from "./parts";

export type Rule = {
  id: number;
  kind: string;
  value: string;
  stream: Named | null;
  // The stream's host; null for a rule of every stream.
  host: string | null;
  note: string | null;
  created_ms: number;
  problem: string | null;
  issue: { id: number; title: string } | null;
  // The candidate lines it has ignored since `counted_from_ms`.
  matches: number;
  last_matched_ms: number | null;
  counted_from_ms: number;
};

const KINDS: Record<string, string> = {
  regex: "Pattern",
  stream: "Whole stream",
  fingerprint: "Issue pattern",
  title: "Line title",
};

export function kindWords(rule: Rule): string {
  return KINDS[rule.kind] ?? rule.kind;
}

export function ruleWhere(rule: Rule): string {
  return rule.stream === null
    ? "Every stream"
    : on(rule.stream.name, rule.host);
}

// What a rule is called where there is no room for what it matches.
export function describe(rule: Rule): string {
  if (rule.kind === "regex" || rule.kind === "title") return rule.value;
  if (rule.kind === "fingerprint" && rule.issue !== null) {
    return rule.issue.title;
  }
  return `for ${rule.stream?.name ?? "a stream"}`;
}

// What the rule matches. A pattern is the owner's own text and an issue's
// title comes from the logs, so each is set as text.
export function Matches(props: { rule: Rule }) {
  const { rule } = props;
  if (rule.kind === "regex") return <code class="tu-mono">{rule.value}</code>;
  if (rule.kind === "stream") return <span>Every line</span>;
  // Written as the title of an issue's lines, with its placeholders.
  if (rule.kind === "title") {
    return (
      <span class="tu-mono">
        <Pattern text={rule.value} />
      </span>
    );
  }
  if (rule.issue !== null) {
    return (
      <Link class="tu-mono" href={`/issues/${String(rule.issue.id)}`}>
        <Pattern text={rule.issue.title} />
      </Link>
    );
  }
  return <span>The pattern of an issue no longer kept</span>;
}
