# Panoptes: stories

Status: approved on 4 December 2026, and built on the branch of the web redesign; section 9 says where the build departs.

This is the design that section 7.1 of `2026-12-04-web-redesign.md` asks for before stories are built, and it answers the question about keeping a story that section 10 of that document leaves open. When a slice is built, its departures from the first release's design are noted there as a section beside 6.8, and 7.1 gains its "As built".

## 1. What a story is

A story is two or more open issues that began together, told as one row on the Issues page with a sentence saying why they belong together. Panoptes decides which issues are a story by a fixed rule over times and host names that it already stores (section 2). The model only writes the words: a title and one sentence of likely cause (section 4). With no model, a story still forms and still says why, in Panoptes's own words.

A story is not:

- **A maintenance window.** A window is opened only by a change Panoptes reads from Docker or Home Assistant, and explains the issues that began inside it (section 6.8 of the first design). An issue linked to a window is never put in a story, so the two never tell the same issues twice. Stories are for what began together with no recorded change behind it: a backup filling a disk, a database going away for two minutes, a crash cascade.
- **A topic.** A topic is the model's name for a problem, shared by issues on any host at any time, and the tidy-up merges topics that mean the same. A story is bounded in time and place, and the model cannot make or break one. Two members of a story may have different topics, and two issues with one topic months apart are never a story.
- **A fold.** The redesign removes the Issues page's folds by topic, health check and pattern; stories do not bring them back.

A story has no status of its own. It is open while any member is open, and is shown while at least two of its members are open and not set aside (muted, or severity `ignore`). One with fewer shown is drawn as the plain row of its remaining issue.

## 2. The grouping rule

### 2.1 When an issue begins

Each issue gains `onset_ms`, the time of the event at which it last began. An issue begins when it is created, when it returns after being resolved, when it gets worse (`escalated_ms`), and when it is seen again after two hours or more without being seen. The last covers the reference's replication lag, which was quiet from 13:50 and came back at 20:05 inside the long backup without ever resolving. A flapping issue does not begin again by coming back, since it would join a story every time it did. The lifecycle sets `onset_ms` where it already knows the previous `last_seen_ms`, in the same statement, so a pass costs no extra query for it.

Every time in the rule is an event time, never the time of the pass that read it, so that a host read late (an agent out of reach, a hub that was down) groups as it would have on time. The lifecycle's own times (`first_seen_ms`, `last_seen_ms`, `episode_started_ms`, `escalated_ms`) are those of the pass that saw the issue, not of its lines, so the onset is taken from the batch instead: the time of the first line of the batch in which the issue began, never later than the pass. A health check has no line, and begins at its pass. The gap of two hours is counted from the pass that last saw the issue to that first line, which is the nearest to event time the hub keeps without storing more.

### 2.2 Names a host

An issue names a host when its title or one of its stored samples, as redacted, contains the name of another enabled source, case aside, as a whole word: with no letter, digit, `-` or `_` directly before or after it, a `.` after it allowed (so `db-1.lan` and `db-1:5432` name `db-1`, and `db-10` does not). Names shorter than three characters, and names that are only digits, never count. The names are the sources' names only. Docker's own name for a host is not kept apart: the local Docker host's source takes its name from Docker's `GET /info` when it is first listed, and every other source is named by the owner, so the sources' names already include it. Nothing is stored for it: the step reads the samples of the few issues in the window it judges.

### 2.3 Joining

An issue that begins is judged, in the pass that records it, against the issues that began in the 24 hours before it.

1. **Began together.** It joins another issue whose onset is within 5 minutes of its own, when the two are on the same host, one names the other's host, or both name the same third host. Joining chains: an issue within 5 minutes of any member joins, so a cascade that unrolls over ten minutes is one story.
2. **Joined while it lasted.** It also joins a story that began on its host, or on a host it names, no more than 60 minutes before it, while at least two members were still going (seen in the 15 minutes before its onset). This is how the lag joins the backup and the disk: in the reference the backup and the disk begin at 19:10 and the lag comes back at 20:05, 55 minutes later, while both are still going.
3. If the issue it joins is in no story, the two form one. If it qualifies for two stories, it joins the one that began first. Stories never merge and never split.
4. An issue linked to a maintenance window at its onset, and an issue of a source still learning, is left out. An issue that loses its window's link by beginning again outside it is judged at that new onset.

An issue is in at most one story for each onset. When it begins again later it may join or form another story; its earlier membership stays with the earlier story, which then counts one member fewer. There is no limit on a story's size; the page draws eight lanes and counts the rest (section 5).

The numbers (5 minutes, 60 minutes, 15 minutes, two hours) are constants in the module, not settings. The maintenance cluster's two minutes is narrower because it groups restarts, which Docker times exactly; issues begin when their first line is logged, which can trail by minutes.

### 2.4 What the rule says in words

Panoptes writes the reason itself, from the rule, so that every story says why without a model: "These three began within 1 minute of each other on Tuesday at 02:10, on web-1, and each names db-1." and, for a late member, "Replication lag over 30 seconds began 55 minutes later, while both were still going." Without the model the title is "3 issues began together on db-1", or "on web-1 and db-1" across hosts. The model's sentence, when there is one, follows the rule's (section 4), as the reference's paragraph reads.

## 3. Storage

Migration 0026 adds:

- `issues.onset_ms` (BigInteger, not null), filled on upgrade with the later of `episode_started_ms` and `escalated_ms`, and an index on it.
- `stories`: `id`; `began_ms`, the first member's onset; `title` and `cause`, the model's words, null until written; `related`, the model's answer to whether the issues share a cause, null until written; `written_ms`; `written_members`, how many members the words were written for; `wordings`, how many times they were written; `tries`, failed attempts at the words; `resolved_ms`, set by the lifecycle when the last member whose story it is resolves, which is what housekeeping counts from; `created_ms`.
- `story_members`: `story_id` (cascade on delete), `issue_id` (cascade), `onset_ms`, `joined_by` (`together`, `names` or `late`), `named_source_id` (the host named, for the rule's words; set null when the source goes). Primary key `(story_id, issue_id, onset_ms)`; an index on `issue_id`. An issue's story is its membership with the latest onset.

The rule's sentence is not stored: it is built from the memberships when read, so it is always true of the members as they are.

On upgrade, the first pass judges the onsets of the open issues of the last 24 hours once, so the page has its stories at once; their words are written under the per-pass limit of 4.1.

**Keeping a story.** A story is kept while any member is open. Once all have resolved it is kept for `keep_resolved_days` after the last resolution (90 by default), and then the nightly step deletes it with its memberships, in chunks as the rest of housekeeping does. That is as long as its members' samples and hours are kept, which are what the story speaks of; an issue's own page and the 30 days of Where it hurts can say what an issue came with for as long as they show it. Keeping stories for good, as issue rows are, would grow without bound and serve no page.

**Backups and the rebuild document.** Stories are in the database, so the nightly copy and a restore from it keep them. The rebuild document carries configuration, not issues, and carries no stories.

## 4. The model's words

### 4.1 When

After a pass has triaged and planned its alerts, and while it still holds its lease, it asks for the words of each story that formed in the pass, and once more for each that has gained a member since its words were written and has stopped gaining (no member joined in this pass). A story's words are thus written at most twice in its life, and never delay an alert. At most five stories a pass are asked, the newest first; the rest wait for the next pass. A request that fails counts a try, and after three tries the story keeps Panoptes's words for good.

**One request for each story.** Triage asks per stream so that text in one stream's logs cannot sway the verdict on another's; a story is the one place where issues from several streams and hosts are read together, so each request holds one story and nothing else. It goes to the provider and model triage uses, at low effort, with at most 400 tokens of answer, reserved and settled in `model_calls` under the spending cap through `triage_gate`, as the tidy-up is. A call there records its `job` (`triage`, which the tidy-up also uses, `digest` or `learning`); the story's calls record `story`, so that what they cost can be told apart. It is not sent while dry run is on, while a cap is reached or with no model; `run-once --dry-run` and the dry-run log show it as they show the tidy-up.

### 4.2 What it carries

The fixed part says the members began together by the hub's rule, asks for a title of at most 70 characters and one sentence of at most 240 on what they likely share, and whether they share a cause at all. The data is one JSON document: the rule's words as facts (which members began within how many minutes, which host each names, which joined late), and at most 12 members labelled `m1`, `m2` and so on by onset, each with its host's name, stream name and image, kind, level, title, onset and last seen in ISO 8601 UTC, whether it is still going, its triage summary and cause if it has them, and its latest sample line, cut to 500 bytes. The count of members left out is given. The owner's notes and facts are not sent.

Every string is redacted again and hidden by the privacy level as a triage request's are, and cut to 2 KiB. Under Strict, addresses, hostnames, email and MAC addresses are hidden with the stable placeholders, the name of every source is hidden whole as in a topic (members' hosts and named hosts alike, so the rule's facts read "host-2" throughout), and the placeholders in the answer's title and sentence are put back before they are stored. Summaries and causes are words a model wrote after reading logs and are treated as logs.

### 4.3 The answer

`{"title": string, "cause": string, "related": boolean}`, with the strict schema where the provider takes one. The parser takes the shared `strict_json` and `too_deep`, refuses other keys, removes control characters, refuses a line break, and cuts each string to its limit on a word. A string that names a label (`m1`) is dropped, since the labels mean nothing to the owner. When `related` is false, the title and cause are not shown and the story keeps Panoptes's words; the model cannot remove an issue from a story, any more than it can open a maintenance window. An answer that cannot be read counts a try.

### 4.4 Escaping

The title and cause are text from a model that read logs. The web app renders them as text, as it does every summary; no notification carries them in this design.

## 5. Routes and the web

**Routes.** `GET /api/stories` returns the stories with at least two members open and not set aside: each with its id, title (the model's or Panoptes's), the rule's sentence, the cause when there is one, the hosts, the onset of the first member, its group (the most urgent of its members' groups, as `bucket` gives them) and its members' issue ids with how each joined. `GET /api/stories/<id>` returns one, resolved or not, with its members' titles, for the issue's page. The issue reads (`GET /api/issues`, the timeline and the issue's page) gain `story`, the id and the number of shown members, when the issue's story has two or more. There is no story route that writes: Resolve all and Mute act on each member through the existing routes, as the table's selection does, and Z undoes them together. Both routes are behind the session, by being registered.

**Stories view.** The switch's List becomes Stories, its default. A story sits in the group of its most urgent member, and its members leave their own groups' rows, so that the backup and the lag, which can wait, are told inside the story that needs the owner; the table still lists each under its own state. A row shows the title with "3 issues", "On db-1, began together" (or both hosts), a lane for each member on the shared axis (eight at most, then "and 4 more"), and the tail of its group ("Needs you" with the time, or "Recovered by themselves" when every member has stopped). It opens in place to the rule's sentence followed by the cause, the members as rows with their own lanes, the chosen member's detail, and Resolve all 3, Mute, the logs and the details for an agent. The search matches a story's title as well as its members'. `/issues?story=<id>` opens one.

**Table, panels and pages.** In the table a member's title is followed by "Story of 3", which opens the Stories view with the story open. The table's panel, the overview's panel for the chosen bar, and the issue's own page say "One of 3 issues that began together:" with the story's title and "Read the story". The overview's timeline is unchanged: its bars are already on a shared axis.

**What the reference amends.** The reference's two stories become the hub's words: the rule's sentence before the model's, and the hub's title when the scene stores none.

## 6. Tests and acceptance

- Unit tests over the rule, table-driven in the way of the redaction matrix: two onsets 5 minutes apart join and 5 minutes 1 second apart do not; chaining; two hosts that do not name each other do not join; `db-10` does not name `db-1`; a name of two characters never counts; a late member joins at 60 minutes with two members going and not with one; a resumption after two hours begins and one after an hour and a half does not; a flapping issue does not; a maintenance-linked issue never joins; an issue that qualifies for two stories joins the earlier; an issue read three hours late groups by its event times; a returned issue forms a new story and the old one counts one fewer.
- Unit tests of the request under Standard and Strict (no source name and no address in the body under Strict, placeholders put back in the answer) and of the parser (other keys, a line break, a label, too long, too deep, `related` false).
- Integration: the migration from 0025 with its backfill; the nightly deletion after `keep_resolved_days` and not before; the routes' guard; a journey in which a pass with the fake provider forms a story and writes its words, one with no provider keeps Panoptes's words, and one at the cap sends nothing and tries again after.
- Web: the Stories view draws a story's row, lanes and opening; "Story of n"; Resolve all with undo.
- `tests/scene.py` tells the reference's two stories by the rule, with no words supplied: the backup, the disk and the late replication lag on db-1 tonight, and the three issues on web-1 on Tuesday at 02:10 that name db-1. The scene's other 42 that can wait are spread so that no two on one host begin within 5 minutes, so that the rule forms no other story, and the scene stores the reference's titles and causes as model words for the comparison. `make compare` photographs the Stories view closed and with the disk's story open, the table with "Story of 3", and its panel.

## 7. Slices

Each is one pull request, tests first.

1. Onset, the rule and storage: `onset_ms`, migration 0026, `pipeline/stories.py` (the rule, which touches no database) and `store/stories.py`, the step in the pass, the nightly deletion, and `GET /api/stories`. No model and no page.
2. The web: the Stories view with Panoptes's words, "Story of n", the panels and the issue's page; the scene and the reference amended; the pictures approved.
3. The model's words: `triage/story_request.py` (building and parsing) and the step after alert planning, the dry run, `docs/privacy.md` (its table row gains the module) and a line in `docs/threat-model.md`; the reference's model sentences back in the scene.

## 8. Open questions

The owner answered all four on 4 December 2026, each as recommended.

1. **Keeping a story once its issues resolve.** Answered: a story is kept for `keep_resolved_days` (90 by default) after its last member resolves, and then the nightly step deletes it, as in section 3.
2. **The model writes the title too, not only the sentence.** Answered: yes. With no answer, Panoptes's own title and sentence show.
3. **The thresholds as constants.** Answered: fixed at 5, 60 and 15 minutes and two hours, constants in the module, to be looked at again after a month on a real hub.
4. **Taking an issue out of a story by hand.** Answered: not now.

## 9. As built

Built in the three slices of section 7, with these departures.

- **Event times.** The lifecycle's own times are the pass's, so an onset is the first line of the batch the issue began in, never later than the pass; a health check begins at its pass. The two hours of quiet are counted from the pass that last saw the issue to that line. "Still going", for a late member, is a line in the 15 minutes before its onset by the newest sample's time, which is a line's, where `last_seen_ms` would be the pass's and make a host read late look busy.
- **Names.** The sources' names only, as section 2.2 says; the local Docker host's source takes Docker's own name for the host when it is first listed. A host naming itself is no link. The hosts each issue names are worked once a pass, before the write transaction opens and in a thread, as a batch's text is: the texts of the issues that began and of those around them are read first, and one pattern of every source's name, longest first, is run over each issue's texts once, a shorter name within a longer one (`db-1` in `db-1.lan`) counting too. Joining on one host keeps the host both name for the words, so that the reference's Tuesday story says "each names db-1".
- **What is judged.** An issue is judged against those whose onset is within five minutes either side of its own, so that one read late joins those that began after it by event time; the late rule takes a story that began within the hour before it. A story the issue's partner already belongs to is preferred to forming a new one, then the story that began first. A window's issue is left out while its onset is no later than the window's limit; an issue of a source turned off is left out too. A window found after its issues were judged, as when a change is read late, takes them out of their stories too: a member a window explains is not read with the story, counted towards the two it needs to be shown, or counted as going for a late member, and a story left with fewer than two shown is drawn as the plain rows of its issues.
- **The first pass** after the upgrade is told by a mark revision 0026 leaves in `settings`, which the pass removes.
- **The rule's sentence** is made in the browser from the facts the hub returns (how many began together and within how long, when, on which hosts, the host they all name, and each late member with how long after), so that its times are in the browser's zone: "These three began within 1 minute of each other on Tuesday at 02:10, on web-1, and each names db-1." Two in one clock minute "began in the same minute". The hub's title is made on the hub. The facts are of the members shown, so that the sentence stays true of what the story draws once some are resolved or set aside: with one of those that began it shown, it names that one ("Disk nearly full began today at 19:10, on db-1.") and says each late member "began 55 minutes later", without saying what was still going; with none, it says "The issues that began this story today at 19:10 are no longer shown." and counts each late member from the story's beginning ("began 55 minutes after them"). The request for the words carries the same facts, counted from the story's beginning when none that began it is sent.
- **Routes.** `GET /api/stories/<id>` returns each member with its row as the list shows it, so that a story's lanes and opening need no other read; `GET /api/stories` gives a row only to the members the story draws, and `issue` is null for the rest, since on a busy hub most members are set aside and their rows were most of the list's weight. An issue's `story` carries the title too, for the panels.
- **The page.** A group shows as many of its first rows as before less the members a story took, and its "n more" takes from the group's total, which is of what the search and the chips found, only the members they would have found, and the line under the verdict counts rows, a story as one, as the reference counts its units. "Story of n" sits inside the table's name button and opens the story when pressed; the button's name says the issue is one of a story, and the panel's "Read the story" is the way to it from the keyboard.
- **The words.** `triage/story_request.py` builds and parses the request and `triage/story_pass.py` sends it after the pass's alerts, recorded in `model_calls` as `story`. The stories asked are those not yet worded, formed in the pass or left by an earlier one (a story at the cap or with no model is asked again later, without counting a try), and those worded once that now show more members than their words were written for and gained no member in the pass. Both the request and the count kept with the words (`written_members`) are over the members shown, not every member, so that a story with a member set aside is not asked about again on every pass; a story with fewer than two shown is not asked about at all. `stories.wordings` counts the words written, and a story is worded at most twice, as section 4.1 says. A provider's error and an answer that cannot be read each count a try. The answer's strings are cut on a word, once as answered and again once Strict's placeholders are put back. The reference's titles and causes are the scene's stored words.
- **Happened together, or caused (15 December 2026).** A departure from section 4: beginning at the same time is no longer enough for a story to state a cause. `pipeline/stories.py`'s `evidence` looks for something that ties the member `cause()` picks to another member: its container stopped (`obs:exited`, `obs:oom_killed` or `obs:restart_loop`) before errors on the same stream (`restart`), a host the owner said depends on its host (`depends`), another host's lines naming its host (`names`), another stream's lines naming its stream (`chain`), or a host, or a Home Assistant entity such as `climate.boiler`, that it names and another names too (`entity`). Evidence that ties two other members together is none, so that the member the page says to look at first is always part of it. A story with evidence is `caused`, and one without `related`; the view and `GET /api/stories` carry both `link` and `evidence`. The request carries `evidence` in the rule's facts and tells the model, when it is null, to state no cause and give an empty sentence. The parser enforces it: for a story with none it drops the sentence, and drops a title that states a cause by a connective (`because`, `caused`, `after`, `leads to`, an arrow, and the like); a verb that claims a cause by itself is left to the instructions. The view applies the same rule when it is read, so that words written before, or before the evidence went, claim no more than the members now shown bear out. The page follows the rule's sentence of such a story with "Nothing shows that one caused another." in place of a cause. The reference's tonight story, whose backup and disk share only their host and their minute, is now told as related, with a title that states no cause.
