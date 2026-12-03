# Privacy levels

Panoptes reads logs and the state of your containers, and when you set up a model provider it sends part of what it read to that provider so that the model can decide whether a problem matters. The **privacy level** is how much Panoptes holds back from that request. It is a setting of its own, separate from the volume preset, because the two answer different worries: volume is how much is sent and how often, privacy is what each part looks like when it is sent.

## What leaves your network, and when

Nothing is sent to a model until you choose a provider for triage and, if it needs one, give it a key. Without one Panoptes still tracks issues and alerts on its hard rules, and nothing about your logs leaves the machine.

Once a provider is set up, a pass of the pipeline sends one request for each stream that has something to assess, containing:

- the notes you wrote about your setup, if any;
- the facts on the Learning page that concern the stream, its host or the whole hub, at most 2 KiB of them measured as they are kept, before hiding, and hidden by the privacy level as your notes are. Under Strict they are sent with their addresses and hostnames hidden, and the name of every source in one is hidden as in a topic;
- the stream's source, name and image;
- for each problem, its kind, title, level, counts, times, and a few sample lines, and the changes recorded on the stream, such as a new image;
- the topics the model gave problems anywhere on the hub that are still open, at most 60, so that it names one problem the same way twice wherever it happens: words a model wrote after reading the logs of any source, so each is redacted and hidden by the privacy level as any other text is, and under Strict the name of every source in one is hidden as the source's own is;
- recent maintenance, the events of windows that ended in the last hour, if there are any: Panoptes's own words for each event (a Docker upgrade, a host restart, a container recreated), naming the host and, where one is involved, a version or a container, at most ten, each with its time. They are redacted and cut like the rest, and under Strict the name of every host in them is hidden;
- under the thorough volume preset, the lines either side of each sample, whatever their level, and problems the stream has never logged before, whatever their level.

The volume preset decides which problems triage sends: what it puts below the level it sends is not sent in a triage request, though the digest's request lists it (see below), nor is a problem you ignore or one found while its source is still learning.

It goes to the address of the provider you chose and nowhere else. With a local provider (Ollama, LM Studio, llama.cpp or vLLM on your own network) it never leaves your network. With a cloud provider it goes over HTTPS to that provider, who will handle it under its own terms. The daily digest is written by the model you set for it and is subject to the same level: its request holds the period, the title, summary, source and stream of each problem it lists, how many times each occurred, and counts for each source and stream, and the maintenance of the period, at most ten windows with each one's events in Panoptes's own words and how many problems followed and stopped, each redacted, hidden by the privacy level and cut as a triage request's are, and under Strict only the digest's three texts are mapped back. Under Strict the name of every host in a maintenance line is hidden too. It lists every problem of the period that is not held back, those below the level triage sends included, so their titles reach the digest's model even though triage never sent them. Problems you muted or marked to ignore are counted and never listed, and a problem in the logs of a source still learning is counted in the digest and left out of its request altogether, so a digest with nothing else to report asks the model nothing.

When a pass names a topic that no open problem had, and the hub has at least one other topic, it then sends one more request, the topic tidy-up, to the provider triage uses: the new topics and the hub's open ones, at most 60 of each, each with the title of one problem that has it, redacted, hidden by the privacy level and cut as a triage request's topics are, and under Strict with the name of every source hidden. It asks which new topic is the same problem as another, so that one problem is shown as one. The answer names only the labels Panoptes gave the topics, so nothing in it is written back as text. The first time a hub tidies its topics, it sends every open topic this way once, in up to four requests. A problem about a source as a whole, such as one out of reach, is never sent in it.

Each night, if you gave reasons when resolving, muting or ignoring issues, the learning step sends one more request for each host you gave any on since the last night, to the provider and model triage uses and under the same spending cap: the host's name, the reasons you gave on that host since it last asked, at most the 20 newest and none more than a week old, each with the title, topic and summary of its issue, the names and images of the streams they are about, and the facts already known about those streams, the host and the whole hub, at most 2 KiB of them. Every string in it is redacted and hidden by the privacy level as a triage request's are, and under Strict the host's name is hidden and the name of every source in one is hidden as in a topic. It asks for at most three short facts about the setup, which are offered on the Learning page, at most three a day, and kept only if you accept them; when that leaves no room for all of a host's facts, its reasons are sent again, in another request under the same cap, on a later night while they are less than a week old, the host that has waited longest going first; under Strict the placeholders in a fact are put back before it is offered, a source's name hidden inside a word included. A host you gave no reasons on is not sent, with no new reasons anywhere nothing is, and once the day's three facts are offered no other host is sent. It is not sent while dry run is on, while the spending cap is reached or when no model can be called; when one of these holds at the start of the night the Learning page says so. It is not in a dry run's report.

When you press Assess now (or Assess again) on an issue's page, Panoptes sends the triage request a pass would send for that issue alone, under the same privacy level, spending cap and dry-run switch: one problem with its samples, its stream's recent changes, and the facts and recent maintenance a pass would send. It is sent whatever would have kept a pass from sending it, so an issue of a source still learning, a muted issue and one below the level triage sends are sent when you ask.

"Copy details for your agent", offered when the model suggests fixing the cause, is text built on the hub from a fixed template and shown only to you: the issue's host, stream and image names, its title, the model's assessment and the stored sample lines, redacted as the issue's page shows them but not hidden by Strict. It leaves Panoptes only when you paste it somewhere, such as into your own AI agent, and then goes wherever that agent sends it.

Notifications are not covered by the privacy level. An alert, the digest and the notices carry titles, summaries and the names of sources and streams, with the addresses and hostnames in them, to whatever service each channel uses, at Standard and at Strict alike; only the request to the model is hidden. Choose channels with that in mind.

Each request also carries a fixed part, the same for every request, that holds Panoptes's instructions and none of your data.

## Seeing what would be sent

`panoptes run-once --dry-run` runs one pass and prints, instead of sending, each request triage would have made, and the topic tidy-up's when the pass names a new topic that the hub holds another open topic beside, or when the hub's first tidy-up of its topics is still to come: the fixed instructions of each once, then each data section as it would have left, after redaction and with the privacy level applied. It reads no key and calls nothing, and it does not change the dry-run setting, which is the owner's. Add `--json` for one object with the same in it. With the setting on, the hub does the same in every pass and writes each request to its log at `INFO`, the first run's tidy-up requests only in its first dry pass since it started, so what the log holds then is what a provider would have been sent. Apart from not calling the model, a dry run is a real pass: it reads the logs from where the last pass stopped, so a later pass does not read them again, and it records and settles the issues it finds. They wait to be assessed in a real run, except a hard rule, which alerts in Panoptes's own words, and a problem below the level that is sent only because it is new, which goes in the digest. If it prints that no request would be sent, nothing is waiting for the model or no provider is chosen. If another run is in progress the dry run does nothing, prints no report (`dry_run` is `null` with `--json`) and exits with 1. With the setting on, the hub also writes the digest's request to its log instead of sending it, headed "the digest" with its own instructions once, and the digest is made as a plain list. The setting and `--dry-run` cover notifications too: what would have been sent to a channel is logged or printed instead, as [notifications.md](notifications.md) says.

## Kept requests and the dry-run log

Two switches in the model settings keep copies of what is sent, for when you want to check it. **Keep request bodies** stores each request's data section in Panoptes's database beside the call's cost, after redaction and with the privacy level applied, exactly as it was sent. The nightly housekeeping deletes these rows once they are older than **Keep runs, deliveries and model calls** in Settings, Watching (90 days unless you change it), keeping those of the current and the previous month, so turn it off once you have seen what you wanted to. The **dry-run** setting builds every request without sending it and writes its data section to the hub's log at `INFO` in every pass, and a dry run leaves its problems waiting, so the same requests are written again each pass until it is turned off. Under Standard that data holds your addresses and hostnames, so the container's log then holds them too.

## The levels

**Standard** sends the text as Panoptes has it after redaction. Redaction runs before anything is stored or sent, at every level, and removes the secrets it recognises: bearer and basic credentials, credentials in URLs, the values of keys such as `password`, `token`, `secret` and `api_key`, JWTs, the tokens of common providers, password flags on command lines and private key blocks. A removed value is shown as `[redacted]`. Everything else is sent as it is, including addresses and hostnames.

Redaction recognises a secret by its shape or by the key in front of it, within one log event, so it cannot see one that a logger splits across events. When a logger puts its own level on every line, each line is an event of its own: a key on one line and its value on the next (`ERROR password:`, then `ERROR   hunter2`) are two events, and the value is stored and sent as it is. A private key block logged that way is one event a line too. Before a request is sent, any run of 40 or more base64 characters that holds upper case, lower case and a digit is removed as well, and so is a run of 16 or more that a title's masks (`<n>`, `<hex>`) cut into pieces, so the lines of such a block do not leave in a request, but they can be stored and shown in Panoptes as they were logged. The rule reads every string of a request, the notes about your setup and the names of streams included, so a long identifier of mixed case and digits there, or a path in a title such as `/api/Orders/<n>/Items`, is sent as `[redacted]` too.

**Strict** does what Standard does and then replaces what looks like an address or a hostname with a placeholder, the same one every time:

| Kind | Placeholder | What is found |
|---|---|---|
| Hostname | `host-1` | The host of any URL, and any dotted name of two or more labels (letters of any script) whose last label is a public suffix from a short built-in list (`com`, `org`, `net`, `io`, `dev` and so on) or one of `local`, `lan`, `home`, `internal`, `arpa`, `localdomain`, `box`, `corp`, `intranet` and `test`. File names such as `config.yaml` and `app.py` are not hostnames. The name of the source a request is about, which for the local Docker is the Docker host's own name and usually a single word, is always hidden whole as a hostname, whatever it looks like. |
| IP address | `ip-1` | IPv4 addresses of four numbers, with or without zero padding (`192.0.2.010`), and IPv6 addresses in any of their written forms. They are found next to letters, underscores and punctuation (`conn_192.0.2.10:5432`, `192.0.2.10ms`, `[2001:db8::1]:8080`, `192.0.2.0/24`), and in the form `192.0.2.10.443` that tcpdump and netstat write, where the port is left as it is. Four dotted numbers that are an address are hidden wherever they are, so a version of four numbers or more (`1.2.3.4`, `1.2.3.4.5`) is hidden too. |
| Email address | `email-1` | Addresses of the form `name@domain.tld`. |
| MAC address | `mac-1` | Six pairs of hexadecimal digits separated by `:` or `-`. |

Each kind is numbered from 1, and a value keeps its number across requests and passes, so the model can still see that two lines are about the same machine and that a problem has come back. The model is told nothing about what a placeholder stands for. Case is ignored for hostnames, emails and MAC addresses, so `NAS.example.org` and `nas.example.org` are one value. A value is kept in one normal form (lower case, a MAC address with colons, an IPv6 address in its shortest form, an IPv4 address without zero padding), so when the model's answer is mapped back it reads in that form, which can differ from how the log wrote it.

When the model answers, Panoptes puts the values back into its words before they are stored and shown, so an issue reads `192.0.2.10 refused the connection` and not `ip-1 refused the connection`. Only the placeholders that the request used are put back, and only whole ones (`host-1` is not read inside `host-10`).

### The mapping stays in the database

The table that says which value has which number is in Panoptes's own database and is never part of a request or a log line. A request holds the placeholders and nothing that could turn them back. It follows that the database holds your real addresses and hostnames, as it holds the rest of what Panoptes knows about your setup, so keep a copy of it as private as you would a copy of the logs.

A value that no request has used for 180 days (the setting "Forget unused Strict placeholders after (days)" on the Watching page) is forgotten by the nightly housekeeping, so the table holds what your setup mentions now and not everything it ever mentioned. The highest number of each kind is kept whatever its age, so a number is never given to a second value: an address forgotten and seen again gets a new number, and the model sees it as new. The copies of the database in `/data/backups` keep a forgotten value for as long as they are kept: up to seven days in a nightly copy, and until three later upgrades in a copy made before one (see [docs/backups.md](backups.md)).

The table is limited to 100,000 values. If a pass meets more than it can number, for instance because something is writing a different hostname into every line, it does not send that request at all: the problems it was about are left not assessed, for you to look at yourself, which is the safe choice, and the rest of the pass is not affected.

### What Strict does not hide

Strict hides what looks like an address or a hostname, and nothing else. In particular it does not hide:

- container and image names (`web`, `nextcloud/server:29`), except a registry host in an image's name, which is a hostname;
- Compose project and service names;
- Home Assistant entity names, areas and device names;
- user names, names of people, and anything in the text of a log message that is not shaped like an address;
- file paths and directory names;
- a hostname that is a single word and not in a URL (`nas`, `proxmox01`), since nothing separates it from any other word, except where it is the source's name: the Docker host's name is hidden in the request's source field, but not where a log line or a container's name spells it out;
- a hostname under a public suffix that is not in the built-in list, or written in non-Latin letters outside a URL;
- an IPv6 or MAC address written straight after a hexadecimal digit or a colon (`dead2001:db8::1`), and an IPv4 address written straight after a digit (`1192.0.2.10`);
- a MAC address written as `aabb.ccdd.eeff` (the Cisco form) or without separators (`aabbccddeeff`);
- an address spelled into a name with dashes (`ip-192-0-2-10`), and a hostname that is encoded (`xn--` forms) or whose last label has a hyphen;
- an email address with an apostrophe in the part before the `@` (`o'brien@example.org` is found from `brien@` on, so the first part stays), or whose domain holds anything but ASCII letters, digits and hyphens;
- an IPv6 address next to a letter when it holds no digit at all (`dead::beef`), which is read as a word.

Strict also hides a few things that are not addresses: a version of four numbers or more (`1.2.3.4`) is read as an IPv4 address, `com.example.app` as a hostname, and `a::b` as an IPv6 address. The model then sees a placeholder where it would have seen the text, which costs a little in how well it reads that line and nothing else.

If a name matters to you, do not put it in your notes about the setup, and name containers and services so that they say nothing you would not send. A model that only sees placeholders for addresses will still see these names, and so will its provider.

Strict is also not a promise that a provider cannot work out more than it is shown. It is protection against sending what is easy to recognise, and against having addresses in a provider's logs.

## Choosing

Use Standard with a local model, or when your hostnames and addresses are not a worry. Use Strict when the provider is in the cloud and you would rather it did not learn the layout of your network. Strict costs a little in how readable a line is to the model, and nothing in what Panoptes shows you.
