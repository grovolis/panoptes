# Panoptes: routines

Status: approved by the owner on 4 December 2026, with the answers of section 9. Slices 1 to 3 are built, with the departures section 10 names; slices 4 and 5 are not.

This is the design that item 7.2 of `2026-12-04-web-redesign.md` asks for. It covers the hub's side of routines and the Hosts panel that shows them (5.4), and it departs from `2026-11-10-panoptes-design.md` only where section 4 adds two observations; each departure is noted there when its slice is built.

## 1. What a routine is

A routine is a job that logs on a schedule: a backup every evening, an archiver every hour, a clean-up on Wednesdays. Panoptes recognises it from when its lines begin, and then notices when a run does not come or does not end.

- **Its lines.** Either a whole stream that is idle between runs (a `backup` container), or one pattern of a stream that logs all the time (the line that opens a nightly clean-up inside an application's log). The first is a stream routine, the second a pattern routine.
- **Its schedule.** A period and a phase: every hour (or every 2, 3, 4, 6, 8 or 12 hours) at a minute past the hour; every day, or every weekday, at a time; once a week on a day at a time. Times of day are in the digest's time zone, as quiet hours are, so that a job kept by local time keeps its time across a change of the clocks. An hour is the finest period, as it is for the hub's other rhythms.
- **A run.** A burst of its lines: from a line that comes after at least 20 minutes without one, to the last line before the next such gap. A run is *running* while its last line is less than 20 minutes old.
- **Missed.** No run began by the end of its slot: the expected time plus the tolerance (section 2) plus a grace of a quarter of the period, at least 15 minutes and at most two hours. A backup expected at about 19:10 is missed at about 21:25.
- **Late.** A run that began after its slot but before the next one, or that took more than twice its usual length. Late is drawn, never raised.
- **Overran.** A run still running after three times its usual length and 30 minutes more than it, whichever is later, and at least 15 minutes.

It differs from the two things the hub already knows.

- **Quiet hours** (`learning/rhythms.py`) hold back alerts in hours that are loud by design. They say when a stream is noisy; a routine says when it must be heard from. The two can sit on the same stream.
- **A silent stream** (`pipeline/runner.py`'s `silent` observation) is one that logged in almost every hour and has stopped for `silence_after_hours`. It knows nothing of a job that runs once a day, which is what a routine adds. Where both apply, section 4 says which wins.

## 2. Detection

### 2.1 What is stored for it

Nothing the hub keeps today tells runs apart. `stream_hours` counts lines by the clock hour, which cannot say "19:10" or how long a run took, and a pattern keeps only its count and its first and last sighting. A new record is needed, and it is kept cheap by writing only when something begins after a gap.

- `patterns` and `streams` each gain `burst_start_ms` and `burst_lines`: the start of the present burst and its lines. The pass already writes a pattern's `last_seen_ms` and a stream's `last_event_ms`; in the same statement, when a line comes 20 minutes or more after the stored last sighting, the burst that ended there is written to `bursts` and a new one begins.
- `bursts` holds each closed burst: the stream, the fingerprint (empty for the stream as a whole), its start, its end and its lines. A pattern that logs all day makes one burst; one that logs hourly makes 24 a day. A stream writes at most 500 bursts a day, and its patterns' bursts past that are counted in the run's funnel rather than written, since a stream whose patterns come and go that often has no routine to find among them.

The times are the lines' own, so a read that catches up after an outage or a restart of the hub records the runs that happened meanwhile.

### 2.2 The search

A new producer, `learning/routines.py`, runs in the nightly step after rhythms. It reads the bursts of the last 28 days in one query, and for each series (a stream as a whole, or one pattern) takes the starts and tries each period in turn: the divisors of a day from an hour up, a day, weekdays, a week. The first that fits wins.

- **Phase.** The circular median of the starts, by minute of the period in the digest's time zone.
- **Tolerance.** Three times the median distance of the starts from the phase, rounded up to five minutes, between 5 and 30 minutes (2 and 10 for periods under a day). Over five minutes the cadence is worded "at about".
- **Hits.** A slot is judged only when every clock hour it touches was read whole (`stream_read_hours`) and its host has no `outages` row across it. A judged slot is hit when a start falls within the tolerance of the phase.
- **Enough history.** Hourly: three days, with at least 90 % of the judged slots hit. Daily: ten hits in the last 14 days and at least 80 % of the judged days. Weekdays: the same over the weekdays of the last 21 days, with no runs on the last two weekends. Weekly: four weeks of four.
- **A schedule, not chatter.** At most 10 % of the series' starts fall outside the slots. A stream routine also needs the stream to be idle between runs: at most 10 % of its lines outside its bursts in the slots.
- **One job, one routine.** A job that writes several patterns each run would be found once for each. Pattern series whose hit starts fall within 20 minutes of each other on the same days are one routine, named by its earliest pattern, and a stream routine absorbs the pattern series of its own stream.
- **Its length.** The median and the 90th percentile of the closed runs' lengths, from the earliest start to the latest end of its members.

A stream routine is preferred to a pattern routine. The search is a few thousand starts at most and runs in well under a second; it needs the 28 days, so like rhythms it waits while `keep_runs_days` is under 30 and says so in a sentence on the Learning page.

### 2.3 No model

The model is not involved. A routine's default name is its stream's name with a capital ("backup" becomes "Backup"), and a pattern routine shows the pattern it begins with, as the redacted template the hub already keeps, rendered as text. No log text leaves the hub for this, so the privacy levels are untouched.

## 3. Learning

- **Suggested, not assumed.** A routine found is offered as a suggestion of kind `routine` in the existing inbox, with its dedupe key the stream and fingerprint, its evidence the hits and the length, and the producer's usual cap of three a day, the strongest first. Accepting writes a `routines` row with `origin` `suggestion`; undoing deletes it. Nothing is noticed of a routine the owner has not accepted, since a wrong schedule would make a false miss every day, and Panoptes is built to stay quiet.
- **Seen before accepted.** The Hosts panel lists an offered routine under the accepted ones as "Offered on the Learning page", so that the panel shows what has been found from the first night.
- **Naming.** Accepted under its default name; the owner renames it on the Hosts panel. A name is at most 60 printable characters after trimming, is refused when the redactor would change it, and like a network label is never sent to a model or put in a notification. Notifications name the stream.
- **Editing.** The owner can rename a routine, choose whether a miss alerts or waits for the digest (section 4), and forget it. Forgetting deletes it and its runs, and the routine is not offered again for 90 days, as a dismissed suggestion is not.
- **Keeping it current.** The usual length is updated each night from the last 14 closed runs; it is a figure, not a rule, and changes nothing the owner chose. A schedule that has moved (the starts fit a new phase and miss the old one for seven days) is offered as a new suggestion replacing the routine. One missed for 14 judged slots in a row, or for 14 days if it is hourly, is offered for forgetting with the reason in words ("Not seen since Friday 21:02").

## 4. Noticing

The pass judges each accepted routine of every stream it read, for the slots whose end has passed since it last judged them, and writes each slot's outcome to `routine_runs`. Two observations come from it, keyed by the routine (`routine_missed:<id>` and `routine_overran:<id>`; section 10), and one routine has one issue at a time.

- **`routine_missed`**, "Backup was missed", titled with the stream's name. Opened when a slot is missed; it stays open while slots keep being missed and resolves when a run begins. Its severity is decided without the model, as the silent observation's is: `digest` unless the owner chose for this routine that a miss alerts. A miss has no lines to judge.
- **`routine_overran`**, "Backup running far longer than usual". Opened when a run overruns, with its start and usual length in its detail ("Running for 3 hours 37 minutes; it usually takes 40"), and resolved when the run ends. It goes to triage as other observations do, with the stream's recent sample lines, since what the job is doing decides whether it matters, as the scene's full disk shows.
- **Out of reach.** A slot is not judged while its host is out of reach or an hour it touches has not been read whole; it is judged when the stream has been read past its end, so that a run found in the backlog counts. A slot whose hours were never read whole, as when the source kept no logs that far back, is recorded as unknown and never as missed.
- **Maintenance.** A miss or an overrun is an observation that is not a hard rule, so one that begins in a window of maintenance is linked and held like any other issue (section 6.8 of the first design). A slot that falls inside a window is still judged; a container restarted mid-run often kills its job, which is worth the digest.
- **Quiet hours.** They hold a routine's alert as they hold any alert of its stream, until the hours end. A job inside its own quiet hours is therefore told of when they end.
- **A silent stream.** When a stream routine's stream has an open `silent` observation, its misses are drawn on the panel but raise no `routine_missed`, so that one silence is one issue. When a stream has an accepted stream routine whose period is longer than `silence_after_hours`, the silence check does not run for it, since the routine knows when to expect it.
- **Severity order.** `routine_missed` takes the silent observation's rung in `triage/severity.py`; the issue's and the stream's pins still win over it.

## 5. Storage

One migration, the next revision after the history of reach (0025, or later if stories lands first).

- `patterns.burst_start_ms`, `patterns.burst_lines`, `streams.burst_start_ms`, `streams.burst_lines`, nullable. The upgrade leaves them empty and the first line of each begins a burst.
- `bursts`: `id`, `stream_id`, `fingerprint` (empty for the stream), `start_ms`, `end_ms`, `lines`, indexed by stream, fingerprint and start.
- `routines`: `id`, `source_id`, `stream_id`, `fingerprint`, `members` (JSON, up to 20 fingerprints), `name`, `period_minutes`, `weekdays` (a bit set with Monday as bit 0, as quiet hours have it), `phase_minute`, `tolerance_minutes`, `usual_minutes`, `long_minutes`, `on_miss` (`digest` or `alert`), `origin` (`suggestion` or `owner`), `suggestion_id`, `created_ms`, `judged_ms`. Unique by stream and fingerprint.
- `routine_runs`: `routine_id`, `slot_ms` (the expected start), `start_ms`, `end_ms`, `state` (`ok`, `late`, `missed`, `unknown`, `running`), keyed by routine and slot.
- `pending_streams.routines`, for a restore, as a stream's quiet hours are held.

Bursts and runs are pruned with the stream hours after `keep_runs_days`. A routine is deleted with its stream. The rebuild document gains `routines` on a stream entry, as quiet hours are: the name, the fingerprint, the schedule and `on_miss`; its runs and bursts are history and are not exported, and a restored routine starts judging from the restore. The nightly copy holds everything, as before. `docs/backups.md` says so.

## 6. Routes and the web

- `GET /api/sources/<id>/routines?from_ms=` answers the host's accepted routines and its open `routine` suggestions: each with its name, stream, the pattern it begins with when it has one, its schedule as numbers, its state now, its last run that began, its usual length, the open issue if any with whether it needs the owner, and its judged runs since `from_ms` (the page's midnight six days back, eight days at most), from which the page makes a mark for each of its days. The words are the page's, not the route's.
- `PATCH /api/routines/<id>` takes a name or `on_miss`; `DELETE /api/routines/<id>` forgets. Both are behind a session, as every route is.

The panel is the reference's "Routines it has learned", Friday to Thursday.

- **The cadence.** The name and the schedule in words: "every hour", "every 6 hours", "every evening at about 19:10", "every night at 03:30", "every weekday at 07:00", "Wednesdays at 11:00". The part of the day is night before 05:00 and from 22:00, morning to 12:00, afternoon to 17:00 and evening to 22:00.
- **The line under it.** Chosen in this order: "Tonight's is still running after 3 h 37 min" for an overrun; "Missed on Tuesday; ran 6 of the last 7 nights"; "Last ran 6 days ago" when nothing ran in the week; "Took 14 minutes last night; it usually takes 5" for a late run; "Ran 7 of the last 7 nights" otherwise; "Ran this week" for a weekly one.
- **The dots.** One for each day: filled for a day it ran, hollow for a miss, ringed for late, nothing on a day it was not due, and nothing with a word for a screen reader for unknown. A routine of a period under a day is filled on a day it ran in at least 90 % of the judged slots, hollow when it ran in none and ringed otherwise. Today's dot while a run is going is the amber mark only when its overrun needs the owner, since amber is only that; an ordinary run in progress is the ringed mark with "Running now". The row is named for a screen reader ("Ran on 6 of the last 7 days, missed Tuesday").
- **Elsewhere.** The issues are ordinary observations, so the overview, the Issues page, the digest and alerts show them as they show the rest, under the stream's name. The Learning page shows the `routine` suggestion with its cadence and evidence. The services table of 5.4 is unchanged.

## 7. Tests and acceptance

- Unit tests over synthetic bursts for each period, a weekday job, a job that drifts by a few minutes, a job that moved, chatter that is not a schedule, a stream routine absorbing its patterns, a slot over an outage (unknown, never missed), a run found in a backlog, the change of the clocks in Europe/London, and the cadence words.
- The pass: bursts written only after a gap, the daily cap, `routine_runs` outcomes, both observations opening and resolving, the silent observation winning, and a miss inside a window of maintenance held.
- An integration journey from a stream that runs a job each evening, through the suggestion, its acceptance, a miss reaching the digest, an alert when `on_miss` is `alert`, a rename, a forget and the rebuild document.
- The scene holds db-1's three routines as the reference has them, accepted: Backup every evening at about 19:10, running since 19:10 and overrunning, its overrun the issue the scene now seeds as a log issue, so that the reference's other pages keep its title; WAL archive (renamed by the owner) every hour, last run Friday 21:02, its misses under the muted silent observation; Vacuum every night at 03:30, seven of seven. Its bursts come from the same jobs that write its stream hours, so the two agree.
- `make compare` on Hosts differs from the reference only where its data is amended: the other hosts' lines that need a run's text ("Failed today after three tries", "Skipped last night: a push was in progress", "Skipped on Tuesday, when the database was away") take the hub's words.

## 8. Slices

Each is one pull request, tests first.

1. Bursts: the columns, the table, the pass writing them, pruning. Nothing shown.
2. The producer and the suggestion, stream routines only, with the Learning page's card and the routes; the Hosts panel with its cadence, line and dots, the scene's three routines and the comparison.
3. Noticing: `routine_runs` judged by the pass, both observations, the silent rule, `on_miss`, rename and forget, the rebuild document.
4. Pattern routines: grouping, the pattern on the panel.
5. Moved and gone: the two follow-up suggestions.

## 9. Open questions

The owner answered all five on 4 December 2026, each as recommended.

1. **Suggested or learned silently?** Answered: suggested. A routine found is offered in the Learning inbox and watched only once accepted, and an offered one shows on the Hosts panel as offered.
2. **Should a miss alert by default?** Answered: no. A missed run goes to the daily digest, and "Tell me at once" is a choice for each routine.
3. **Should the model name a routine?** Answered: no.
4. **Pattern routines in the first cut?** Answered: later. Only stream routines are built now (slices 1 to 3); pattern routines and the moved and gone follow-ups (slices 4 and 5) wait.
5. **Telling why a run failed or was skipped?** Answered: not planned. The reference's lines that need it take the hub's words.

The owner also noted that amber is only for an overrun that needs the owner, so the reference's amber dot for a run in progress that does not is not carried; its data is amended so that a run in progress is amber only when it needs the owner.

## 10. As built

Slices 1 to 3 are built, stream routines only, as the owner decided. Pattern routines (slice 4) and the follow-up suggestions for a routine that moved or is gone (slice 5) are not built: nothing groups patterns or searches them, and a schedule that moved or a routine that stopped is drawn on the panel and told by its misses, but not offered for replacing or forgetting.

**Bursts.** Each stream and each pattern keeps its present burst in `burst_start_ms` and `burst_lines`, set in the statement that already moves its last sighting on: `save_last_event` for the stream, the patterns' upsert for a pattern, after one read of the stored values in the same transaction. A batch's lines are gathered into bursts by their own times as the batch is sorted (`pipeline/bursts.py`), so a backlog read in one batch tells each of its runs; a line older than the present burst's end joins it rather than beginning one in the past. A burst a gap closes is inserted into `bursts` in the stream's transaction. The cost is one more read of the stream's row and of the patterns already read for the cap, and one insert of the bursts a batch closed, most often none. Only the stream's bursts are written. The patterns' columns and the `fingerprint` of `bursts` are in place, and `add_patterns` and `add_bursts` take a pattern's bursts, but the pass gathers none, since nothing would read them before slice 4: **slice 4 must turn pattern bursts on** in the pass's sorting (`runner.py`, where the stream's are gathered), and pattern routines will then start with no history, and are offered only once the search has its two to four weeks of their bursts. The daily cap of 500 counts every burst of the stream that began on the same UTC day, the stream's own written past it; what it drops is counted in the pass's summary (`bursts_not_recorded`), not stored in `runs`. The overflow pattern keeps no burst.

**Storage.** Revision 0027 holds it all: the burst columns, `bursts` (indexed by stream, fingerprint and start, and by start for pruning), `routines`, `routine_runs`, and a `routines` column on `pending_streams` for a restore. A weekly routine has a period of 10080 and one day in `weekdays`. Its downgrade deletes the routine suggestions, as 0023's did for quiet hours, so that no Undo names a routine that is gone.

**The search.** As section 2.2, with these departures. A daily routine is held to the last 14 days, a weekday one to the last 21, since 14 days hold only ten weekdays, and a weekly one to all four of the last four weeks; the hits and judged slots offered as evidence are those of that span, and an hourly routine's from its first run. A series with more than twice as many runs as slots is chatter and skipped before the median. A series whose runs usually take more than half the period is not offered: it is a stream that logs most of the time and stops on a schedule, such as a service stopped for half an hour each night for a backup, whose bursts would otherwise read as a job that runs 1410 minutes. A stream's latest run stays open on the stream until the next one begins, so the search reads it from there once its last line is a gap old, as judging does; without it a weekly job would never show four whole weeks, and a daily job would be a day short. The producer waits only while `keep_runs_days` is under 30, with the sentence on the Learning page; it does not wait for 28 days of bursts, since the rules above need two weeks at most. Accept does not ask the search again, as rhythms does: it refuses a stream that is gone or already has a routine, and writes the routine from the proposal. Forgetting marks the suggestion it came from dismissed, so that it is listed among the recent decisions, where Undo offers it again.

**The clock a routine keeps.** Most containers keep UTC whatever the hub's digest zone, so a schedule is fitted twice, by the digest zone's clock and by UTC's, and the better fit is kept (more of its slots hit, then more hits), the zone's on a tie; revision 0027's `routines.frame` says which (`local` or `utc`), and judging lays the slots out by that clock, so that changing the digest zone never moves a UTC routine. Within a window with no change of the clocks the two fits are the same, and a daily or weekly routine is then kept as `either`, with the zone's distance from UTC in `learned_offset_minutes`: it is judged by the zone's clock and, once the clocks have changed, by UTC's as well, a slot filled by either clock's run counting, and the first slot one clock's run fills while the other's is missed settles the routine on that clock for good (a UTC one rewritten in UTC's minutes). A zone that keeps one distance all year, UTC itself among them, keeps the zone's clock, since the two never part, and so does a routine under a day on a tie, whose slots an hour's change would confuse with its own. A UTC routine's time is said with "UTC" after it, on the Learning page and the Hosts panel; one that may keep either is said by the zone's clock. The rebuild document carries the clock as `clock` (`utc`, or `either` with `offset_minutes`), left out for the zone's.

**Judging.** Each pass that reads a stream to now judges its routines (`store/routines.py`'s `judge_stream`, over `pipeline/routines.py`), over the slots since the routine was last judged and at most eight days back. A slot is judged once its deadline has passed, or earlier once its run has begun, so that a run going far longer than usual is told before the slot would have been missed; a run is the stream's burst that began within the slot's tolerance before it and its deadline after it, running while its last line is within the gap of now, late when it began after the tolerance or took more than twice its usual length. A slot with no run is missed only when every hour from its tolerance before to its deadline was read whole and its host had no period out of reach across it, and unknown otherwise; a run found in a backlog counts whatever the hours. A read cut short or unavailable judges nothing, and the routines' open observations are held rather than quieted.

**The observations.** Each has its own key, `routine_missed:<id>` and `routine_overran:<id>`, rather than one shared key, so that triage tells a miss from an overrun by its key; a routine still has one issue at a time, since a miss ends when a run begins and an overrun is a run going. Both are titled with the stream's name with a capital, never the routine's own name: "Backup was missed" and "Backup running far longer than usual". A miss says when the run was expected ("No run began by 19:10 on Thursday, within 130 minutes of when it usually does.") and takes the silent observation's rung in `base_severity` with the owner's choice, `digest` or `alert`; it stays open while the latest judged slot is missed and no run has begun since. An overrun says how long the run has gone ("Running for 3 hours 37 minutes; it usually takes 40.") and begins, for stories, at the run's start, so that it joins what began then, as the scene's backup joins the full disk. It goes to triage with that sentence alone, not the stream's recent lines, which the pass does not keep. A miss is not raised while its stream has an open silent observation, and the silence check does not run for a stream whose routine's period is longer than `silence_after_hours`. Maintenance and quiet hours hold both as they hold any observation that is not a hard rule.

**Routes and the panel.** `GET /api/sources/<id>/routines` answers each routine's judged runs since `from_ms` rather than a mark for each day, with its last run that began however long ago and its open issue with whether it needs the owner; the page makes the marks by its own days and the words, so that they are in the browser's zone. The panel's heading names the week ("Fri to Thu"). A routine's name is a button that opens it in place to rename it, choose "Tell me in the daily digest" or "Tell me at once", or forget it. Forgetting takes the routine off the panel at once with "Routine forgotten." and Undo in a toast, and the page deletes it only once the toast has gone, since its runs could not be had back; a page closed before then forgets nothing. The line also says "Running now" for an ordinary run going, "Last ran 6 days ago" when the latest slot was missed and the last run began more than two periods before, "Watched from its next run" before any slot is judged, and for a routine under a day "Ran on each of the last 7 days" or how many runs the week missed. A host with none says so and how routines are found. The Learning page shows the suggestion's title and evidence in its ordinary card ("Learn Backup as a routine, every evening at 19:10").

**The rebuild document** holds a stream's routine under `routines` (at most one): its `name`, `every_minutes`, `days`, `at`, `tolerance_minutes`, `usual_minutes` and `on_miss`, and `clock` when it is not the digest zone's, without a fingerprint, since only stream routines are built, and without its runs. A restore makes it the owner's and judges it from the restore; one of a stream not yet listed is held until the stream is.

**The scene and the references.** The scene holds db-1's three routines as accepted with a week of runs and the bursts of the same jobs, and the backup's issue is its overrun observation, keeping its title and its place in the disk's story. The hosts reference draws tonight's backup ringed rather than amber, since its overrun can wait, and its other hosts' lines that gave a run's reason take the hub's words for a miss; the overview and issues references draw the backup as an observation.
