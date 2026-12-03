"""Book, move and close appointments (ADR-0010). A tool: JSON in and out, no presentation.

log/appointments.csv is append-only and event-sourced: every change appends a row and the latest
row per id is the appointment's current state, so reschedules and cancellations keep their history.

    python3 scripts/appointments.py add --account harbourlight-foods --start "2026-11-18 14:00" --minutes 45 \\
        --contact rachel-goh-harbourlight-foods --title "Pilot scoping" --status confirmed --json
    python3 scripts/appointments.py confirm|cancel|held|no-show <id> [--json]
    python3 scripts/appointments.py reschedule <id> --start "2026-11-19 15:00" [--minutes 30] [--json]
    python3 scripts/appointments.py list [--rep me|<id>|all] [--from YYYY-MM-DD] [--to YYYY-MM-DD] --json
    python3 scripts/appointments.py invite <id> --preview --json          # Google Calendar invite, read-only
    python3 scripts/appointments.py invite --record <preview-id> --event-file <tool result .json> --json

Invites (ADR-0011): a calendar invite emails the contact, so it is outward contact and follows approve-then-send.
`invite --preview` re-checks everything and writes log/outbox/<preview-id>.json with the exact event (create, update
after a reschedule, or cancel); the agent then calls the Google Calendar connector with exactly those arguments,
which Claude Code asks the rep to approve; `invite --record` checks the result against the preview and logs
log/approvals.csv (channel calendar, ref gcal:<event id>). Off unless knowledge/sending.yaml `calendar_invites: true`.

Times are read in the account's market time zone (knowledge/markets.yaml) and stored as ISO with that
offset. Refused (exit 1): unknown user, someone else's account (rules 6, 16), an inactive account, a
contact not on the account page (rule 5), a suppressed contact or domain (rule 2), an unknown id.
Warned but booked: market holiday, weekend, outside 08:00–19:00 local, overlap with the rep's other
appointments or a Google Calendar busy block (busy_import.py), a date in the past. A confirmed booking appends the `meeting_booked` touch; `held` does
not (crm_update.py writes `meeting_held` in mama-handover). Never changes stage or owner; never
contacts anyone.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mama_common as mc  # noqa: E402

OPEN_HOURS = (8, 19)          # local business hours used for the after-hours warning
CHANGES = {"confirm": "confirmed", "cancel": "cancelled", "held": "held", "no-show": "no_show"}


class Refused(ValueError):
    pass


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def parse_start(text: str, tz: dt.tzinfo) -> dt.datetime:
    """'YYYY-MM-DD HH:MM' (market local) or ISO with an offset."""
    t = mc.norm(text).replace("T", " ")
    m = re.fullmatch(r"(\d{4}-\d{2}-\d{2}) (\d{1,2}):(\d{2})(?::\d{2})?([+-]\d{2}:?\d{2}|Z)?", t)
    if not m:
        raise Refused(f"start {text!r}: use 'YYYY-MM-DD HH:MM' in the account's market time")
    day = dt.date.fromisoformat(m.group(1))
    if m.group(4):
        return dt.datetime.fromisoformat(f"{m.group(1)}T{int(m.group(2)):02d}:{m.group(3)}:00{m.group(4).replace('Z', '+00:00')}").astimezone(tz)
    return dt.datetime(day.year, day.month, day.day, int(m.group(2)), int(m.group(3)), tzinfo=tz)


def iso(t: dt.datetime) -> str:
    return t.isoformat(timespec="seconds")


def account(root: Path, acc: str) -> mc.Page:
    path = root / "wiki" / "accounts" / f"{acc}.md"
    page = mc.read_page(path, root) if path.is_file() else None
    if not page or not page.meta:
        raise Refused(f"no account page wiki/accounts/{acc}.md")
    return page


def check_owner(user: dict, meta: dict, acc: str) -> str:
    """The rep the appointment belongs to: the owner. Only the owner or the manager may write (rules 6, 16)."""
    owner = mc.norm(meta.get("owner"))
    if mc.norm(user.get("role")) != "manager" and owner != user["id"]:
        raise Refused(f"{acc} is owned by {owner or 'nobody'}, not you (rules 6, 16)")
    return owner or user["id"]


def check_contact(root: Path, contact: str, acc: str, meta: dict) -> None:
    import draft_check as dc
    domain = mc.norm(meta.get("domain"))
    if domain and dc.suppression_hit(root, f"x@{domain}"):
        raise Refused(f"{acc}'s domain {domain} is suppressed (rule 2)")
    if not contact:
        return
    path = root / "wiki" / "contacts" / f"{contact}.md"
    page = mc.read_page(path, root) if path.is_file() else None
    if not page or not page.meta or mc.link_id(page.meta.get("account"), "accounts") != acc:
        raise Refused(f"contact {contact} is not on {acc}'s page (rule 5)")
    if mc.norm(page.meta.get("status")) == "do_not_contact":
        raise Refused(f"contact {contact} is do_not_contact (rule 2)")
    email = mc.norm(page.meta.get("email"))
    if email and dc.suppression_hit(root, email):
        raise Refused(f"contact {contact} ({email}) is suppressed (rule 2)")


def warnings_for(root: Path, rep: str, market: str, start: dt.datetime, end: dt.datetime, skip: str = "") -> list[str]:
    cfg = mc.market_cfg(root, market)
    out = []
    if start.date() in mc.market_holidays(cfg):
        out.append(f"{start:%a %d %b} is a {market} public holiday")
    if start.weekday() >= 5:
        out.append(f"{start:%a %d %b} is a weekend")
    if start.hour < OPEN_HOURS[0] or end.hour > OPEN_HOURS[1] or (end.hour == OPEN_HOURS[1] and end.minute > 0) or end.date() != start.date():
        out.append(f"{start:%H:%M}–{end:%H:%M} is outside {OPEN_HOURS[0]:02d}:00–{OPEN_HOURS[1]}:00 {market} time")
    if start.date() < mc.today():
        out.append("the date is in the past")
    for b in mc.load_busy(root, rep):
        try:
            b_start, b_end = dt.datetime.fromisoformat(b["start"]), dt.datetime.fromisoformat(b["end"])
        except ValueError:
            continue
        if b_start < end and b_end > start:
            out.append(f"overlaps a busy block in {rep}'s Google Calendar ({b_start.astimezone(start.tzinfo):%H:%M}–{b_end.astimezone(start.tzinfo):%H:%M})")
    for other in mc.load_appointments(root).values():
        if other.get("id") == skip or mc.norm(other.get("rep")) != rep or mc.norm(other.get("status")) not in mc.LIVE_APPOINTMENT:
            continue
        try:
            o_start, o_end = dt.datetime.fromisoformat(other["starts"]), dt.datetime.fromisoformat(other["ends"])
        except (KeyError, ValueError):
            continue
        if o_start < end and o_end > start:
            out.append(f"overlaps {other['id']} ({other.get('account')}, {o_start.astimezone(start.tzinfo):%H:%M}–{o_end.astimezone(start.tzinfo):%H:%M})")
    return out


def new_id(root: Path, acc: str, start: dt.datetime) -> str:
    stem = f"apt-{start:%Y%m%d}-{acc}-"
    taken = {r.get("id") for r in mc.appointment_history(root)}
    n = 1
    while f"{stem}{n}" in taken:
        n += 1
    return f"{stem}{n}"


def write(root: Path, row: dict, user: dict, verb: str, touch: bool) -> None:
    mc.append_csv(root / "log" / "appointments.csv", row, mc.APPOINTMENT_FIELDS)
    if touch:
        mc.append_csv(root / "log" / "touches.csv", {
            "ts": mc.now_stamp(), "rep": row["rep"], "account": row["account"], "contact": row.get("contact", ""),
            "channel": "meeting", "step": "meeting", "pattern": "", "products": "", "status": "meeting_booked",
            "reply_class": "", "ref": row["id"]}, mc.TOUCH_FIELDS)
    start = dt.datetime.fromisoformat(row["starts"])
    abbr = mc.TZ_ABBR.get(row.get("tz", ""), row.get("tz", ""))
    mc.append_log("appointment", user["id"], f"accounts/{row['account']}",
                  f"{verb} {start:%a %d %b %H:%M} {abbr} ({row['status']}) {row['id']}", root)


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------
def add(root: Path, user: dict, a: argparse.Namespace) -> dict:
    page = account(root, a.account)
    meta = page.meta
    rep = check_owner(user, meta, a.account)
    if not mc.is_active(meta):
        raise Refused(f"{a.account} is not active (stage {mc.norm(meta.get('stage'))})")
    contact = mc.norm(a.contact)
    check_contact(root, contact, a.account, meta)
    market = mc.norm(meta.get("market")).upper() or "SG"
    tz_name, tz = mc.market_tz(root, market)
    start = parse_start(a.start, tz)
    end = start + dt.timedelta(minutes=a.minutes)
    if a.minutes <= 0:
        raise Refused("--minutes must be positive")
    status = a.status
    row = {"ts": mc.now_stamp(), "id": new_id(root, a.account, start), "rep": rep, "account": a.account, "contact": contact,
           "kind": a.kind, "title": mc.norm(a.title) or f"{a.kind.replace('_', ' ').title()} · {mc.norm(meta.get('name')) or a.account}",
           "starts": iso(start), "ends": iso(end), "tz": tz_name, "location": mc.norm(a.location), "status": status,
           "source": a.source, "ref": mc.norm(a.ref), "by": user["id"]}
    warns = warnings_for(root, rep, market, start, end)
    if not a.dry_run:
        write(root, row, user, "booked", touch=status == "confirmed")
    return {**row, "market": market, "warnings": warns, "dry_run": a.dry_run}


def change(root: Path, user: dict, a: argparse.Namespace) -> dict:
    cur = mc.load_appointments(root).get(mc.norm(a.id))
    if not cur:
        raise Refused(f"no appointment {a.id}")
    page = account(root, cur["account"])
    check_owner(user, page.meta, cur["account"])
    status = mc.norm(cur.get("status"))
    if status not in mc.LIVE_APPOINTMENT:
        raise Refused(f"{a.id} is already {status}")
    market = mc.norm(page.meta.get("market")).upper() or "SG"
    row = {**{k: cur.get(k, "") for k in mc.APPOINTMENT_FIELDS}, "ts": mc.now_stamp(), "by": user["id"]}
    warns: list[str] = []
    if a.cmd == "reschedule":
        _, tz = mc.market_tz(root, market)
        start = parse_start(a.start, tz)
        old = dt.datetime.fromisoformat(cur["ends"]) - dt.datetime.fromisoformat(cur["starts"])
        end = start + (dt.timedelta(minutes=a.minutes) if a.minutes else old)
        row.update(starts=iso(start), ends=iso(end), status="rescheduled")
        warns = warnings_for(root, row["rep"], market, start, end, skip=row["id"])
        verb, touch = "moved to", False
    else:
        row["status"] = CHANGES[a.cmd]
        if getattr(a, "ref", None):
            row["ref"] = mc.norm(a.ref)
        if a.cmd == "cancel" and getattr(a, "reason", None):
            row["title"] = f"{row['title']} (cancelled: {mc.norm(a.reason)})"
        verb = {"confirm": "confirmed", "cancel": "cancelled", "held": "held", "no-show": "no-show"}[a.cmd]
        touch = a.cmd == "confirm" and status == "tentative"
    if not a.dry_run:
        write(root, row, user, verb, touch=touch)
    return {**row, "market": market, "warnings": warns, "previous": cur.get("status"), "dry_run": a.dry_run}


def listing(root: Path, user: dict, a: argparse.Namespace) -> dict:
    manager = mc.norm(user.get("role")) == "manager"
    want = mc.norm(a.rep) or "me"
    frm, to = mc.to_date(a.date_from), mc.to_date(a.date_to)
    items = []
    for row in mc.load_appointments(root).values():
        rep = mc.norm(row.get("rep"))
        if want == "me" and rep != user["id"]:
            continue
        if want == "all" and not manager and rep != user["id"]:
            continue                                        # rule 16: a rep never sees teammates' appointments
        if want not in ("me", "all") and (rep != want or (not manager and want != user["id"])):
            continue
        day = mc.to_date(row.get("starts", "")[:10])
        if (frm and day and day < frm) or (to and day and day > to):
            continue
        items.append(row)
    items.sort(key=lambda r: r.get("starts", ""))
    return {"rep": want, "items": items}


# ----------------------------------------------------------------------------
# Google Calendar invites (ADR-0011): approve-then-send, through the rep's Google Calendar connector
# ----------------------------------------------------------------------------
INVITE_TTL_MIN = 30
CONNECTOR = "mcp__claude_ai_Google_Calendar__"


def _invites_off(root: Path) -> str:
    """'' when invites may go out; else why not."""
    import os
    import send as sd
    if os.environ.get("MAMA_RUNNER"):
        return "the nightly runner never sends invites (ADR-0007, ADR-0011)"
    if not sd.sending_cfg(root).get("calendar_invites"):
        return "calendar invites are off (knowledge/sending.yaml `calendar_invites: false`); the manager turns them on"
    return ""


def _approvals(root: Path) -> list[dict]:
    path = root / "log" / "approvals.csv"
    return mc.read_csv(path) if path.is_file() else []


def _last_invite(root: Path, apt_id: str) -> dict | None:
    """The latest invite sent for this appointment (log/approvals.csv), with the event it created."""
    last = None
    for row in _approvals(root):
        if row.get("channel") == "calendar" and row.get("item") == apt_id and row.get("decision") == "sent" \
                and str(row.get("ref", "")).startswith("gcal:"):
            last = None if row.get("step") == "cancel" else row
    return last


def _sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _event_args(row: dict, email: str, rep_name: str, company: str) -> dict:
    """The exact Google Calendar connector arguments for this appointment (local time + IANA zone)."""
    start, end = dt.datetime.fromisoformat(row["starts"]), dt.datetime.fromisoformat(row["ends"])
    kind = (row.get("kind") or "meeting").replace("_", " ")
    args = {"summary": row["title"], "startTime": start.strftime("%Y-%m-%dT%H:%M:%S"),
            "endTime": end.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": row.get("tz") or "Asia/Singapore",
            "attendees": [{"email": email}], "notificationLevel": "ALL",
            "description": f"{kind.capitalize()} with {rep_name}{f' ({company})' if company else ''}.",
            "guestPermissions": {"guestsCanInviteOthers": False, "guestsCanModify": False}}
    if row.get("location"):
        args["location"] = row["location"]
    elif kind in ("meeting", "call", "demo"):
        args["addGoogleMeetUrl"] = True
    return args


def invite_preview(root: Path, user: dict, a: argparse.Namespace) -> dict:
    why = _invites_off(root)
    if why:
        raise Refused(why)
    cur = mc.load_appointments(root).get(mc.norm(a.id))
    if not cur:
        raise Refused(f"no appointment {a.id}")
    page = account(root, cur["account"])
    rep = check_owner(user, page.meta, cur["account"])
    contact = mc.norm(cur.get("contact"))
    if not contact:
        raise Refused(f"{cur['id']} has no contact to invite; book it with --contact")
    check_contact(root, contact, cur["account"], page.meta)            # rule 5 and suppression, re-checked now
    cpage = mc.read_page(root / "wiki" / "contacts" / f"{contact}.md", root)
    email = mc.norm(cpage.meta.get("email")) if cpage and cpage.meta else ""
    if "@" not in email:
        raise Refused(f"contact {contact} has no email on their page")
    status = mc.norm(cur.get("status"))
    sent = _last_invite(root, cur["id"])
    event_id = str(sent["ref"])[5:] if sent else ""
    if status == "cancelled":
        if not sent:
            raise Refused(f"{cur['id']} is cancelled and no invite is out: nothing to do")
        action = "cancel"
    elif status not in mc.LIVE_APPOINTMENT:
        raise Refused(f"{cur['id']} is {status}: no invite")
    else:
        if dt.datetime.fromisoformat(cur["starts"]).date() < mc.today():
            raise Refused(f"{cur['id']} is in the past")
        action = "update" if sent else "create"
    rep_page = mc.read_page(root / "reps" / f"{rep}.md", root) if (root / "reps" / f"{rep}.md").is_file() else None
    rep_name = mc.norm(rep_page.meta.get("name")) if rep_page and rep_page.meta else rep
    args = _event_args(cur, email, rep_name, mc.norm(page.meta.get("name")))
    if action == "update":
        try:
            prev = json.loads(sent.get("detail") or "{}").get("args") or {}
        except ValueError:
            prev = {}
        if all(prev.get(k) == args.get(k) for k in ("summary", "startTime", "endTime", "location", "attendees")):
            raise Refused(f"the invite for {cur['id']} is already up to date")
    tool = {"create": "create_event", "update": "update_event", "cancel": "delete_event"}[action]
    call = args if action == "create" else {**args, "eventId": event_id} if action == "update" \
        else {"eventId": event_id, "notificationLevel": "ALL"}
    import secrets
    pid = f"inv-{dt.datetime.now():%Y%m%d%H%M%S}-{secrets.token_hex(2)}-{cur['id']}"   # unique even within a second
    market = mc.norm(page.meta.get("market")).upper() or "SG"
    warns = [] if action == "cancel" else warnings_for(root, rep, market, dt.datetime.fromisoformat(cur["starts"]),
                                                       dt.datetime.fromisoformat(cur["ends"]), skip=cur["id"])
    out = {"preview": pid, "action": action, "appointment": cur["id"], "account": cur["account"], "contact": contact,
           "to": email, "tool": CONNECTOR + tool, "arguments": call, "sha256": _sha(json.dumps(call, sort_keys=True)),
           "warnings": warns, "expires_min": INVITE_TTL_MIN, "rep": rep, "created": mc.now_stamp(),
           "record": f"python3 scripts/appointments.py invite --record {pid} --event-file <the tool's JSON result, saved "
                     f"outside the repo> --json"}
    folder = root / "log" / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{pid}.json").write_text(json.dumps(out, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def _same_instant(a: str, b: str, tz: str) -> bool:
    def parse(x: str) -> dt.datetime:
        t = dt.datetime.fromisoformat(str(x).replace("Z", "+00:00"))
        if t.tzinfo:
            return t
        from zoneinfo import ZoneInfo
        return t.replace(tzinfo=ZoneInfo(tz))
    try:
        return parse(a) == parse(b)
    except Exception:  # noqa: BLE001
        return str(a)[:16] == str(b)[:16]


def invite_record(root: Path, user: dict, a: argparse.Namespace) -> dict:
    """Log what the connector did, after checking it is what the rep approved in the preview."""
    import send as sd
    pid = mc.norm(a.record)
    path = root / "log" / "outbox" / f"{pid}.json"
    if not pid.startswith("inv-") or not path.is_file():
        raise Refused(f"no invite preview {a.record}")
    pv = json.loads(path.read_text(encoding="utf-8"))
    if pv.get("rep") != user["id"] and mc.norm(user.get("role")) != "manager":
        raise Refused("this preview belongs to someone else")
    if any(r.get("preview") == pid for r in _approvals(root)):
        raise Refused(f"{pid} is already recorded")
    ev: dict = {}
    if a.event_file:
        try:
            raw = json.loads(Path(a.event_file).expanduser().read_text(encoding="utf-8") or "{}")
        except (OSError, ValueError) as exc:
            raise Refused(f"can't read the event file: {exc}") from None
        ev = (raw.get("event") or raw) if isinstance(raw, dict) else {}
    call, problems = pv["arguments"], []
    event_id = str(ev.get("id") or ev.get("eventId") or call.get("eventId") or "")
    if pv["action"] in ("create", "update"):
        def when(k: str) -> str:
            v = ev.get(k)
            return (v.get("dateTime") or v.get("date") or "") if isinstance(v, dict) else str(v or "")
        tz = call.get("timeZone", "Asia/Singapore")
        if ev.get("summary") != call["summary"]:
            problems.append("title differs from the preview")
        if not _same_instant(when("start") or ev.get("startTime", ""), call["startTime"], tz):
            problems.append("start differs from the preview")
        if not _same_instant(when("end") or ev.get("endTime", ""), call["endTime"], tz):
            problems.append("end differs from the preview")
        guests = {str(x.get("email", "")).lower() for x in ev.get("attendees", []) if isinstance(x, dict)}
        want = {x["email"].lower() for x in call.get("attendees", [])}
        if not want <= guests:
            problems.append("the contact is not a guest")
        if {g for g in guests - want if g != mc.norm(user.get("email")).lower() and not g.endswith("calendar.google.com")}:
            problems.append("guests not in the preview")
        if not event_id:
            problems.append("no event id in the result")
    decision = "error" if problems else "sent"
    sd.log_approval(root, {
        "ts": mc.now_stamp(), "rep": pv["rep"], "preview": pid, "item": pv["appointment"], "draft": "",
        "account": pv["account"], "contact": pv["contact"], "channel": "calendar", "step": pv["action"], "to": pv["to"],
        "body_sha256": pv["sha256"], "decision": decision,
        "detail": json.dumps({"args": call, "problems": problems}, ensure_ascii=False, sort_keys=True),
        "ref": f"gcal:{event_id}" if event_id else ""})
    verb = {"create": "invite sent", "update": "invite updated", "cancel": "invite cancelled"}[pv["action"]]
    mc.append_log("send", user["id"], f"accounts/{pv['account']}",
                  f"{verb} for {pv['appointment']} to {pv['contact']} (calendar)"
                  f"{'; CHECK: ' + ', '.join(problems) if problems else ''}", root)
    return {"recorded": decision, "action": pv["action"], "appointment": pv["appointment"], "event": event_id,
            "problems": problems}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Book, move and close appointments in log/appointments.csv (ADR-0010).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("add", help="book an appointment for an account you own")
    p.add_argument("--account", required=True)
    p.add_argument("--start", required=True, help="'YYYY-MM-DD HH:MM' in the account's market time")
    p.add_argument("--minutes", type=int, default=45)
    p.add_argument("--kind", choices=mc.APPOINTMENT_KINDS, default="meeting")
    p.add_argument("--title", default="")
    p.add_argument("--contact", default="", help="contact id on the account page")
    p.add_argument("--location", default="")
    p.add_argument("--status", choices=("tentative", "confirmed"), default="confirmed")
    p.add_argument("--source", choices=("reply", "rep", "handover", "calendar"), default="rep")
    p.add_argument("--ref", default="", help="the raw/ snapshot that asked for it (e.g. the reply)")
    for name in ("confirm", "cancel", "held", "no-show"):
        q = sub.add_parser(name, help=f"{name} an appointment")
        q.add_argument("id")
        if name == "cancel":
            q.add_argument("--reason", default="")
        if name == "held":
            q.add_argument("--ref", default="")
    r = sub.add_parser("reschedule", help="move an appointment")
    r.add_argument("id")
    r.add_argument("--start", required=True)
    r.add_argument("--minutes", type=int, default=0)
    iv = sub.add_parser("invite", help="Google Calendar invite for an appointment: --preview, then --record (ADR-0011)")
    iv.add_argument("id", nargs="?", default="")
    iv.add_argument("--preview", action="store_true", help="read-only: re-check and write the exact invite to log/outbox/")
    iv.add_argument("--record", default="", metavar="PREVIEW_ID", help="log the connector's result for that preview")
    iv.add_argument("--event-file", default="", help="with --record: the connector's JSON result (saved outside the repo)")
    iv.add_argument("--json", action="store_true", help="print JSON (the default for this tool)")
    ls = sub.add_parser("list", help="current appointments (yours; the manager may use --rep all)")
    ls.add_argument("--rep", default="me")
    ls.add_argument("--from", dest="date_from")
    ls.add_argument("--to", dest="date_to")
    for q in (p, r, *[sub.choices[n] for n in ("confirm", "cancel", "held", "no-show")], ls):
        q.add_argument("--json", action="store_true", help="print JSON (the default for this tool)")
        q.add_argument("--dry-run", action="store_true", help="check and print; write nothing")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    if mc.yaml is None:
        print(mc.YAML_MISSING)
        return 1
    root = mc.repo_root()
    user = mc.current_user(root)
    if not user:
        print("Refused: unknown user; run mama-setup first.")
        return 1
    try:
        if args.cmd == "invite":
            if args.record:
                res = invite_record(root, user, args)
            elif args.preview and args.id:
                res = invite_preview(root, user, args)
            else:
                raise Refused("use: invite <id> --preview, or invite --record <preview-id> --event-file <file>")
        else:
            res = add(root, user, args) if args.cmd == "add" else listing(root, user, args) if args.cmd == "list" \
                else change(root, user, args)
    except Refused as exc:
        print(f"Refused: {exc}")
        return 1
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
