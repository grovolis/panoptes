# Panoptes: redesign of the web app

Status: approved on 4 December 2026. Steps 1 to 10 of section 8 are built on this branch, step 10 to the designs of stories (`2026-12-04-web-redesign-stories.md`) and routines (`2026-12-04-web-redesign-routines.md`), of which stream routines are built and pattern routines are not, and step 11 is built.

This document covers the web app only. Where it departs from section 10 of `2026-11-10-panoptes-design.md`, each departure is noted there when the slice that makes it is built.

## 1. Why

The first release's web app shows log volume by host and a list of issues one to a row. It does not show how long a problem has lasted, which problems belong together, what changed in what is watched, or what Panoptes decided about a log line. The redesign shows those four things. Its look stays the standard one the owner chose: a dark and a light Graphite theme, Geist, a sidebar, tables.

## 2. Decisions made

The owner decided these on 4 December.

1. The sidebar replaces the top bar on every page, including Digests, Rules, Learning and Settings, which are not otherwise redesigned.
2. Where the hub does not yet have what a screen shows, the screen ships without that part and gains it when the hub does.
3. The four prototypes are in the repository as the reference.
4. The verdict stays the largest thing on the overview.

## 3. The reference

`docs/specs/2026-12-04-web-redesign/` holds four working pages over made-up data: `overview.html`, `issues.html`, `hosts.html` and `logs.html`. Each is one file with its own styles and script, uses the app's bundled fonts, and links to the others. Open one in a browser from a clone.

Before any app code is written the prototypes are amended once, so that they obey the rules of section 6, and then their styles and markup are frozen. A later change to how a page looks is a change to its prototype first.

## 4. How a page is accepted

A built page is accepted when it matches its prototype in pictures, not by eye.

- `tests/scene.py` is rewritten to tell the prototypes' story: the hosts `db-1`, `web-1`, `build-1`, `files-1` and Home Assistant on the networks Office and Warehouse, on a Thursday evening when the disk on `db-1` needs the owner.
- `scripts/compare.py`, which builds the hub as `scripts/screenshots.py` does (through `scripts/scene_hub.py`), photographs each prototype and the matching page of a hub built from the scene, at 1440 by 960 and 390 by 844, in the light and the dark theme, and writes the two pictures side by side with the pixels that differ marked. `make compare` runs it.
- A slice is done when its pages differ from the reference only in what the slice's own section lists under "ships later". Each slice amends the reference's data, never its styles, to what the hub can feed at that point, in the same commit as the scene. Two examples: bars drawn to the hour, and issues one to a row where stories are not yet built.
- The owner approves the side-by-side pictures of each slice before it merges.

The comparison needs Playwright and so is not part of `make check`. CI does not run it.

## 5. The screens

Each screen lists what it shows, what the hub already has for it, what ships first and what ships later. "Stored" means in the database; "returned" means some route gives it today.

### 5.1 The shell

A sidebar holds the brand mark, the navigation with its two counts, and the time to the next read. Below 860 px it becomes a bar across the top that scrolls sideways within itself.

- Has: everything. The read ring stays in the brand mark, as now.
- Ships first: the whole shell, on every page. The pages not redesigned keep their content and take the new frame.
- As built: the read ring is drawn in the foot beside the time, as the reference has it, and the mark keeps the kit's disc, since a ring at the mark's centre showed as a hollow where the reference has a disc. The prototype's switch for a quiet day is not built.

### 5.2 Overview

The verdict; under it one timeline, "What is happening, and since when": time across, hosts and their services down, each issue a bar from when it began to when it stopped. A bar's colour is the issue's type, amber is what needs the owner, a dashed bar keeps recurring, a hatched band is a maintenance window with its count, a diamond is an alert. A strip over the timeline gives lines read each hour and what was sent to the model. Under the timeline, the chosen bar's assessment, its trail and its log lines, beside what was handled today.

- Has: 24 hourly counts for each issue, returned; every hour of an open issue's life, stored (`issue_hours`); maintenance windows with their cause in words and their counts, returned; lines read each hour for each stream, stored (`stream_hours`), returned only summed by host; the day's funnel, returned.
- Ships first: the 24-hour view, with bars drawn to the hour; the strip of lines read each hour; maintenance bands; the panel for the chosen bar; the day's figures.
- Ships later: bars finer than an hour, which need sightings stored by the minute and are not planned. "Handled today" as a list (see 7.4) is built.
- As built: the timeline draws what needs the owner, what is still going on and what the owner was alerted to in the 24 hours, from a new route, `GET /api/timeline`. What stopped by itself and waits for the digest, and what is set aside, is counted at the end of its host's row ("Quiet, 19 can wait") rather than drawn, so that a hub with hundreds of open issues still has a timeline that can be read; the reference counts only what it draws there. At most 200 issues are drawn, what needs the owner first and then the newest, and a line under the timeline counts the older ones left out. A bar keeps recurring when its issue began before the 24 hours and is still going, or flaps. The 7-day view starts at midnight six days back, as the reference does, and is kept in the address (`/?range=168`, with the chosen bar): the same rule over a week from `GET /api/timeline?hours=`, a week at most, with the windows of maintenance of the week, bars still drawn to the hour, a tick at each midnight named by its day (every other day on a phone) and a resolved issue's words naming its day ("Resolved Monday"). The strip in both views now reads the timeline's own lines read and what the passes sent to the model in each hour, summed into six hours over a week, the second track stronger the more was sent, as the reference draws it, and its figures are those of the hours drawn. The reference's week is amended to the hub's: the lines and requests of each six hours as the scene keeps them, the out-of-memory bar to the hour, build-1's outage on Monday drawn on its host as a whole, and the build cache and the failed logins, which were never alerted on, left out. The panel keeps the issue's own first sighting, so it says "Since 19:10" where the reference, whose bar is drawn from 19:00, says "Since 19:00". The day's figures are those of the 24 hours drawn, so that the strip and the figures agree. Handled today lists, newest first, each window of maintenance of the 24 hours by the time of its change, its cause in the hub's words and how many issues began and stopped with it ("123 issues began and stopped with it. No alert."), and each alert whose issues have all resolved since, by the time it went, as "Alert sent:" and the issue's name, with when it resolved, from `GET /api/handled`; an alert none of whose deliveries went is "Alert not delivered:" instead; a row chooses its window or issue on the timeline. An alert whose issue is still open is not listed, as it was not handled without the owner, and an alert row gives the time the alert went where the reference gives the hour its bar starts ("09:40" for "09:00"). The reference's update of Home Assistant is amended to the hub's words for it.

### 5.3 Issues

Three views of the open issues, behind one switch.

- Stories: the groups by what to do stay. Within them, issues that began together are one row, with a sentence saying why they belong together and a lane for each on a shared time axis. A row opens in place.
- Table: an issue a row, with sorting, selection with Resolve and Mute for several at once, grouping by what to do or by host, a strip of the last seven days, and the chosen issue in a panel at the right.
- Where it hurts: a service a row and a day a cell for 30 days, shaded by the hours of trouble and coloured by the worst type, with a sentence naming the service to watch.

- Has: every column of the table but the seven-day strip, returned; the groups by what to do, returned as `bucket`; folds by topic, by health check and by pattern across hosts, returned; hourly history for the strip and for the 30 days, stored.
- Ships first: the table, without the seven-day strip; the list with a shared time axis over 24 hours, one issue to a row, under its present groups.
- Ships later: stories (see 7.1).
- As built, stories (step 10): the switch offers Stories, Table and Where it hurts, Stories first; it was called List until issues were grouped into stories. A story is one row in the group of its most urgent member, titled by the model's words or "3 issues began together on db-1", with "3 issues", "On db-1, began together", a lane for each member (eight, then "and n more") and the tail of the group: "Needs you" with the needing member's time, or the first member's last sighting and "Recovered by themselves" when every member has stopped. Its members leave their own groups, which show as many of their first rows as before less those members, and the line under the verdict counts the rows each group shows, a story as one, as the reference counts its units. The axis is headed "Told together when they began together" over the day and the week. A story opens to the rule's sentence, made in the browser from the facts the hub returns so that its times are in the browser's zone, followed by the model's cause; then its members with their own lanes, the chosen member's detail and Resolve all n, Mute, the logs and the details for an agent, which act on each member through the issues' routes with one Undo. Stories are read with the groups whatever the view, while the page is narrowed by no more than the search and the chips, and the search finds a story by its title or any member's. `/issues?story=<id>` opens one. In the table "Story of n" sits inside the name's button, so that it follows the name's last line as the reference sets it, and opens the story when pressed; the button's name says the issue is one of a story. The table's panel, the overview's panel and the issue's page say "One of 3 issues that began together:" with its title and "Read the story". The scene forms the reference's two stories by the rule alone, with the 42 that can wait and what is set aside beginning apart on their hosts, and stores the reference's titles and causes as the model's words; the references tell those two stories again with the rule's sentence before each cause, and the overview's panel names the disk's story.
- As built, steps 4 to 9: the list, which step 10 makes the Stories view, one issue to a row. The list's 7 days (`/issues?range=168`) draws each row's hours over the week from midnight six days back, read for the shown rows in one request from `GET /api/issues/hours`; until they come the day is drawn. The list reads each group from the existing `GET /api/issues?bucket=`, and every row's hours from the `last_day` and `present` it already returns, so no route was added; bars are drawn to the hour, a bar is dashed only while its issue still happens or flaps, and what can wait shows its latest three with the rest behind Show them. The windows of maintenance of the last 24 hours are the group "Explained by a change", and Set aside is the closing sentence, which shows its issues when asked and adds the ignore rules the assessments suggest. A row's tail is the overview's for what needs the owner or still happens and "Last seen" for the rest. A row opens in place, and the table's chosen issue opens in a panel, from the row or from its name, which is the button the keys move between and says whether the panel is open, with the assessment, the figures and the lines, the model's suggestion when it is something other than Resolve, Resolve, Mute, the logs, the details for an agent and the issue's own page; Mute is for a day, as on the overview, and the issue's page keeps every length, pins and reasons for a mute. The table holds every open issue outside Set aside, up to 200 in each group, and leaves out the reference's rows for maintenance; its last column is the seven days, a bar a day as tall as the hours the issue was seen that day (full from three, and full on every day for one still going since before the week), amber for what needs the owner, the type's colour otherwise, read for the whole table in one request and named for a screen reader ("Seen on 2 days of the last 7"). Where it hurts (`/issues?view=where`) reads `GET /api/issues/trouble`, every issue of the last 30 days not set aside, open or resolved, and the maintenance that explained the rest, in one request: a service a row, a host-wide issue under "The whole host", a day a cell shaded by the clock hours of trouble in it (the hub keeps nothing finer, so a day is never under an hour), a day something went on all through drawn light as the reference draws steady noise, amber for what needs the owner and hatched for maintenance alone; the type chips and the search narrow it, the services can be grouped by host, the sentence names the service to watch (and says "none this week" when its trouble was earlier), and a day opens beside the page with what happened then, each issue leading to its own page and a window to its issues. The month is one stop in the tab order, crossed with the arrow keys, and each day is a button named in words ("postgres on db-1, Thursday 3 December: 8 hours of trouble, observation at worst, needs you"). On a phone, where the reference's three columns run off the screen, the service and its trend share a line over the month, which takes the whole width. The reference's hover readout is left out, the day opening on a press instead. A month is drawn whole only while resolved issues, stream hours and passes are kept 30 days or more, which they are unless the owner set fewer than 30. The filters the reference has no place for (status, host, stream, severity, topic and window) are kept in the address, and a line under the chips says what they narrow to with the way back to every open issue; the picks that set them, the counts on the chips, the line of what changed since the last look, the band of suggestions waiting, folds, ticks on the list and the grouping by host of the list are gone. The line of keys keeps the way to turn them off, and at its end, while suggestions wait, a sentence counts them and leads to their review under the list's filters, on a phone too. The reference's data is amended to the hub's: one issue to a row, bars to the hour, the rows in the hub's order and groups, the tails, the group lines and the set-aside sentence in the page's words, the maintenance as the hub words and times it, and the table's counts; the scene's other 42 that can wait were last seen before the named three, and 72 of those set aside suggest an ignore rule. For this step the table's rows are amended to the hub's 55, the other 42 that can wait among them and the windows of maintenance left out, so that the comparison measures the table rather than how many rows it has; slow queries are drawn to the hour, an hour longer each day they came back; and Where it hurts reads the month as the hub keeps it, in whole clock hours, with the scene's earlier troubles of the named patterns, each since resolved, and the maintenance on each service its issues were on. A host as a whole is not counted among the services with trouble, so the closing sentence counts one more service without trouble than the reference, which counts it, and the sentence is left out when no service is left. The scene's other 42 that can wait come from the seven services that had trouble earlier in the month (postgres and replica on db-1, app and worker on web-1, the Bluetooth proxy, runner-1 and nextcloud), where they came from every service that logged today, so that the month shows where trouble gathers; the reference's table and month take those services, and the table's rows that began together the hub's order.
- As built, the page's reads: the totals are the same for every group, so only the first group's read asks for them and the others send `totals=0`, for which `GET /api/issues` answers `totals: null`. Where it hurts reads only the totals and its own `GET /api/issues/trouble`, without waiting for them; the groups and stories are read when another view is chosen. The pages' host and stream pickers read `GET /api/sources/streams` (each source's id, name, kind, whether it is on and its learning, with each stream's id, name and whether it is gone) rather than the dashboard.

### 5.4 Hosts

A list of hosts by network beside the chosen host. A host shows whether it was in reach over the last seven days, a table of its services (what each runs, its state, lines an hour, open issues, seven days of volume, its last line), what changed there, and the routines Panoptes has learned. The page's first sentence says how many services are new, gone or silent this week.

- Has: each stream's state (which already tells silent and gone), lines an hour, last event time and open issues, returned; when a stream was first seen, its image and when it was last listed, stored; stream changes (created, image changed, updated), stored and never pruned; a host's Docker and kernel versions, stored; the last 72 hours of out-of-reach marks, returned.
- Ships first: the list and the host; the services table with state, lines an hour, open issues and the time of the last line; "new since" and "silent for" from times already stored, once returned; what changed, from stream changes.
- Ships later: the text of the last line, which is not stored; "gone since", which has no time of its own and would be taken from when the stream was last listed; routines (see 7.2). The reach line over seven days (see 7.3) is built.
- As built: one page, `/hosts`, holds the roster and the chosen host, which `/hosts/<id>` names; the host's own page is gone. The roster is chosen with J and K as well as by pointer, unless the owner turned the keys off. The dashboard's streams now return their image, Home Assistant's own version of each part, when they were first seen and last listed, and each host when it was added and its Docker and kernel versions; `GET /api/sources/<id>/changes` returns the stored stream changes of the last seven days. A service is new when it was first seen this week, later than its host's first read, says "Recreated today", "Updated today" or "New image today" from a change since midnight, is silent for as long as since its last line, and is gone without a time; the sentence counts what is new this week and what is silent or gone now. The reach line draws the week from midnight six days back, as the reference does, from `GET /api/sources/reach`: each period out of reach and each window of maintenance on the host to the minute, a period still going up to now; its tail says "In reach all week", "Out of reach now", or how long the last period lasted and on which day ("Out of reach for 40 minutes on Monday"), with how many there were when more than one. The roster notes a period that is over by its day, and the page's sentence names it when one host had it, as the reference does. The table's seven days are a bar a day as tall as the service's lines that day against its busiest, from `GET /api/sources/<id>/hours`, each stream's lines by the hour over the week from midnight six days back, read once for the host and named for a screen reader; it shows only the time of the last line. What changed and the routines it has learned sit side by side, one above the other below 1180 px. The host's actions are Move to another network and Stop watching, with Rename for Home Assistant only, since a Docker host takes its name when it is added; what reaches the host (Test, Replace address, Replace token, Check the fingerprint again, Revoke, Show the snippet again, Remove) sits at its foot beside how it is read, and a paired agent offers no Compose snippet, which the hub shows only before pairing. Add a host opens the forms for a Docker host and for Home Assistant in place of the chosen host. The reference's data is amended to the hub's: the hosts in the hub's order with its counts, states and figures, the last read without its length, the versions the hub stores, the week of reach with build-1's Monday outage as the hub keeps it and the windows of maintenance to the minute, the changes as stored and worded by the page, the connection as the page says it, and the sentence with the outage; the seven days of volume as the scene's lines each day; the last lines' text stays as the reference drew it. The routines (7.2) are built: the panel lists db-1's three as the scene holds them, and the reference's data is amended to the hub's, tonight's backup ringed rather than amber, since its overrun can wait, and the other hosts' lines that gave a run's reason in the hub's words for a miss.

### 5.5 Logs

A stream's lines, each with what Panoptes made of it at its right edge: ignored by a named rule, seen before, new and judged harmless, or part of a named issue. A switch folds the lines into patterns with their counts. A strip of volume chooses a moment. One control hides everything that is neither new nor part of an issue.

- Has: the lines, read from the source on request and redacted, with time, level and text; each pattern's count and first and last sighting, stored; each issue's fingerprint, stored.
- Ships first: the new frame for the lines as they are now, with the volume strip, the period and the level filters.
- Ships later: the strip by the minute, which needs volume stored finer than the hour and is not planned. The margin and the patterns view (see 7.5) are built.
- As built: the head names the stream on its host ("postgres on db-1") over the reference's sentence: how many lines the period holds of those the hub read, the patterns they come down to, how many of those are part of an open issue and the share of the lines the owner's rules ignore; that the lines were read just now, redacted and not stored is said at the foot. Beside it are the stream, the period of 15 minutes, an hour (the default) or 24 hours, and Lines and Patterns; an address with one of the periods offered before, six hours or a day, opens the last 24 hours. Under them are the search, sent to the hub as the filter was, the levels as chips, which the hub filters by (`level`, Debug with Info and Critical with Error, a line that names no level with none), "Only what is new or part of an issue", which the hub applies before its limit as it does the level (`only=1`), and Follow live, the live tail as before, its new lines on top. The strip draws the stream's lines each hour over the last 24 hours from `GET /api/streams/<id>/hours`, whatever the period, since the hub keeps hours and nothing finer, where the reference draws the period's minutes; an hour not read has no bar, a bar reads that hour alone, with the reference's "Show everything again", and an hour is capped by the worst issue of the stream seen in it from the stored issue hours (amber for the one that needs the owner, else Error or Warning by its level, nothing for what is set aside), the cap named for a screen reader. A window an issue links to is shown the same way. The lines are 170 of the period, newest first: a sample of each pattern, its share of the lines spread over the period from its newest and one line at least of the rarest (`sample=1`), as the reference draws them, so that the disk's warning at 22:38 is shown among 1,391 connections; the foot says so, and a search, a level or Only narrows before the sample. Each line has its time, level and text, the redacted parts as tokens, and at its right edge what became of it, from the hub (see 7.5): "Ignored by your rule:" and the rule's note ("Ignored by one of your rules" for one without), "Seen before, nothing new", "New, sent to the model, judged harmless", "New, not yet judged", or "Part of:" and the issue's name with a mark in its type's colour, amber only for the issue that needs the owner, whose line is washed in amber; what is ignored or seen before is dimmed. A line opens in place with its pattern, how many lines share it in the period and when it was first seen, and Open the issue, Show only this pattern (`pattern=`, a window of its own with "Show everything again"), Open the rule or Add an ignore rule, which lead to the Rules page since it takes no rule half-written, and Copy the line. Patterns (`/logs?view=patterns`) is the reference's table of the read's patterns, those worth a look first and then the commonest, with the level, the lines, their share (left out below 1180 px), the first sighting ("today at 21:14", a day of the week, then a date), what became of it and Show its lines; on a phone it scrolls within the sheet. A line names no level when the hub reads none, as Postgres's own lines, and on a phone the level goes over the text rather than being hidden. The stderr mark and the custom range's two time fields are gone, a window coming only from a bar, a pattern or a link. The reference's data is amended to the hub's: the levels as the hub reads Postgres's lines, the hour's lines as the scene's stream holds them, the patterns as a pass masks them (a quoted string is `<str>`, a number with or without its unit `<n>`) with their counts and first sightings, the connections from one application, the slow queries as the issue's sample has them, the disk's warnings part of a log issue rather than an observation, and the reload at 17:47, which the scene does not log, left out; the strip by the minute and the sample's times stay as the reference drew them.

## 6. Rules

These stay, and the prototypes are amended to them before they are frozen.

- Nothing is set smaller than 13 px. The prototypes use 12 px in fourteen places.
- No `data:` or external address in a stylesheet. Three prototypes draw a select's arrow from one.
- A state is a mark and a word. Amber is only what needs the owner; red is only a host out of reach. A quiet day shows neither.
- `--ink3` draws marks and never text. No uppercase labels.
- WCAG 2.2 AA in both themes, with the contrast floors tested.

These change, in `web/src/tokens.test.ts` and `web/src/test-helpers.ts`, and in `DESIGN.md`, which is kept outside the repository.

- The token list gains four shades for cells and bars, and loses the watch window's own tokens when the lanes go.
- The class names `side`, `row`, `rest`, `toggle` and `wait` are on the list of deleted classes. The prototypes use them, so they are renamed when the styles are carried over.
- The rules pinned for the present ledger, lanes and top bar go with the parts they pin, each in the slice that replaces the part.
- `DESIGN.md` is rewritten from the built pages when the last slice lands, and no longer says that keyboard triage and a split issues view need a new decision.

## 7. Work in the hub

Each item names what it unlocks. None changes what Panoptes reads or sends.

### 7.1 Stories

Issues that began within a few minutes of each other on one host, or that name the same host, are grouped, and the model writes one sentence saying why. It needs a rule for grouping, a place to keep a story, and a request to the model that follows the privacy levels. It is the largest item and gets a design of its own before it is built.

As built (step 10): to the design in `2026-12-04-web-redesign-stories.md`, approved on 4 December 2026, with the departures its own "As built" section names. The rule, the storage (revision 0026), the read routes, the Stories view and the model's words are built.

### 7.2 Routines

A job that logs on a schedule is recognised, and a missed or late run is noticed. Nothing of this exists; `learning/rhythms.py` looks only for quiet hours. It gets a design of its own.

As built (step 10): to the design in `2026-12-04-web-redesign-routines.md`, approved on 4 December 2026, slices 1 to 3, with the departures its section 10 names. Bursts and their storage (revision 0027), the nightly search for stream routines offered as suggestions, the Hosts panel with its routes, the missed and overrun observations and the routines in the rebuild document are built. Pattern routines and the suggestions for a routine that moved or is gone are not.

### 7.3 History of reach

A table of the periods a host could not be read, with a start and an end. Today only the present outage and the events of its observation are kept.

As built: the table `outages` (revision 0025) holds each period from the host's first failed read to the read that reached it again, one open at a time for each host. The pass writes it where it marks a host out of reach and back (`store/pipeline.py`'s `mark_unreachable` and `mark_reachable`, through `store/reach.py`), and turning a host off ends the period, which a pass that began before and ends after does not open again. The upgrade fills it from what was stored, for the hosts turned on: the observations of a host out of reach, which start some minutes late and end some passes late, and the present outage exactly. The nightly step prunes a period `keep_runs_days` after it ended and keeps one still going. `GET /api/sources/reach?from_ms=` returns each host's periods and its windows of maintenance since the page's midnight six days back, eight days at most.

### 7.4 Handled today

A route that lists the day's alerts with their time and whether the issue has since resolved, and the day's maintenance windows. The link from a notification to its issues is already stored.

As built: `GET /api/handled` answers the alerts of the timeline's 24 hours, newest first, at most 50, each with when it was made and first delivered and the issues it concerned (those it was sent for, then those it covered) with whether each has resolved since, from `notification_issues`; and the windows of maintenance of those hours as `GET /api/maintenance` gives them. It reads only what is stored.

### 7.5 What became of a line

For the lines a request returns, the hub fingerprints each as the pipeline does and looks up the ignore rule that matches, the issue with that fingerprint, and the pattern's first sighting. Nothing new is stored. The verdict "judged harmless" comes from the issue's own verdict.

As built: `GET /api/streams/<id>/logs` makes each line's fingerprint and title from its redacted text with the pipeline's own `template`, `fingerprint` and `title_of` (`pipeline/became.py`), and answers with each line its pattern and what became of it: a rule that ignores it first, as in a pass (the stream's or a global rule, by fingerprint, title or pattern, tried with the matcher a pass uses, now `pipeline/ignore.py`), then the unresolved log issue of its pattern, which is new while triage has not judged it, judged harmless when its verdict before any pin was to ignore it, and otherwise part of the issue; a pattern with neither is new when it was first seen in the period read, or is not stored yet, and seen before otherwise. A rule is applied to every line, where a pass tries rules only on candidates, so that the routine lines a rule covers are said to be ignored by it. The lookups are batched over the read's distinct patterns, 500 to a query, with whether each issue needs the owner from the Issues page's own groups, and the stream's rules with their notes in one query (`store/became.py`); the owner's regex rules may take half a second in all on one read, past which the rest of it is told without them, and the answer says so (`rules_cut_short`), which the logs foot tells the owner. The route also answers the read's patterns (each with its lines, level, first sighting, newest line and what it is now, those worth a look first, at most 200 beyond those of the lines returned), what they fold into, and the names of the rules and issues the lines name; it takes `only=1`, `sample=1` and `pattern=` (a fingerprint), each applied before its limit, and a live tail names its period's start with `from_ms`, for what counts as new. `GET /api/streams/<id>/hours` caps each hour by the worst issue of the stream seen in it. Nothing new is stored.

### 7.6 Routes over what is stored

- An issue's hours over 7 and 30 days.
- A stream's first sighting, image and last listing.
- A stream's hours of volume.
- A host's versions.
- The runs of the day by the hour.

As built: `GET /api/issues/hours?ids=&hours=` (up to 200 issues and a month of hours, and one hour more, since a view of whole days counted from the page's midnight holds 721 after the clocks go back or in a zone half an hour off UTC's hours; the web app never asks for more), `GET /api/issues/trouble?hours=` (where it hurts, a month unless asked, the 1,000 seen latest held and the rest counted), `GET /api/sources/<id>/hours?hours=` (a week and an hour at most, as for a month), `GET /api/streams/<id>/hours?hours=` (a week at most), and `GET /api/timeline?hours=` (a week and an hour at most), which now also answers each host's lines read and what the passes sent to the model in each hour; `GET /api/maintenance` takes a week. Every one reads only what is stored.

## 8. Order

Each step is one pull request, tests first, with the side-by-side pictures in its description. As built, the owner decided on 4 December 2026 to ship the whole redesign as one pull request, with each step a run of commits in it.

1. This document, the amended prototypes, the scene and `make compare`. No change to the app.
2. The shell.
3. Overview, 24 hours.
4. Issues: the table, and the list on a shared axis.
5. Hosts.
6. Logs, in its new frame.
7. Routes over what is stored (7.6), then the 7-day overview, the seven-day strips and "Where it hurts".
8. Handled today (7.4) and the history of reach (7.3).
9. What became of a line (7.5), then the margin and the patterns view.
10. Stories (7.1) and routines (7.2), each after its own design.
11. `DESIGN.md`, the screenshots in `docs/images/` and the README's pictures.

As built, step 11: `DESIGN.md`, which is kept outside the repository, was rewritten from the built pages, with keyboard triage as built and the reference pages as the way a page's look is changed, and no longer says that keyboard triage and a split issues view need a decision. `make screenshots` pictures the overview with the disk's issue chosen and its panel, the Issues page opened on the disk's story, db-1 on the Hosts page with its changes and routines, the last hour of postgres on db-1 down to the disk's warning among the ignored connections, and the form to add a host, which `docs/agents.md` shows, apart from it; the README shows the hosts and the logs as well, and its words and those of `docs/notifications.md` no longer describe the lanes or the watch window.

## 9. Not in this redesign

- Setup, sign-in, and the content of Digests, Rules, Learning and Settings.
- Emails.
- A query language, dashboards the owner builds, metrics and traces.
- Asking Panoptes a question in words.

## 10. Open

- The prototypes were checked in the dark theme by screenshot only. The light theme and every click are checked in step 1, before the prototypes are frozen.
- Whether a story is kept once its issues resolve, and for how long, is for its own design. As built, the owner decided: for `keep_resolved_days` after its last member resolves.
