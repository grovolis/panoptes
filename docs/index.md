---
title: Panoptes
description: A self-hosted log watcher for home labs that tells you only what needs your attention.
---

# Panoptes

**A self-hosted log watcher for home labs.** Panoptes reads the logs and health of your Docker hosts and Home Assistant, decides with a language model what matters, and tells you only when something needs your attention.

![A short tour of a made-up hub: Today says one thing needs you, a disk nearly full; its issue opens with the two issues that began with it and the model's assessment; the Hosts page opens the database it belongs to; and its logs say what became of each line.](images/tour-light.gif)

- **[Visit the website](https://panoptes.rovolis.net)**, which shows what it does.
- **[Try the demo](https://demo-panoptes.rovolis.net)**, with made-up data and nothing to install.
- **[Install it](https://github.com/grovolis/panoptes#quick-start)**: one container, with Docker Compose.
- **[Read the code](https://github.com/grovolis/panoptes)**, under AGPL-3.0-only.

## What it does

Every few minutes it reads the new log lines and the state of everything it watches, strips secrets from them, groups what looks like a problem into issues and asks the model to judge the few that its own filters cannot settle. You get an alert within minutes for a new or worsening problem, and a daily digest for the rest. A quiet day sends nothing.

It never writes to the systems it watches, never stores raw logs and sends no telemetry. The model is yours to choose, in the cloud or on your own network, with a monthly spending cap.

## Documentation

| To | Read |
|---|---|
| Serve it over HTTPS, sign in with a passkey or through an authenticating proxy | [Sign-in](https://github.com/grovolis/panoptes/blob/main/docs/sign-in.md) |
| Watch another Docker host through an agent | [Agents](https://github.com/grovolis/panoptes/blob/main/docs/agents.md) |
| Watch Home Assistant, with a dedicated user and token | [Home Assistant](https://github.com/grovolis/panoptes/blob/main/docs/home-assistant.md) |
| Choose a model provider, and see what a pass costs | [Providers](https://github.com/grovolis/panoptes/blob/main/docs/providers.md) |
| See exactly what is sent to the model | [Privacy](https://github.com/grovolis/panoptes/blob/main/docs/privacy.md) |
| Set up email, Pushover and other channels | [Notifications](https://github.com/grovolis/panoptes/blob/main/docs/notifications.md) |
| Ask from an assistant or a terminal | [MCP and `pan`](https://github.com/grovolis/panoptes/blob/main/docs/mcp.md) |
| Back up, restore and upgrade | [Backups](https://github.com/grovolis/panoptes/blob/main/docs/backups.md) |
| Keep the secret key apart from the data | [Secrets](https://github.com/grovolis/panoptes/blob/main/docs/secrets.md) |
| Decide whether to trust it | [Threat model](https://github.com/grovolis/panoptes/blob/main/docs/threat-model.md) and [security policy](https://github.com/grovolis/panoptes/blob/main/SECURITY.md) |
| See what changed in each release | [Changelog](https://github.com/grovolis/panoptes/blob/main/CHANGELOG.md) |

Questions and ideas are welcome in [Discussions](https://github.com/grovolis/panoptes/discussions).
