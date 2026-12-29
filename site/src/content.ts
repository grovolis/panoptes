// Every word the home page says, in the order it says it. The figures are the made-up hub's
// (tests/scene.py), as the screenshots show them; change them together. A `short` or `phone`
// entry is what a phone shows in place of the fuller text beside it: the page is laid out
// again there, and reads shorter.

import pyproject from "../../pyproject.toml?raw";

export const links = {
  demo: "https://demo-panoptes.rovolis.net",
  repo: "https://github.com/grovolis/panoptes",
  docs: "https://github.com/grovolis/panoptes#going-further",
  changelog: "https://github.com/grovolis/panoptes/blob/main/CHANGELOG.md",
  discussions: "https://github.com/grovolis/panoptes/discussions",
  maker: "https://rovolis.net/",
  makerGitHub: "https://github.com/grovolis",
  security: "https://github.com/grovolis/panoptes/blob/main/SECURITY.md",
  licence: "https://github.com/grovolis/panoptes/blob/main/LICENSE",
  doc: (name: string) => `https://github.com/grovolis/panoptes/blob/main/docs/${name}.md`,
};

/** The hub's version, from the package it is released as. */
export const version = /^version = "([^"]+)"/m.exec(pyproject)?.[1] ?? "";

export const meta = {
  title: "Panoptes: self-hosted log watcher for Docker and Home Assistant",
  description:
    "Panoptes reads the logs of your Docker hosts and Home Assistant, decides with a language model what matters, and alerts you only when something needs your attention.",
};

export const hero = {
  tag: "Self-hosted log watcher for home labs",
  heading: "A quiet watchman for your home lab.",
  lede: "Panoptes is a self-hosted log watcher for Docker hosts and Home Assistant. It reads the logs and health of everything you run, decides with a language model what matters, and sends an alert or a daily digest only when something needs your attention.",
  short: "It reads the logs of your Docker hosts and Home Assistant, and tells you only when something needs your attention.",
  primary: "Try the live demo",
  secondary: "Install with Docker Compose",
  phoneSecondary: "See how it works",
  shotAlt: "The Issues page of the Panoptes web app, with one issue that needs the owner.",
  phoneAlt: "Today on a phone: one thing needs you, a disk nearly full, with the next step.",
};

export const funnel = {
  steps: [
    { figure: "90,979", label: "lines read" },
    { figure: "4,589", label: "worth a look" },
    { figure: "1,071", label: "new or changed" },
    { figure: "357", label: "patterns sent to the model" },
    { figure: "104", label: "worth telling you" },
    { figure: "1", label: "alert sent", hot: true },
  ],
  note: "One quiet day on the demo's made-up hub. The model cost $0.11.",
};

export type IconName = "moon" | "layers" | "key" | "lock" | "sliders" | "bell";

export const features = {
  kicker: "Why Panoptes",
  heading: "Things in a home lab break quietly.",
  lede: "An upgrade lands, something stops working, and the only clue sits in one container's log until someone notices days later. Panoptes reads everything and reports what matters, with the likely cause and the next step.",
  items: [
    {
      icon: "moon",
      title: "Quiet by default",
      short: "A quiet day sends nothing.",
      text: "A quiet day sends nothing. An alert comes within minutes of a new or worsening problem, and a daily digest covers the rest.",
    },
    {
      icon: "layers",
      title: "Problems, not lines",
      short: "One issue for each real problem, told once.",
      text: "Lines that differ only in a value become one issue, issues that began together are told as one story, and a problem is reported again only if it gets worse or comes back.",
    },
    {
      icon: "key",
      title: "Your model, your keys",
      short: "A cloud model or a local one, under a monthly cap.",
      text: "Anthropic, any OpenAI-compatible provider, or a local model through Ollama, LM Studio, llama.cpp or vLLM, with a monthly spending cap.",
    },
    {
      icon: "lock",
      title: "Read-only",
      short: "It never writes to what it watches.",
      text: "Panoptes never writes to what it watches. Docker is read with GET only, other hosts through a small read-only agent, and Home Assistant through read-only calls.",
    },
    {
      icon: "sliders",
      title: "It learns from you",
      short: "Each night it suggests, and you decide.",
      text: "Each night it proposes ignore rules, routines, quiet hours and facts from what it saw and what you did with its verdicts, and waits for you to accept them. Tell it what it should have told you, and how often, and it learns from that too.",
    },
    {
      icon: "bell",
      title: "Wherever you are",
      short: "Email, Pushover, ntfy, Telegram, or the web app itself.",
      text: "Alerts go through Apprise to email, Pushover, ntfy, Telegram and many more, or arrive as notifications from the installable web app.",
    },
  ] satisfies { icon: IconName; title: string; short: string; text: string }[],
};

export type Screen = "today" | "issues" | "logs" | "hosts" | "tuning";

export const tour = {
  kicker: "A tour",
  heading: "Every page opens with the answer.",
  lede: "The charts, tables and raw lines sit beneath it, for when you want to check its work.",
  label: "Pages of the web app",
  phoneLabel: "Pages of the web app, on a phone",
  phoneHint: "Swipe to see each page as it looks on a phone.",
  first: "issues" as Screen,
  pages: [
    {
      screen: "today",
      name: "Today",
      title: "one sentence, then the evidence",
      text: "Today opens with whether anything needs you, and whether Panoptes itself is working. On a quiet day it lists what it handled without you, and shows what the day's lines narrowed to and what the model cost.",
      alt: "Today on a quiet day: nothing needs you, every host was read, the findings are judged and messages get through.",
      phoneAlt: "Today on a phone: one thing needs you, a disk nearly full.",
    },
    {
      screen: "issues",
      name: "Issues",
      title: "one row for each real problem",
      text: "An issue opens beside the list with the model's assessment: what happened, the likely cause and the next step. Before you ignore one, it shows what suggests there is more to it. Once you resolve one, note what fixed it, and see whether the fix has held.",
      alt: "The Issues page with a disk's issue open beside the list: the assessment, the next step and what Panoptes suggests.",
      phoneAlt: "An issue on a phone: the disk nearly full, what happened and what to do.",
    },
    {
      screen: "logs",
      name: "Logs",
      title: "what became of every line",
      text: "Beside each line: ignored by one of your rules, seen before, new and judged harmless, or part of an issue. Redacted on the hub, and never stored.",
      alt: "The Logs page: the last hour of one service, each line with what became of it.",
      phoneAlt: "The Logs page on a phone: the last hour of one service, its repeated lines folded together.",
    },
    {
      screen: "hosts",
      name: "Hosts",
      title: "everything watched, host by host",
      text: "Every host and service with its last 24 hours, 7 days or 30 days, what changed there and the jobs it runs on a schedule.",
      alt: "The Hosts page with one service open beside the hosts, each a panel with its services.",
      phoneAlt: "The Hosts page on a phone: hosts grouped by network, the first open with its services and their last 24 hours.",
    },
    {
      screen: "tuning",
      name: "Tuning",
      title: "see why it decides as it does",
      text: "Its suggestions with their evidence, the facts you gave it, what you asked it to watch, your ignore rules, quiet hours and routines. Nothing changes until you accept it.",
      alt: "The Tuning page's suggestions, each with its evidence beside it.",
      phoneAlt: "The Tuning page on a phone: a suggestion with its reason, waiting to be accepted.",
    },
  ] satisfies { screen: Screen; name: string; title: string; text: string; alt: string; phoneAlt: string }[],
};

export const how = {
  kicker: "How it works",
  heading: "Most lines never reach the model. Almost none reach you.",
  steps: [
    {
      title: "Reads",
      text: "Every few minutes it reads the new log lines and the state of your Docker hosts and Home Assistant.",
    },
    {
      title: "Redacts",
      text: "The tokens, passwords and keys it recognises are stripped from every line before anything is stored or sent.",
    },
    {
      title: "Groups",
      text: "Lines become patterns and patterns become issues. Your rules and what it has seen before set most of them aside.",
    },
    {
      title: "Judges",
      text: "A language model is asked only about the few that its own filters cannot settle.",
    },
    {
      title: "Tells you",
      text: "An alert within minutes for what is new or worse, a daily digest for the rest, and nothing on a quiet day.",
    },
  ],
};

export const privacy = {
  kicker: "What leaves your network",
  heading: "Nothing you have not seen first.",
  lede: "A fresh install sends nothing to a model until you choose a provider and give it a key. After that, only the new patterns go, redacted.",
  more: "Read exactly what a request carries",
  items: [
    {
      title: "No telemetry, no update check",
      text: "Panoptes connects only to your sources, your model provider, your notification channels and, if you add one, an outside monitor.",
    },
    {
      title: "Secrets stripped first",
      text: "The tokens, passwords and keys it recognises are removed from log lines before anything is stored or sent.",
    },
    {
      title: "A local model keeps your logs at home",
      text: "With Ollama, LM Studio, llama.cpp or vLLM, no request to a model leaves your network.",
    },
    {
      title: "See it before it is sent",
      text: "A dry run prints every request it would have made, redacted, without calling the model.",
    },
    {
      title: "A cap on what it spends",
      text: "A monthly limit in dollars or tokens stops the model. Hard rules still alert without it.",
    },
    {
      title: "Raw logs are never stored",
      text: "What is kept is redacted first: issues, counts, sample lines and the lines around the moment a problem began.",
    },
  ],
};

export const compare = {
  kicker: "Where it fits",
  heading: "Beside your other tools, doing the reading.",
  columns: ["Panoptes", "A log viewer", "A log stack (Loki, Grafana)", "An uptime monitor"],
  rows: [
    { question: "Who reads the logs", answers: ["Panoptes, with a model", "You", "Your queries", "Nobody"] },
    {
      question: "Who decides what matters",
      answers: ["The model, tuned by you", "You", "The alert rules you write", "Up or down"],
    },
    { question: "Tells you why and what to do", answers: ["Yes", "No", "No", "No"] },
    { question: "Set-up", answers: ["One container", "One container", "Several services", "One container"] },
  ],
  works: [
    {
      title: "Watches",
      items: [
        "Docker on the hub's own host",
        "Other Docker hosts, through a read-only agent",
        "Home Assistant OS, one or several",
      ],
    },
    {
      title: "Asks",
      items: ["Anthropic", "OpenAI-compatible providers", "Ollama, LM Studio, llama.cpp, vLLM", "18 presets in all"],
    },
    {
      title: "Tells you by",
      items: ["Email", "Pushover, ntfy, Telegram", "Webhooks, and the rest of Apprise", "Notifications from the web app"],
    },
    {
      title: "Answers to",
      items: ["An assistant, through its MCP server", "pan, its command-line client", "Scripts, with a token you make"],
    },
  ],
};

export const start = {
  kicker: "Quick start",
  heading: "Running in three commands.",
  lede: "You need a machine with Docker and Docker Compose. The setup wizard does the rest.",
  phone: {
    lede: "Panoptes runs on a machine with Docker, so this part is for your computer. Send yourself this page, or copy the commands for later.",
    share: "Send this page to yourself",
  },
  commands: [
    "curl -fsSLO https://raw.githubusercontent.com/grovolis/panoptes/main/compose.yaml",
    "docker compose up -d",
    "docker compose logs panoptes",
  ],
  after: "Built for linux/amd64 and linux/arm64, so it also runs on a 64-bit Raspberry Pi.",
};

export const faq = {
  kicker: "Questions",
  heading: "Before you install it.",
  items: [
    {
      question: "Does it send my logs to the cloud?",
      answer:
        "Only if you choose a cloud model, and then only about the new patterns: the service's name and image, any notes you wrote about your setup, and for each problem its title, level, counts, times and a few redacted sample lines. With a local model no request leaves your network, and a fresh install sends nothing until you choose a provider.",
    },
    {
      question: "What does it cost?",
      answer:
        "Panoptes is free and open source. You pay your model provider per token, or nothing with a local model. On the demo's made-up hub a quiet day cost $0.11, and a monthly cap stops the model when it is reached.",
    },
    {
      question: "Can it change anything on my hosts?",
      answer:
        "No. It reads Docker with GET requests only, other hosts through a read-only agent and Home Assistant through read-only calls.",
    },
    {
      question: "What do I need to run it?",
      answer:
        "A machine with Docker and Docker Compose; a 64-bit Raspberry Pi will do. To watch Home Assistant it needs Home Assistant OS 2026.11.1 or later.",
    },
    {
      question: "Is it ready for everyday use?",
      answer:
        "It is young: before 1.0, and maintained by one person who runs it every day. Released images are signed and carry their build provenance and an SBOM.",
    },
  ],
};

export const maker = {
  kicker: "Who makes it",
  heading: "Made by a person, not a company.",
  name: "Georgios Rovolis",
  role: "Made and maintained by",
  paragraphs: [
    "Hi, I'm Georgios. I run a small home lab of Docker hosts and Home Assistant, and I kept finding out something had broken days after it did. Panoptes is what I wanted instead, something that reads the logs for me and speaks up only when it matters.",
    "It watches my own hosts every day.",
  ],
  short:
    "I run a small home lab and kept finding out too late that something had broken. Panoptes reads the logs for me, and watches my own hosts every day.",
  links: [
    { label: "More about me", href: links.maker },
    { label: "@grovolis on GitHub", href: links.makerGitHub },
    { label: "Say hello in Discussions", href: links.discussions },
  ],
};

export const closing = {
  heading: "See it on a made-up home lab first.",
  primary: "Try the live demo",
  secondary: "Read the code",
};

export const footer = {
  about: "A self-hosted log watcher for home labs. Named after Argus Panoptes, the hundred-eyed watchman.",
  columns: [
    {
      title: "Product",
      links: [
        { label: "Live demo", href: links.demo },
        { label: "Quick start", href: "#start" },
        { label: "Changelog", href: links.changelog },
      ],
    },
    {
      title: "Documentation",
      links: [
        { label: "Home Assistant", href: links.doc("home-assistant") },
        { label: "Other Docker hosts", href: links.doc("agents") },
        { label: "Privacy", href: links.doc("privacy") },
        { label: "Model providers", href: links.doc("providers") },
        { label: "Assistants and pan", href: links.doc("mcp") },
      ],
    },
    {
      title: "Project",
      links: [
        { label: "GitHub", href: links.repo },
        { label: "Discussions", href: links.discussions },
        { label: "Security", href: links.security },
        { label: "Licence", href: links.licence },
      ],
    },
  ],
  licence: "Open source under AGPL-3.0-only.",
  promise: "This site sets no cookies and loads nothing from anywhere else.",
};

export const nav = [
  { label: "Features", href: "#features" },
  { label: "Tour", href: "#tour" },
  { label: "How it works", href: "#how" },
  { label: "Privacy", href: "#privacy" },
  { label: "Docs", href: links.docs },
  { label: "GitHub", href: links.repo },
];
