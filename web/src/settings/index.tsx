import { Link } from "../router";

// Only the pages that exist; each one adds its row when it arrives.
const PAGES: { title: string; href: string; sentence: string }[] = [
  {
    title: "Model providers",
    href: "/settings/model",
    sentence:
      "The model that assesses issues and writes the digest, and its key.",
  },
  {
    title: "Volume and privacy",
    href: "/settings/volume",
    sentence: "How much is sent to the model, and what is hidden from it.",
  },
  {
    title: "Watching",
    href: "/settings/watching",
    sentence: "How logs are read and when a problem becomes an issue.",
  },
  {
    title: "Account and security",
    href: "/settings/account",
    sentence: "Change the password, make new recovery codes or sign out.",
  },
];

export function SettingsIndex() {
  return (
    <nav class="panel" aria-label="Settings pages">
      <ul class="settings-index">
        {PAGES.map((page) => (
          <li key={page.href}>
            <Link href={page.href}>{page.title}</Link>
            <p class="muted">{page.sentence}</p>
          </li>
        ))}
      </ul>
    </nav>
  );
}
