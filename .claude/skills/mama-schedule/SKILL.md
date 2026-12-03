---
name: mama-schedule
description: 'Book, move, confirm or cancel appointments (meetings, calls, demos, site visits) for accounts you own, and answer "what''s on this week". Use for "book Kestrel Tue 2pm", "move it to Thursday", "cancel the Nimbus demo", "what''s on today/this week", or after a meeting request is accepted.'
---
# mama-schedule

## When to use
- "Book a call with <company> <day> <time>", "move it to Thursday 3pm", "confirm the Nimbus demo", "cancel tomorrow's meeting".
- "What's on today / this week?", "am I free Thursday afternoon?".
- From **mama-replies** (a meeting request) and **mama-handover** (the next meeting the rep agreed).

## Before you start
- Who: the account's `owner`, or the manager (rules 6, 16). A rep sees and books only their own accounts.
- Scripts: `appointments.py` and `build_books.py` (calendar Phase 3), `busy_import.py` (Phase 6, for calendar sync). If missing, say which phase adds them and stop.
- Re-read the account page and the contact page now (rule 17). The contact must be on the account page (rule 5) and not suppressed (rule 2); the script refuses otherwise.
- Times are the **account's market time** (`knowledge/markets.yaml` tz: SG/MY UTC+8, IN UTC+5:30). If the rep gives a time in another zone, convert it and say both.

## Steps
1. Work out account, contact, day, time, length (default 45 min) and kind (meeting | call | demo | site_visit). Ask only for what is missing; resolve "Tuesday" to a date in the market's week and read it back ("Tue 18 Nov 14:00 SGT").
2. Check first, write nothing: `python3 scripts/appointments.py add --account <id> --contact <contact-id> --start "<YYYY-MM-DD HH:MM>" --minutes <n> --kind <kind> --title "<short purpose>" --status <tentative|confirmed> --dry-run --json`. Read any `warnings` back (holiday, weekend, outside 08:00–19:00, overlap, past date).
3. On the rep's "yes", run the same command without `--dry-run`. A confirmed booking appends the `meeting_booked` touch and the `appointment` log line itself; never write either by hand.
4. Changes: `appointments.py confirm|cancel <apt-id>` (cancel takes `--reason`) or `reschedule <apt-id> --start "<YYYY-MM-DD HH:MM>" [--minutes n]`, each with `--dry-run` first when warnings are possible. Outcomes (`held`, `no-show`) belong to **mama-handover**.
5. "What's on": `python3 scripts/appointments.py list [--from <date>] [--to <date>] --json` (the manager may add `--rep <id>|all`). After any write, refresh the calendar data: `python3 scripts/build_books.py --rep <me>`; `wiki/books/<me>.calendar.json` also holds follow-ups due, renewals, claim lapses, events and holidays for the same window.
6. "Sync my Google Calendar" (busy times only, ADR-0010 addendum):
   - Ask first: "Import your busy times (start and end only, no titles) for the next 30 days?" Continue only on yes.
   - Use the claude.ai **Google Calendar connector's read tools only** on the rep's own primary calendar, from yesterday to +30 days, preferring a free/busy query over listing events. If the connector isn't authenticated, run its `authenticate` tool, give the rep the link, and stop until they're done.
   - Save the tool's raw JSON to a temporary file **outside the repo** (the session scratch folder), then run `python3 scripts/busy_import.py --file <that file> --approved --json`. Report the block count and the `dropped_fields` (names only, never values), then delete the temp file and run `python3 scripts/build_books.py --rep <me>`.
   - Never quote event titles, attendees or descriptions, even in chat; never import a teammate's calendar.
7. **Send the calendar invite** (ADR-0011; only when the rep asks, e.g. "send the invite", "invite Mei to it"):
   - Only in the rep's own Claude Code session: never from the console, the runner or a VAM. If env `MAMA_RUNNER` is set, stop.
   - Preview (read-only): `python3 scripts/appointments.py invite <apt-id> --preview --json`. It re-checks owner, contact, suppression and the date, works out the action (create; update after a reschedule; cancel after a cancellation) and writes the exact connector call to `log/outbox/<preview>.json`. If it refuses (invites off, no email, already up to date), say why and stop.
   - Show the rep exactly what goes out: action, guest email, title, date and time in the market zone, Meet link or location, the description, and any warnings. Ask: "Send this invite to <email>?" Wait for yes.
   - On yes, call the tool named in `tool` with **exactly** the `arguments` from the preview (no edits). Claude Code asks the rep to approve this call; that click is the approval. If it is refused, stop and say nothing was sent.
     - Codex (no ask rule): don't make the call; show the rep the preview and let them create the invite in Google Calendar themselves.
   - Save the tool's JSON result to a temporary file **outside the repo** (session scratch), run the `record` command from the preview with `--event-file <that file>`, then delete the temp file. Report `recorded` (sent or error) and any `problems` in plain words; an `error` means the event differs from what was approved: tell the rep and offer to fix it in Google Calendar.
   - If the connector isn't authenticated or lacks calendar permission, run its `authenticate` tool, give the rep the link, and stop until they're done.
8. Offer the obvious next step: **mama-brief** for an appointment in the next 24 hours; a confirmation note through **mama-draft** (never sent from here; the rep approves sending in **mama-send**).

## Never
- Book, move or cancel without the rep's explicit yes for that change.
- Book for an account you don't own unless you are the manager (rules 6, 16), or with a contact who isn't on the account page (rule 5) or is suppressed (rule 2).
- Create, change or delete a Google Calendar event except through step 7 (a preview, the rep's yes, the approved connector call with the preview's exact arguments, then `--record`). Never add guests the preview doesn't list, never RSVP for the rep, never touch a teammate's calendar. Messages still go through drafts and **mama-send** (ADR-0007).
- Change `stage` or `owner`; edit `log/appointments.csv` or `log/touches.csv` by hand.

## Finish
- Summary, 1–3 lines: "Booked Kestrel Physio · Tue 18 Nov 14:00–14:45 SGT · discovery call with Mei Lim (confirmed). No clashes. Brief tomorrow morning?"
- Log: written by `appointments.py` (`appointment | <me> | accounts/<id> | booked … (confirmed) apt-…`).
- Only when the session contains `MAMA_CARDS=on` (`a2ui` surfaces, docs/UI.md §2): one surface bound to `wiki/books/<me>.calendar.json` listing the window's items. Bind every number and date with `{"path": …}`; the rich calendar components arrive in Phase 4.
```a2ui
{"surfaceId":"schedule_week","title":"This week","agent":"mama","dataRef":"wiki/books/mei.calendar.json","components":[{"id":"root","component":"Column","children":["next","items","go"]},{"id":"next","component":"Callout","tone":"neutral","text":"Kestrel Physio is next: Tue 14:00 SGT. No clashes this week."},{"id":"items","component":"DataTable","rows":{"path":"/items"},"columns":[{"key":"start","label":"When"},{"key":"title","label":"What"},{"key":"kind","label":"Kind","format":"status"},{"key":"status","label":"Status","format":"status"}],"empty":"Nothing scheduled."},{"id":"go","component":"ActionBar","actions":[{"label":"Brief me on the next one","prompt":"/mama-brief kestrel-physio"}]}]}
```
