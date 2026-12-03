# ADR-0011: Google Calendar invites, approve-then-send

- **Status:** accepted (2026-12-03, by the manager). Amends the ADR-0010 addendum, which kept Google Calendar
  read-only. Follows ADR-0007 (approve-then-send).
- **Context:** Reps book meetings in Sales Mama (`appointments.py`), then re-type them into Google Calendar and
  send the invite by hand. The manager asked for Sales Mama to put the meeting in the rep's Google Calendar and
  invite the customer. An invite makes Google email the contact, so it is outward contact. It needs the same
  safeguards as an email: re-checked now, shown in full, approved by the rep, and logged.
- **Decision:**
  1. **The rep's own connector.** The agent uses the rep's claude.ai Google Calendar connector (`create_event`,
     `update_event`, `delete_event`), on the rep's primary calendar only. No Google Cloud project, OAuth client or
     token in the repo.
  2. **Preview, then one approved call.** `appointments.py invite <apt> --preview` re-checks the owner, the
     contact (rule 5), suppression (rule 2) and the date. It works out the action: create; update after a
     reschedule; or cancel after a cancellation. It then writes the exact connector arguments and their hash to
     `log/outbox/inv-*.json`. The agent shows the rep the invite and, on their yes, calls the connector with those
     arguments unchanged.
  3. **The click is the approval.** `.claude/settings.json` lists the connector's event-writing tools (and
     `respond_to_event`) under `ask`, so Claude Code shows the rep each call and waits for their approval. The
     console and the runner run headless, so they can never send an invite.
  4. **Checked and logged.** `appointments.py invite --record <preview> --event-file <result>` compares the created
     event with the preview: title, start, end, and guests (the contact only, plus the rep). It writes
     `log/approvals.csv` (channel `calendar`, step create | update | cancel, ref `gcal:<event id>`, decision `sent`,
     or `error` with the differences) and a `send` line in `wiki/log.md`. The appointment row is unchanged; its
     `ref` stays the source that asked for the meeting.
  5. **A separate switch.** `knowledge/sending.yaml` `calendar_invites: true|false` (manager) is independent of
     email and WhatsApp `enabled`. The runner never sends invites.
- **Consequences:**
  - Rule 8 still holds for reading: busy imports keep start and end only. Invites carry only the appointment's
    title, time, location or Meet link, and a one-line description naming the rep and the account.
  - A rescheduled or cancelled appointment needs a new preview and approval to update or cancel the invite;
    nothing changes in Google Calendar on its own.
  - The connector must have calendar permission. If it lacks it, the rep re-authorises it in claude.ai
    (Settings → Connectors → Google Calendar).
