// The classes the digests, sign-in, setup, the consent page and the screens
// of a hub that cannot answer were built from before the fresh design. None
// of those screens may carry one, so that none leans on a rule of the old
// stylesheet.

// What laid those screens out, and nothing else used.
export const OLD_FRAME = [
  "auth",
  "auth-col",
  "auth-brand",
  "auth-mark",
  "auth-card",
  "auth-notice",
  "auth-foot",
  "wordmark",
  "tagline",
  "linkbtn",
  "rule",
  "part",
  "lead",
  "narrow",
  "wide-narrow",
  "bare-bar",
  "bare-bar-in",
  "bare-label",
  "hub-down",
  "connect",
  "connect-facts",
  "client-id",
  "scopes",
  "setup",
  "setup-main",
  "setup-step",
  "setup-body",
  "setup-ways",
  "setup-group",
  "intro",
  "steps",
  "progress",
  "progress-label",
  "two",
  "qr",
  "host",
  "restore-summary",
  "restore-addresses",
  "digests",
  "digest-items",
  "digest-what",
  "digest-summary",
  "said",
];

// The old design's shared pieces, which the parts of the settings pages that
// a setup step shows still carry until their own step rebuilds them.
export const OLD_SHARED = [
  "panel",
  "surface",
  "headless",
  "body",
  "page-head",
  "crumbs",
  "panel-foot",
  "stack",
  "stack-sm",
  "muted",
  "meta",
  "empty",
  "actions",
  "notice",
  "go",
];

export function oldClassesIn(
  root: ParentNode = document,
  names: string[] = [...OLD_FRAME, ...OLD_SHARED],
): string[] {
  return names.filter((name) => root.querySelector(`.${name}`));
}
