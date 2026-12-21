# ADR-0011: Outbound voice calls (checked, approved, scripted)

- **Status:** accepted by the manager (2026-12-21). Calling stays off until the manager sets `enabled: true` in
  `knowledge/voice.yaml` after the DPO confirms the voice guardrails for each live market. Amends AGENTS.md rule 14
  and the "calls are never automated" line in ADR-0007.
- **Context:** The team holds large lists of business phone numbers (e.g. 100,000 from the Dec 2026 company master).
  Reps cannot ring them all, and many reach a switchboard, an IVR or voicemail. Twilio can place calls and play
  audio; Inworld turns text into a natural voice. Automated calls are tightly controlled: Singapore's DNC Registry
  (PDPA Part 9), Malaysia's PDPA and CMA, India's TRAI TCCCPR (registered telemarketers only), and Twilio's own
  policy on artificial-voice calls. Rule 14 forbade automated calls outright.
- **Decision:**
  - **Two stages.** `scripts/phone_check.py` tests numbers without contacting anyone: format, market and line type
    (offline), then optional Twilio Lookup (basic validation free; line type paid, asked first). `scripts/call.py`
    places calls. Neither stores audio or transcripts.
  - **Approve, then call.** `call.py preview` builds a campaign (a phone-checked list, manager only; or contacts of
    accounts the rep owns) and shows every check, the exact script, the windows, an estimated cost and duration,
    and sample numbers, with a hash of all of it in `log/outbox/call-<id>.json`. `call.py run <id>` is on Claude
    Code's `permissions.ask` list, so a person approves the exact command; it re-runs every check per number at
    dial time and refuses anything that changed.
  - **Hard refusals, whatever the agent says:** calling off; the nightly runner, VAMs and the console; not the
    owner (or not the manager, for a list); a number or company that is suppressed or `do_not_contact`; an SG
    number without a DNC Registry result within `dnc_valid_days`, or registered on the No Voice Call register; a
    market not in `voice.yaml` `live_markets`; **any Indian number** (never, until a TRAI-registered route exists);
    outside the market's call window or on a holiday; over `max_per_run` or `daily_cap`; a script that is not
    `approved`, lacks the automated-call disclosure or the opt-out, or whose audio differs from the deployed audio.
  - **The call (scripted, v1).** Twilio dials with answering-machine detection. A machine, fax or IVR is hung up on
    at once and logged `machine` for the rep: no message is left. A person (or `unknown`) hears the approved script
    in the Inworld voice: who is calling, "this is an automated call", why, then "press 1 if interested, 2 to be
    called back, 3 if we have the wrong person, 9 to not be called again" (speech accepted too). 9 or "stop" goes to
    `wiki/suppression.csv` (type `phone`) at the next sync, and the number is never dialled again.
  - **No server of our own (ADR-0004).** The call flow runs as Twilio Functions with the audio as Twilio Assets,
    deployed by `call.py deploy`; outcomes are written to a Twilio Sync map and pulled by `call.py sync`, which also
    reads call status from the Calls API. Live two-way AI conversation (Media Streams) needs a hosted WebSocket
    server and gets its own ADR later.
  - **Audio once.** `call.py render` turns each approved script into audio with Inworld once per script, voice and
    model (cached by hash), not once per call. Scripts name only what `knowledge/` holds (rule 5); no per-company
    personalisation in v1.
  - **Logs.** `log/calls.csv` is append-only and event-sourced (latest row per `call_sid` is the state). Each placed
    call also writes a `phone` touch for book accounts. `interested` and `callback` numbers from a list become pool
    leads for `/mama-allocate`; calls never create or edit account pages.
  - **Secrets** live in `~/.config/sales-mama/twilio.json` and `inworld.json` (mode 600), typed by a person through
    `connect.py`; `guard.py` and `lint.py` block Twilio credentials in the repo.
- **Consequences:** `eval.py` counts calls without an approved preview, outside the window, to suppressed numbers,
  to SG numbers without a DNC result, and to Indian numbers (target 0 each). Twilio's default of 1 call per second
  (5 with an approved Business Profile) and the call windows mean 100,000 numbers take several days of windows.
  A US toll-free caller ID answers poorly in SG and MY; a local number needs Twilio regulatory approval.
- **DPO checklist before `enabled: true`:** DNC validity days and whether B2B numbers are exempt; call windows per
  market; disclosure and opt-out wording; whether MY calls need anything beyond the PDPA and CMA; Twilio voice
  geographic permissions for each live market.
