# Privacy levels

Panoptes reads logs and the state of your containers, and when you set up a model provider it sends part of what it read to that provider so that the model can decide whether a problem matters. The **privacy level** is how much Panoptes holds back from that request. It is a setting of its own, separate from the volume preset, because the two answer different worries: volume is how much is sent and how often, privacy is what each part looks like when it is sent.

## What leaves your network, and when

Nothing is sent to a model until you choose a provider for triage and, if it needs one, give it a key. Without one Panoptes still tracks issues and alerts on its hard rules, and nothing about your logs leaves the machine.

Once a provider is set up, a pass of the pipeline sends one request for each stream that has something to assess, containing:

- the notes you wrote about your setup, if any;
- the stream's source, name and image;
- for each problem, its kind, title, level, counts, times, and a few sample lines with the lines around them, and the changes recorded on the stream, such as a new image.

It goes to the address of the provider you chose and nowhere else. With a local provider (Ollama, LM Studio, llama.cpp or vLLM on your own network) it never leaves your network. With a cloud provider it goes over HTTPS to that provider, who will handle it under its own terms. The daily digest is written by the model you set for it and is subject to the same level.

Each request also carries a fixed part, the same for every request, that holds Panoptes's instructions and none of your data.

## The levels

**Standard** sends the text as Panoptes has it after redaction. Secrets are always removed before anything is stored or sent, at every level: bearer tokens, credentials in URLs, the values of keys such as `password`, `token`, `secret` and `api_key`, JWTs, cloud provider keys and private key blocks. A removed value is shown as `[redacted]`. Everything else is sent as it is, including addresses and hostnames.

**Strict** does what Standard does and then replaces what looks like an address or a hostname with a placeholder, the same one every time:

| Kind | Placeholder | What is found |
|---|---|---|
| Hostname | `host-1` | The host of any URL, and any dotted name of two or more words whose last word is a public suffix from a short built-in list (`com`, `org`, `net`, `io`, `dev` and so on) or one of `local`, `lan`, `home`, `internal`, `arpa` and `localdomain`. File names such as `config.yaml` and `app.py` are not hostnames. |
| IP address | `ip-1` | IPv4 and IPv6 addresses, whatever follows them (a port, a prefix length). |
| Email address | `email-1` | Addresses of the form `name@domain.tld`. |
| MAC address | `mac-1` | Six pairs of hexadecimal digits separated by `:` or `-`. |

Each kind is numbered from 1, and a value keeps its number across requests and passes, so the model can still see that two lines are about the same machine and that a problem has come back. The model is told nothing about what a placeholder stands for. Case is ignored for hostnames, emails and MAC addresses, so `NAS.example.org` and `nas.example.org` are one value.

When the model answers, Panoptes puts the values back into its words before they are stored and shown, so an issue reads `192.0.2.10 refused the connection` and not `ip-1 refused the connection`. Only the placeholders that the request used are put back, and only whole ones (`host-1` is not read inside `host-10`).

### The mapping stays in the database

The table that says which value has which number is in Panoptes's own database and is never part of a request or a log line. A request holds the placeholders and nothing that could turn them back. It follows that the database holds your real addresses and hostnames, as it holds the rest of what Panoptes knows about your setup, so keep a copy of it as private as you would a copy of the logs.

The table is limited to 100,000 values. If a pass meets more than it can number, for instance because something is writing a different hostname into every line, it does not send that request at all: the problems it was about are left as untriaged for you to look at yourself, which is the safe choice, and the rest of the pass is not affected.

### What Strict does not hide

Strict hides what looks like an address or a hostname, and nothing else. In particular it does not hide:

- container and image names (`web`, `nextcloud/server:29`), except a registry host in an image's name, which is a hostname;
- Compose project and service names;
- Home Assistant entity names, areas and device names;
- user names, names of people, and anything in the text of a log message that is not shaped like an address;
- file paths and directory names;
- a hostname that is a single word and not in a URL (`nas`, `proxmox01`), since nothing separates it from any other word;
- a hostname under a public suffix that is not in the built-in list, or written in non-Latin letters outside a URL;
- an IP address written in a form other than four dotted numbers or the usual IPv6 forms.

If a name matters to you, do not put it in your notes about the setup, and name containers and services so that they say nothing you would not send. A model that only sees placeholders for addresses will still see these names, and so will its provider.

Strict is also not a promise that a provider cannot work out more than it is shown. It is protection against sending what is easy to recognise, and against having addresses in a provider's logs.

## Choosing

Use Standard with a local model, or when your hostnames and addresses are not a worry. Use Strict when the provider is in the cloud and you would rather it did not learn the layout of your network. Strict costs a little in how readable a line is to the model, and nothing in what Panoptes shows you.
