# Notifications

Panoptes sends what needs attention through [Apprise](https://github.com/caronc/apprise), to the channels you add under Settings, Notifications. This page says what a channel is, how a message is written for it, how it is sent and retried, and what a dry run does instead.

## Channels

A channel is one place messages go, added in one of three ways.

- **Email**, from the SMTP server, its port, the security (STARTTLS, SSL or none), the user name and password if the server needs a login, the sender, the recipient and an optional sender name. A password without a user name is refused, since the address could not carry it. The sender name is what a mail client shows as who the message is from, so with the name `Panoptes` a message arrives from `Panoptes <notifications@example.org>`. The field starts with `Panoptes` in it, when adding a channel and when replacing its address, and leaving it empty sends from the bare address. It is at most 60 characters: letters and digits of any alphabet, spaces and `. , - _ ( ) & ! /`, with no space at the start or the end or two in a row, and nothing the redactor would change. Anything else is refused, since Apprise reads the name out of the address and would otherwise let a `%` escape, an `@`, a `<`, a `:` or an encoded word change who the message appears to be from. The name is part of the sealed address like the rest of the form, so it is never shown again: the field only offers the default, and replacing the address sends the name that is in the field. A channel added before the name existed keeps sending from the bare address until its address is replaced.
- **Pushover**, from the user key, the application token, an optional device and the priority (-2 to 2).
- **Any other service** as an Apprise URL, such as `ntfy://`, `discord://` or `json://` for a webhook. Apprise's documentation lists them.

A fourth kind, **Browser**, is not added in the form: it is a device you turn notifications on for, under This device on the same page. See [Notifications on your devices](#notifications-on-your-devices).

Each channel is assigned to alerts, the digest, system notices, or several, and can be turned off, which keeps it from new notifications; deliveries already waiting for it are still sent. The address of a channel is a secret: it holds whatever lets Panoptes send to it, so it is sealed at rest and never shown, logged or repeated, as [secrets.md](secrets.md) explains. Apprise and the HTTP library under it log addresses and the answers they get, so their logs are switched off in the hub.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/notifications-dark.png">
  <img src="images/notifications-light.png" alt="The notification settings with two channels.">
</picture>

## Notifications on your devices

The web app installs as an app on a phone, a tablet or a computer, and notifies you there like any other app, with no account, app store or relay between your hub and the device. It works in Safari on iPhone and iPad (iOS 16.4 and later) once Panoptes is on the Home Screen, in Safari on a Mac (macOS 13 and later), in Chrome, Edge and Firefox on Windows, macOS, Linux and Android, and in the browsers built on them.

It needs the hub served over HTTPS at a hostname, as passkeys do ([sign-in.md](sign-in.md#serving-the-hub-over-https)): browsers offer neither installing nor notifications to a site over plain HTTP, except at `localhost`.

To install it:

- **iPhone and iPad:** open the hub in Safari, tap Share, then Add to Home Screen. Notifications come only to Panoptes opened from the Home Screen, not to the tab in Safari.
- **Mac:** in Safari, choose File, Add to Dock; in Chrome or Edge, the install button in the address bar.
- **Windows, Linux and Chromebooks:** the install button in the address bar of Chrome or Edge.
- **Android:** Chrome's menu, Add to Home screen or Install app.

Then open Settings, Notifications on that device and choose **Turn on notifications** under This device. The browser asks once whether Panoptes may notify you; allowed, the device joins the channels as a channel of kind Browser, named after it, with alerts and system notices on and the digest off. Change what it takes or rename it there like any channel, send it a test, or turn it off on the device, which removes it. Each device is a channel of its own.

How it works: the browser gives the hub an address at its maker's push service (Apple, Google, Mozilla or Microsoft) and a key of its own. Each notification is encrypted for that key (RFC 8291) and signed with a key the hub made for itself (RFC 8292), so the push service carries words it cannot read, and the device shows them. The address is a secret like any channel's, sealed and never shown; the hub posts only to the push services of the browsers above, never to an address of another kind. A notification carries an alert's title and the start of its summary, and tapping it opens the issue.

A device stops getting notifications when you turn them off there, when you remove its channel, when its push service says the browser no longer takes them (the channel is then removed, and the delivery is marked failed at once), or when the browser's own settings block Panoptes. An exported configuration never holds one, since only the device can subscribe again. If you lose the hub's secret key and run `reset-2fa`, the hub makes a new key of its own, and each device must turn notifications on again; `panoptes doctor` says which.

The app keeps its own files on the device, so it opens, and says the hub cannot be reached, when it is offline; it never keeps anything the hub answered. When the hub is upgraded, the app says so and reloads when you choose.

**Send test** sends a short message to the channel at once, with one attempt, and says whether it was sent or why not.

## Alerts

When triage settles a problem as an alert, the problem waits in a queue, and at the end of the pass Panoptes turns what waits into messages:

- everything on one stream, or on one source for a problem of the source as a whole, is one message, so a crashing container's restart loop, exit and new errors arrive together;
- problems that triage gave the same topic are one message too, whichever hosts they are on, so a backup failing on three hosts at once is one alert and not three. So are problems that began together as one story (see the Issues page), whatever their topics and hosts, since a story is one incident. The message begins by naming every host and stream it covers, so that none is lost when a service shortens it. A problem of a whole host, such as the host being out of reach, is never joined to another host's by its topic;
- a message is told as its problems, not its issues: the issues that share a topic, or, with no topic, those of one stream, are one problem, so a camera bridge dropping thirteen streams is one line and not thirteen. Each problem has its first issue's summary, likely cause and next step, then a line counting its issues and naming them compactly, by their streams when they are on several and otherwise by what each says, at most three and then how many more. At most ten problems are listed, taken from each place in turn so that a host with many does not push another out, and then how many more. When the hub's address is set, a message of one problem links to its first issue, whose page shows the rest of its topic, and a message of several lists each problem with how many issues it holds and a link to its first. A finding that began more than once in the last 24 hours, such as a device that keeps going offline, also says how often and for how long, in Panoptes's own words ("Went offline 9 times in the last 24 hours, the longest for 40 minutes, 2 hours in all.");
- within the cool-down after a message (30 minutes by default, 0 to turn it off), a further problem on a stream it was about, or about a host as a whole that it was about, is added to that message in the notification log and sent nowhere, and so is a problem of a story the message already told, wherever it is. A shared topic never does this on its own, since a log line can steer the model's topic: a problem on any other stream, on that host or another, gets a message of its own unless it is of the same story;
- at most `alerts_per_hour` messages (4 by default) are made in any rolling hour. A stream past that is held, with any stream that shares a topic with it, and the first pass with room makes one message, "N more problems in the last hour", with a line for each held problem, at most 20 of them. It counts as one alert and starts each stream's cool-down;
- what you did after the verdict counts: a problem you muted, pinned to ignore (or whose stream you pinned so) or resolved before its message is made is not sent.

### Watches

Panoptes decides by itself what is worth an alert, and you can ask it to tell you more. A watch is a standing request to hear about something it would keep quiet, made with **Watch this…** on an issue's page and listed, to change or remove, under Tuning, Watches: how loud (an alert, or the digest), how wide (this issue every time it appears, its topic on this host, its topic on any host, or everything a service logs), how often, and, if you like, why.

A watch only ever raises. When a verdict is written, and at once when you make, change or remove a watch, the issues it matches are judged by the loudest watch that matches them, unless it is quieter than what Panoptes decided anyway. Making one sends nothing at once, since you are looking at the issue: it is about what comes next. Your own pin on an issue still wins over any watch, a muted issue is still not sent, a problem that was there before Panoptes watched still does not alert, and watches count against `alerts_per_hour` and the cool-down like any alert.

How often is one of these:

- **The first time**: an alert when it begins and each time it comes back, as Panoptes does for any alert, except that a problem that keeps coming and going (three returns in seven days) goes to the digest;
- **Every time it comes back**: the same, and it alerts on every return even while it keeps coming and going.
- **Again every few hours while it goes on** (1, 2, 6, 12 or 24): after an alert, another each time that long has passed, as long as the problem was seen since the last one;
- **Only once it has lasted** (15, 30 or 60 minutes): in the digest until the problem has been seen for that long in one go, then one alert;
- **In the digest, then an alert if it is still open after a few hours** (1, 2, 6, 12 or 24): one alert for each time the problem begins or comes back.

An alert one of these three sends says why it came, as its own section: "Still going after 6 hours. This is alert 2 about it.", "Not resolved after 2 hours, so it is now an alert." or "It has gone on for 30 minutes." Each is checked at the end of every pass, joins the queue like any other alert, and is dropped if you mute or resolve the problem, or remove or quieten the watch, before it is sent.

A watch may also go through quiet hours: an alert it raises is then sent at once rather than when the hours end. A watch on a topic follows the topic when Panoptes merges it into another.

Panoptes learns from watches too. The reason you give with one is read each night with your other reasons, and may lead to a fact suggested on the Tuning page ([privacy.md](privacy.md) says what is sent). When you say in the weekly spot check that two or more of a service's silences in 30 days should have reached you, Panoptes suggests watching that service, its issues in the digest and an alert for one still open after two hours; only you can accept it, and one of the next weeks' three checks is drawn from that host where it can be. The Watches tab says when everything a watch matched in the last 30 days alerted anyway, so that a watch that adds nothing is easy to see.

An alert's message is kept in the notification log even when no channel takes alerts. A pass that lost its run to another plans nothing, and the one that took over plans what waits. Under a dry run alerts are planned as usual, so the cool-down and the hourly limit behave as they would, and their deliveries are logged instead of sent. Each problem an alert notified gets an "alert sent" entry in its history when the first channel takes the message.

## Maintenance

An upgrade or a reboot can restart every container on a host and leave a trail of problems on the others. Panoptes tells it from trouble by Docker's and Home Assistant's own state, with nothing to switch on, and tells you about it once.

It notices:

- Docker upgraded, or the host rebooted, from the version Docker reports and the kernel it runs on, and "Docker restarted, or the host rebooted" when three or more containers, at least half of those running, started again within two minutes of each other with no new version or kernel, unless every one of them was restarted by its own restart policy, which is a crash and not maintenance;
- one container restarted, recreated or moved to a new image;
- Home Assistant, the Supervisor, the operating system or an add-on updated, and Home Assistant's operating system restarted.

Each event opens a window, from two minutes before it to 15 minutes after the latest event in it, and its end never passes 60 minutes after Panoptes first saw it; events that overlap share one window. A problem that begins, returns or gets worse inside it is linked to it, unless it is a hard rule (a restart loop, out of memory, unhealthy or a source out of reach), which is never linked and alerts at once. An event of Docker, a host or Home Assistant links problems on every host. One container's links only those on its own host.

Ten minutes after a window ends, it settles. Until then the alerts for what it linked are held and those problems are left out of Needs you, usually under Still happening.

Once a window is past its end and those ten minutes, whether or not it has settled yet, a linked log problem that had stopped by then and has not been seen for ten minutes is recorded as resolved by maintenance, rather than waiting out its usual time. One still going after the window closed keeps its usual wait.

At settling:

- when any linked problem would have alerted, one message goes to the alert channels, naming the events and when they happened, how many problems began on how many hosts and how many stopped, and listing those still happening, at most ten with a link each when the hub's address is set. When none is still happening it says all of them have stopped. It counts towards `alerts_per_hour`, and when the hour has no room it waits for a pass that has;
- when nothing it held would have alerted, nothing is sent.

Every window that linked a problem shows in the next digest and, for 24 hours, on Today under what was handled without you, with a link to the problems it caused. A window that linked nothing is not shown or put in the digest, though its hour is marked in the digest email's strip of hour cells.

A window holds nothing more than 70 minutes after Panoptes first saw the event that opened it, whether or not it settles. A problem that begins in a window's last minutes can be linked to the next one, which overlaps it, so at worst a problem is held about 80 minutes from its beginning. A window whose hold ran out with nothing still alerting, or whose hosts have been removed, settles without a message.

The gaps: a restart of Home Assistant Core with no version change is not detected, and a reboot with no new kernel reads as "Docker restarted, or <host> rebooted", since Docker does not report the host's uptime. If a pass fails while recording maintenance, that pass's restarts are lost and the run reports one error.

## When the network drops

When one pass loses two or more hosts at once, Panoptes tells it as one event, "Four hosts dropped off the network at 17:24", in place of an alert for everything that lost its connection. The message says which hosts it lost, when each was back, and to look first at what they share: a switch, a router, the machine they run on, or the hub's own connection, which from the hub looks the same. A host that comes back restarted is named, since that points at the power. No model takes part.

- **What belongs to it:** what begins on the hosts it lost and on the hub's own host, from their last good read before it until five minutes after the last host is back. A crash or another hard rule never does. Containers that restart in that time are not taken for maintenance; an update still is.
- **One message at most, and only in place of alerts.** It is sent once every host is back, or once they have been away for as long as Settings, Watching lets a host be out of reach (10 minutes by default). A drop that would have alerted nobody sends nothing: it is in the digest, and on the page of each issue that began with it. Today leads with a drop while two or more of its problems need you.
- **What stays broken still alerts.** Five minutes after the hosts are back, whatever is still going is let out as an ordinary alert, and so is anything the message did not name. If the message could only go out then, it says itself what is still going. Quiet hours still hold what they would have held. No alert waits longer than an hour.
- **A network that comes and goes** is one event until it settles.

The gaps: a drop that fits between two passes is not seen, a hub that watches a single other host never sees one, and when the owner said under Tuning, Dependencies that the others all depend on one of the hosts, that host's own story is told instead.

## The digest

Once a day, at the digest time in the notification settings (08:00 by default, in the time zone set there or the server's own), the hub makes the digest and sends it to the channels assigned to it. It covers the time since the last digest: the problems that were new, got worse, are still open or were fixed in it, those that alert first, with how many issues of each there are on each source. Within each of those four, the issues that share a topic are one line, with how many issues it holds, on how many hosts and streams, and their occurrences added up, so a topic is never listed twice under one heading; an issue with no topic is a line of its own. The digest's page and the `get` tool of an assistant list these lines. A problem you muted, or marked to ignore, is counted and not listed. A problem a host's first read found is listed as still open, never as new, since the first look told of it, and the first digest after that read marks it as there when Panoptes started.

The digest email is what needed you as it stood when the period ended, not the digest's full account. A digest made late, after the hub was down or the digest was retried, shows the needs as they are when it is made. Each host's strip of hour cells, up to 72 hours, sits at the top, each cell shaded by the lines read in its hour and marked when the host was out of reach or in maintenance, or held something alerted on or that needs you. What needs you follows them, the same list as Needs you on the Issues page and the issues drawn in amber on the overview's timeline, at most five rows with the rest counted. The title says how many need you. One "Also:" line names what can wait, and "Cleared: N." counts what was fixed; both count problems as the digest's lines do, a topic once. "Busier than usual" names the streams that logged far more than they usually do at some time in the period, the busiest first and at most five with the rest counted: at least ten times their usual hour, three times their busiest hour of the week before and 500 lines, once Panoptes knows three days of their hours. A spike is only ever told here and on an issue's page: it raises no problem and sends no alert. The maintenance that settled in the period comes as one line for each window under the strips, whoever wrote the rest (see Maintenance above). A problem that maintenance resolved is counted in its window's line and not listed as fixed, and a digest with nothing but maintenance in it is not an all-clear. The digest notification carries these lines; the stored digest and its page in the web app do not. In plain text and Markdown, which have no strips, the maintenance lines come after the needs, so a small limit such as Pushover's drops them before any need.

The model's three texts and the full list of problems are on the digest's page in the web app, which the email links to as "the full digest"; the email does not carry them.

With a model set up for the digest, the model writes three short texts, what broke, what is still broken and what can wait, which the page shows; the request is redacted and under your privacy level as triage's is, and its cost counts against the spending caps. Without one, or when it fails or a cap would be passed, the digest is a list instead, with a sentence saying why. Either way the page lists the problems, at most 50, each with where it is and how often it was seen, and counts the rest as not listed. A finding about a state, such as a device offline, is counted by the times it began in the period, with the longest and how long they lasted in all, never by the passes that found it; one that happens, such as a container killed for memory, by the times it happened. With nothing to report, an all-clear is sent, with the hosts' strips and a line saying so, unless you turn the all-clear off, when nothing is sent that day; a digest of a period that ended with something needing you is sent whatever that setting says. The digest is not subject to the hourly cap or the cool-down, and when the hub's address is set it links to the digest in the web app, as `{base_url}/digests/{id}`.

The first digest comes at the first digest time after the hub started, and covers the 24 hours before it, so a hub just installed sends nothing about a day it did not watch; a hub that is stopped across that first digest time waits for the next one. After that, if the hub was down at the digest time, it makes one digest when it is back, covering everything since the last one, at most a week. Moving the digest time later on a day whose digest has already come makes one more, short digest at the new time, for the hours between the two. On the day the clocks change, the digest comes once. A digest time that the clocks skip that day, such as 01:30 when they go from 01:00 to 02:00, is taken an hour early, at the offset after the change: the digest comes at what the clock showed as 00:30. A time the clocks show twice is taken at its second showing. If the digest cannot be made, the hub tries again after 5, 15 and then every 60 minutes, keeping what the model wrote so it is not asked twice, and the notice channels are told (see below) once the trouble has lasted an hour or three attempts. Past digests stay readable in the web app.

## System notices

A channel assigned to system notices is told when something about Panoptes itself needs you. Each notice is sent once for each occurrence, however often the hub looks:

- **Spending at 80 % of the cap** and **Spending cap reached**, for the dollar cap and for the token cap, once a month each, whether the spending reached the cap, a call was refused because it would have passed the cap once the month was at 80 % of it or more, or you lowered the cap to what the month has spent. Panoptes goes on without the model once a cap is reached.
- **Host out of reach**, when a host has been out of reach for the time set under Watching (10 minutes by default). A host turned off raises none, and one that comes back and is lost again is a new notice. A channel assigned to alerts as well as notices does not get this one twice, since a host out of reach is also an alert.
- **A notification was not delivered**, when an alert or the digest has failed for good (see below), sent to the notice channels other than the one that failed. A notice or a test that fails raises nothing.
- **Digest not sent**, when the day's digest could not be made.
- **Nightly copy failed**, when the night's copy of the database could not be written to `/data/backups` (see [backups.md](backups.md)), once for that day.
- **Heartbeat failing**, when three pings to the outside monitor running have failed (see below), once for each run of failures.
- **Strict privacy is near its limit** at 90 000 placeholders in use and **at its limit** at 100 000, since past it problems with new addresses or hostnames are not sent to the model.

A notice about something that goes on, such as a source out of reach, the placeholders or the heartbeat, waits until a channel is there to receive it, so a channel added later still hears of it. There is no notice for a failing provider: the dashboard says so, and hard rules still alert.

## How a message is written

Each service takes text in one or more formats, and Apprise says which it prefers. Panoptes writes the message in that format and tells Apprise so, so that Apprise converts nothing:

- email gets HTML in Panoptes's own layout (below), with a plain-text part beside it;
- Telegram gets HTML, and Slack gets Markdown;
- Pushover, ntfy, Discord, webhooks and most others get plain text.

The title is sent as plain text in the place the service has for it, such as an email's subject. A service with no place for a title gets it at the head of the message, escaped like the rest. The title holds untrusted text too, a stream's name and the model's summary, so it is tidied, its mentions are broken and, being plain text where it stands alone, so is a Markdown link's `](`.

Text that comes from the logs, the systems watched or the model is untrusted, and is treated so before it is sent:

- it is tidied: terminal colour codes, control characters and the marks that reverse the direction of text are removed, and line breaks become spaces;
- an `@` before a letter, a digit, `_`, `&` or `!` has a zero-width space put after it, so that `@everyone` or `@here` cannot notify a whole room and Discord's `<@&role>` and `<@!user>` cannot notify a role or a person;
- in plain text, a zero-width space goes between `]` and `(`, since services such as Discord render a Markdown link `[text](address)` even from plain text, and it could otherwise disguise where a link goes;
- it is escaped for the format: in HTML with the usual entities, and in Markdown with a backslash before each of ``\ ` * _ { } [ ] ( ) # + - . ! | < > ~``, so that it cannot make a link, an image or a heading;
- it is bounded: the title at 120 characters and the whole message at 8 000 (32 000 for the email layout, below), cut with `…` and never in the middle of an escape. A service that takes less, such as Pushover with 1 024 or Discord with 2 000, has the message cut by Panoptes to that length the same way, before the link to the issue, so the link survives, and never sent in pieces.

When the hub's address is set in the notification settings, an alert links to the issue, as `{base_url}/issues/{id}`.

In plain text and Markdown each section is a paragraph under its label, and a list of problems is a line for each, `where: what (how often)`, followed by its link when the hub's address is set, which Markdown writes as `<address>` so that the service makes it clickable; an address in text from the logs or the model is never made a link. A digest is written as its subline, then its needs, numbered, and then the notes on the hosts; when a service's limit cuts the needs short, the last line says how many are left. An alert keeps its summary, likely cause and next step ahead of its list of problems.

### The email layout

HTML, which is what email takes, gets a layout of its own, built from the same message and drawn as one card: a white card on a pale grey page in light, near black in dark, ruled sections and a blue link to the web app, with no shadows:

- the title, then the state in a few words, such as "2 need you" for a digest;
- for a digest, each host's strip of hour cells, a cell for each hour, shaded by the lines read in it and marked for an hour out of reach, in maintenance, alerted on or holding what needs you, and under the strips a line for each maintenance window. A strip covers the period, at most 72 hours, and at most twelve hosts are drawn, with "And N more sources." under the strips for the rest;
- what needs you, ranked, at most five rows with the rest counted, each with what it is, where it is, why it needs you and a link to its page when the hub's address is set;
- each other section under its label, with a small marker: ochre for what broke, an alert's problems and what is new, worse or still broken, grey for what can wait or is fixed. A message does not say whether it comes from a hard rule, so no marker is red. The likely next step of an alert sits on a pale wash with no box round it, as on the issue's page;
- the problems of an alert, each with what it is, where it is (the stream on its source, or each of its streams), how many issues it holds when it holds more than one, and a link to its first issue's page when the hub's address is set;
- a link to the web app, "Open the full digest" for a digest, with its address written out too, and a footer saying why the message came and that it can be changed in Settings, Notifications. The digest's footer names no channel, since one message goes to every channel that takes it.

The layout is tables in a 600 px column with the light colours inline and the system fonts, with no images, no remote resources and no script, so a mail client that strips styles still shows the message in order. The dark version is one fixed style block that recolours the layout when the reader's client asks for dark; a client that ignores the block, as many do, shows the light version whole, and one that darkens mail by itself may darken it further. It serves alerts and notices as it does the digest. Since the inline styles take much of the room, email's bound is 32 000 characters rather than 8 000, which holds twelve hosts' strips of a day beside five needs; a service with a smaller limit of its own, such as Telegram's 4 096, keeps that. Within the bound the needs are fitted before the strips, so the strips never cost a need: as many whole strips as fit are drawn from the top, the hosts left out are counted in the line under them, and when not one fits a line under the headline says so; items that do not fit become one "And N more." line, and nothing is cut inside a tag. Under a service's own limit that leaves too little room for the layout, the message is written as plain paragraphs instead. Telegram, which also takes HTML, gets the same layout, which Apprise reduces to the few tags Telegram accepts.

Apprise sends email as `multipart/alternative`, with a plain-text part it writes from the HTML: each heading, paragraph and line of a list on a line of its own, and a link as its words alone, without its address. An item's link is therefore not in the plain-text part at all, only its title, which is why the layout also writes out the web app's address under its link.

## Sending and retrying

Each notification has one delivery for each channel it goes to. Every 30 seconds the hub sends the deliveries that are due, at most four at once, and gives each send at most 30 seconds. `panoptes run-once` sends what is due at the end of its pass, since there may be no hub running. A delivery is claimed before it is sent, so the hub and `run-once` never send the same one twice, and a claim left by a process that stopped mid-send runs out after two minutes, when the delivery is due again. Delivery is at least once: a send cut off by the 30-second bound may still arrive, and is then tried again, so a message can occasionally arrive twice.

A delivery that fails is tried again 1, 5, 15 and 60 minutes and 4 hours after the attempt before, six attempts over about 5 hours and 21 minutes. After the sixth failure it has failed for good: it is logged at `WARNING` with the channel's number and the reason, and stays in the list of deliveries with the reason. When an alert or the digest has failed for good, the notice channels other than the one that failed are told. A delivery to a channel removed before it was sent ends at once, with no notice. What an alert or the digest said stays readable in the web app, on the issue's page and under Digests; a notice is shown only by its title, in the list of deliveries.

The reason is always one of these sentences, never the service's own answer, which could repeat the address:

| Reason | Sentence |
|---|---|
| The service answered with an error | The channel did not accept the message. |
| Apprise cannot use the address | The channel's address is not one Panoptes can use. |
| No answer within 30 seconds | The channel did not answer in time. |
| Anything else went wrong | Sending to the channel failed. |
| The channel was removed | The channel was removed before the message was sent. |
| The address does not open with this hub's key, or was deleted by `reset-2fa` | The channel's address cannot be opened with this hub's secret key. Enter it again. |

`GET /api/settings/notifications/deliveries` lists the 50 latest deliveries, newest first, with the notification's kind and title, the channel, the status (`pending`, `sending`, `sent`, `failed` or `logged`), the attempts, when it was sent and the reason it failed.

## Outside monitor

Panoptes can tell an outside monitor that it is alive, so that a hub that has stopped, hung or lost its network is noticed by something that is not the hub. Healthchecks.io, Uptime Kuma's push monitor and other services of the kind give you an address to call on a schedule, and report the hub as down when the calls stop.

Give Panoptes that address with `PUT /api/settings/heartbeat` and `{"url": "<address>"}`. It must be an `http` or `https` address with a host, no user name or password and no fragment, at most 2 000 characters; a query is allowed, since Uptime Kuma's push address has one. The address usually carries the monitor's token, so it is kept like a channel's address: sealed in the database, never returned or written to the log, and `GET /api/settings/heartbeat` says only whether one is stored (`url_set`), when the last ping was sent, whether it was answered and, if not, why. `DELETE /api/settings/heartbeat` forgets it, and `POST /api/settings/heartbeat/test` sends one ping now and shows how it went, but does not count towards the **Heartbeat failing** notice or end a run of failed pings; only the pings after a pass do.

**What is sent.** One `GET` to the address, with no body and no header but `User-Agent: Panoptes`, which must be answered with a 2xx status within 10 seconds. A redirect is not followed and counts as a failure, so give Panoptes the address the monitor redirects to.

**When.** After every pass of the pipeline that is recorded, so about once each interval set under Watching. A source out of reach, or a stream that fails, does not stop the ping: Today and the alerts tell you about those.

**When nothing is sent**, so that the monitor reports the hub as down:

- the hub is stopped, or a pass could not be recorded, for instance because the database is unavailable;
- a pass stopped early, because of an error or because another run took over its lease;
- the hub's notification loop has not started or ended a step for more than 11 minutes, so alerts and the digest would not be sent;
- one of the notification loop's steps, such as sending the deliveries that are due, has done nothing but fail for more than 11 minutes;
- the day's digest has failed long or often enough for the **Digest not sent** notice, until a digest is made. The hub remembers this only while it runs, so after a restart it pings again until the digest fails long or often enough again;
- no address is stored.

`panoptes run-once` never pings. When three pings running fail, the notice channels are told once with **Heartbeat failing**, and a ping that is answered ends the run. The reason is one of these sentences:

| Reason | Sentence |
|---|---|
| No connection | The monitor could not be reached. |
| No answer within 10 seconds | The monitor did not answer within 10 seconds. |
| A 3xx status | The monitor answered with a redirect; give Panoptes the address it redirects to. |
| Any other status that is not 2xx | The monitor answered with an error status. |

## Dry run

The dry-run setting covers notifications as well as the model. With it on, nothing is sent: each delivery that comes due is written to the hub's log at `INFO`, as the plain text it would have carried and with the channel's name, and ends as `logged`, so it is never sent later. A test send is logged the same way. `panoptes run-once --dry-run` prints the deliveries of the notifications its own pass made, under the requests it would have sent to the model, and marks them `logged` too, leaving every older delivery for the hub to send as the setting says; with `--json` they are `notifications` in the `dry_run` object, each with its channel and text. So an alert that pass makes, a hard rule's included, is printed and never sent, and if the hub is running it may claim and send that alert before `run-once` gets to it, since the two share the notification log.
