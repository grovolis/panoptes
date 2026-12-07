export type Group =
  | "The model"
  | "Telling you"
  | "Watching"
  | "Access"
  | "The hub"
  | "This browser";

// The groups of the side list, in its order.
export const GROUPS: Group[] = [
  "The model",
  "Telling you",
  "Watching",
  "Access",
  "The hub",
  // What is kept in this browser and not by the hub.
  "This browser",
];

// Status, the first of the side list, is Settings's own address and belongs
// to no group.
export const STATUS = { name: "Status", href: "/settings" };

export type SettingsPage = {
  title: string;
  href: string;
  sentence: string;
  group: Group;
};

// The hub's own sentences and the documentation name a page by its title
// ("Settings, Model providers"), so a title changes there too or not at all.
export const PAGES: SettingsPage[] = [
  {
    title: "Model providers",
    href: "/settings/model",
    sentence:
      "The model that assesses issues and writes the digest, and its key.",
    group: "The model",
  },
  {
    title: "Volume and privacy",
    href: "/settings/volume",
    sentence: "How much is sent to the model, and what is hidden from it.",
    group: "The model",
  },
  {
    title: "Spending",
    href: "/settings/spending",
    sentence: "This month's spend and the caps.",
    group: "The model",
  },
  {
    title: "Dry run",
    href: "/settings/dry-run",
    sentence: "See what would be sent to the model without sending it.",
    group: "The model",
  },
  {
    title: "Notifications",
    href: "/settings/notifications",
    sentence: "Where alerts, the digest and system notices go, and when.",
    group: "Telling you",
  },
  {
    title: "Heartbeat",
    href: "/settings/heartbeat",
    sentence: "Let an outside monitor know the hub is running.",
    group: "Telling you",
  },
  {
    title: "Watching",
    href: "/settings/watching",
    sentence: "How logs are read and when a problem becomes an issue.",
    group: "Watching",
  },
  {
    title: "Account and security",
    href: "/settings/account",
    sentence:
      "Change the password, manage passkeys, make new recovery codes or sign out.",
    group: "Access",
  },
  {
    title: "Access",
    href: "/settings/access",
    sentence: "Tokens and connected assistants, and what each may do.",
    group: "Access",
  },
  {
    title: "Diagnostics",
    href: "/settings/diagnostics",
    sentence:
      "Recent runs, the provider's last error, the heartbeat, deliveries and the noise figures.",
    group: "The hub",
  },
  {
    title: "Rebuild",
    href: "/settings/rebuild",
    sentence: "Export this hub's configuration, to set up a new hub from it.",
    group: "The hub",
  },
  {
    title: "Appearance",
    href: "/settings/appearance",
    sentence: "Light, dark or as the system is, in this browser.",
    group: "This browser",
  },
];

export function pagesOf(group: Group): SettingsPage[] {
  return PAGES.filter((page) => page.group === group);
}
