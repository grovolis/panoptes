import { Link } from "../router";

export const PAGES: { title: string; href: string; sentence: string }[] = [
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
    title: "Spending",
    href: "/settings/spending",
    sentence: "This month's spend and the caps.",
  },
  {
    title: "Notifications",
    href: "/settings/notifications",
    sentence: "Where alerts, the digest and system notices go, and when.",
  },
  {
    title: "Heartbeat",
    href: "/settings/heartbeat",
    sentence: "Let an outside monitor know the hub is running.",
  },
  {
    title: "Dry run",
    href: "/settings/dry-run",
    sentence: "See what would be sent to the model without sending it.",
  },
  {
    title: "Watching",
    href: "/settings/watching",
    sentence: "How logs are read and when a problem becomes an issue.",
  },
  {
    title: "Diagnostics",
    href: "/settings/diagnostics",
    sentence:
      "Recent runs, the provider's last error, the heartbeat, deliveries and the noise figures.",
  },
  {
    title: "Rebuild",
    href: "/settings/rebuild",
    sentence: "Export this hub's configuration, to set up a new hub from it.",
  },
  {
    title: "Account and security",
    href: "/settings/account",
    sentence:
      "Change the password, manage passkeys, make new recovery codes or sign out.",
  },
  {
    title: "Access",
    href: "/settings/access",
    sentence: "Tokens and connected assistants, and what each may do.",
  },
];

export function SettingsIndex() {
  return (
    <nav class="panel surface" aria-label="Settings pages">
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
