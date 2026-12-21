"""Outbound voice calls: checked, approved, scripted (ADR-0011, stage 2).

    python3 scripts/call.py render [--script ID]          manager: Inworld audio for each script (cached by hash)
    python3 scripts/call.py deploy                        manager: call flow + approved audio to Twilio Functions
    python3 scripts/call.py dnc-import --file F --checked-on YYYY-MM-DD
                                                          manager: add a DNC Registry result file to raw/dnc/
    python3 scripts/call.py preview --script ID (--list CSV --col phone | --book) [--limit N] [--json]
                                                          read-only: every check, the script, windows, estimate
    python3 scripts/call.py run <campaign> [--max N]      dial (Claude Code asks a person to approve this command)
    python3 scripts/call.py sync [--since YYYY-MM-DD]     pull status + outcomes; stop -> suppression; leads -> raw/
    python3 scripts/call.py status [<campaign>] [--json]
    python3 scripts/call.py test-call --to +65XXXXXXXX [--hold 1] [--say "Hi, I am Praveen. How are you?"]
                                      [--flow intro]
                                                          manager: one test call to YOUR OWN phone. Twilio detects
                                                          whether a person answers (they say "hello"), waits --hold
                                                          seconds and hangs up. With --say: plays that line in the
                                                          Inworld voice (voice.yaml) as soon as it is answered, then
                                                          hangs up (audio hosted on a separate test Twilio service).
                                                          With --flow intro: waits for the person to speak, greets
                                                          in the Inworld voice and asks their name, thanks them by
                                                          name, hangs up; prints the name it heard.

A list campaign takes the output of phone_check.py (columns <col>_valid, <col>_e164, <col>_market) and is the
manager's; a book campaign takes the business phone of contacts on accounts the rep owns.

Hard refusals, whatever the agent says: calling off (knowledge/voice.yaml); the nightly runner; not the
campaign's owner (a list needs the manager); a market not live; ANY Indian number; a suppressed or do-not-contact
number; an SG number without a fresh DNC result, or on the No Voice Call register; outside the call window or on
a holiday; over max_per_run or daily_cap; a script that is not approved, lacks the disclosure or opt-out, or
whose audio is not the deployed audio; a list file or script that changed since the preview.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mama_common as mc  # noqa: E402
import draft_check as dc  # noqa: E402
import phone_check as pc  # noqa: E402
import send as sd  # noqa: E402
import voice as vc  # noqa: E402

CALL_FIELDS = ("ts", "campaign", "by", "source", "row", "number", "market", "account", "contact", "call_sid",
               "status", "answered_by", "duration", "outcome", "detail")
FINAL_STATUS = {"completed", "busy", "no-answer", "failed", "canceled"}
RETRYABLE = {"no_answer", "busy"}
PARTS_REQUIRED = ("greeting", "menu", "interested", "callback", "wrong_person", "stop", "no_input", "goodbye")
DIGITS = {"1": "interested", "2": "callback", "3": "wrong_person", "9": "stop"}
KEYWORDS = [["stop", ["stop", "don't call", "do not call", "dont call", "remove", "unsubscribe"]],
            ["not_interested", ["not interested", "no thanks", "no thank you", "no need"]],
            ["wrong_person", ["wrong", "not me", "doesn't work here", "does not work here"]],
            ["callback", ["call back", "call me back", "later", "another time", "busy now"]],
            ["interested", ["yes", "interested", "sure", "okay", "ok", "call me"]]]
NEVER = {"IN"}   # TRAI: no automated commercial calls to Indian numbers, whatever voice.yaml says


# ----------------------------------------------------------------------------
# Config, scripts, deployment
# ----------------------------------------------------------------------------
def cfg(root: Path) -> dict:
    data = mc.load_yaml(root / "knowledge" / "voice.yaml", {}) or {}
    return data if isinstance(data, dict) else {}


def scripts(root: Path) -> dict:
    data = mc.load_yaml(root / "knowledge" / "voice_scripts.yaml", {}) or {}
    return (data.get("scripts") if isinstance(data, dict) else None) or {}


def script_hash(sc: dict, conf: dict) -> str:
    iw = conf.get("inworld") or {}
    blob = json.dumps({"parts": sc.get("parts") or {}, "voice": iw.get("voice"), "model": iw.get("model"),
                       "rate": iw.get("speaking_rate", 1.0)}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(blob.encode()).hexdigest()


def script_problems(sid: str, sc: dict, *, need_approved: bool = True) -> list[str]:
    out = []
    if not sc:
        return [f"no script `{sid}` in knowledge/voice_scripts.yaml"]
    if need_approved and mc.norm(sc.get("status")) != "approved":
        out.append(f"script `{sid}` is `{sc.get('status') or 'draft'}`, not approved (manager)")
    parts = sc.get("parts") or {}
    miss = [p for p in PARTS_REQUIRED if not mc.norm(parts.get(p))]
    if miss:
        out.append(f"script `{sid}` lacks parts: {', '.join(miss)}")
    if "automated call" not in mc.norm(parts.get("greeting")).lower():
        out.append(f"script `{sid}` greeting must say \"this is an automated call\"")
    menu = mc.norm(parts.get("menu")).lower()
    if "9" not in menu or "stop" not in menu:
        out.append(f"script `{sid}` menu must offer the opt-out (press 9 or say stop)")
    for p, text in parts.items():
        if re.search(r"<[A-Z][^>]*>", str(text)):
            out.append(f"script `{sid}` part `{p}` still has a placeholder")
        if len(str(text)) > 2000:
            out.append(f"script `{sid}` part `{p}` is over 2,000 characters")
    return out


def build_dir(root: Path) -> Path:
    return root / "voice" / "build"


def deployment(root: Path) -> dict:
    p = root / "log" / "voice" / "deployment.json"
    try:
        return json.loads(mc.read_text(p)) if p.is_file() else {}
    except ValueError:
        return {}


def calls_path(root: Path) -> Path:
    return root / "log" / "calls.csv"


def load_calls(root: Path) -> list[dict]:
    return mc.read_csv(calls_path(root))


def append_call(root: Path, row: dict) -> None:
    mc.append_csv(calls_path(root), {k: row.get(k, "") for k in CALL_FIELDS}, CALL_FIELDS)


def latest_by_sid(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for r in rows:
        if r.get("call_sid"):
            out[r["call_sid"]] = r
    return out


def is_manager(user: dict | None) -> bool:
    return mc.norm((user or {}).get("role")) == "manager"


# ----------------------------------------------------------------------------
# Gates: suppression, DNC, markets, windows
# ----------------------------------------------------------------------------
def suppressed_numbers(root: Path) -> set[str]:
    return {mc.norm(r.get("value")) for r in mc.read_csv(root / "wiki" / "suppression.csv")
            if mc.norm(r.get("type")).lower() == "phone" and mc.norm(r.get("value"))}


def dnc_index(root: Path) -> dict[str, tuple[dt.date, bool]]:
    """e164 -> (checked_on, on the No Voice Call register) from raw/dnc/<YYYY-MM-DD>-*.csv; latest wins."""
    out: dict[str, tuple[dt.date, bool]] = {}
    folder = root / "raw" / "dnc"
    for p in sorted(folder.glob("*.csv")) if folder.is_dir() else []:
        day = mc.to_date(p.name[:10])
        if not day:
            continue
        rows = mc.read_csv(p)
        if not rows:
            continue
        cols = list(rows[0].keys())
        ncol = next((c for c in cols if re.search(r"number|phone|tel", c, re.I)), cols[0])
        vcol = next((c for c in cols if re.search(r"voice", c, re.I)), "")
        for r in rows:
            e164 = pc.classify(r.get(ncol, ""), "SG").get("e164")
            if not e164:
                continue
            on = mc.norm(r.get(vcol)).lower() in ("y", "yes", "true", "1", "registered", "listed") if vcol else False
            if e164 not in out or out[e164][0] <= day:
                out[e164] = (day, on)
    return out


def dnc_problem(conf: dict, dnc: dict, e164: str, market: str, on: dt.date) -> str:
    d = conf.get("dnc") or {}
    if market not in [str(m).upper() for m in mc.as_list(d.get("required_for"))] or d.get("b2b_exempt"):
        return ""
    hit = dnc.get(e164)
    if not hit:
        return "no DNC Registry result"
    days = int(d.get("valid_days") or 21)
    if (on - hit[0]).days > days:
        return f"DNC result from {hit[0]} is older than {days} days"
    if hit[1]:
        return "on the DNC No Voice Call register"
    return ""


def window_now(root: Path, conf: dict, market: str) -> tuple[bool, str]:
    mcfg = dc.load_market(root, market)
    override = (conf.get("call_windows") or {}).get(market)
    return sd.window_open_now(mcfg, override)


def market_problem(conf: dict, market: str) -> str:
    if market in NEVER:
        return "Indian number: never called automatically (TRAI)"
    live = [str(m).upper() for m in mc.as_list(conf.get("live_markets"))]
    if market not in live:
        return f"market {market or '?'} is not in voice.yaml live_markets"
    return ""


def calls_today(root: Path) -> int:
    today = mc.today()
    seen = set()
    for r in load_calls(root):
        if r.get("call_sid") and mc.to_date(r.get("ts")) == today:
            seen.add(r["call_sid"])
    return len(seen)


def recently_reached(root: Path, days: int) -> set[str]:
    """Numbers answered (any outcome but no-answer/busy/failed) in the last `days` days, any campaign."""
    since = mc.today() - dt.timedelta(days=days)
    out = set()
    for r in latest_by_sid(load_calls(root)).values():
        d = mc.to_date(r.get("ts"))
        if d and d >= since and mc.norm(r.get("outcome")) not in ("", "no_answer", "busy", "failed", "refused"):
            out.add(r.get("number"))
    return out


# ----------------------------------------------------------------------------
# Campaign sources
# ----------------------------------------------------------------------------
def file_sha(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def list_targets(path: Path, col: str) -> tuple[list[dict], collections.Counter]:
    rows = mc.read_csv(path)
    need = [f"{col}_valid", f"{col}_e164", f"{col}_market"]
    if rows and any(n not in rows[0] for n in need):
        raise ValueError(f"{path.name} has no {', '.join(need)}: run phone_check.py batch on it first")
    skipped: collections.Counter = collections.Counter()
    out, seen = [], set()
    for i, r in enumerate(rows, 1):
        if not mc.norm(r.get(col)):
            continue
        if r.get(f"{col}_valid") != "Y":
            skipped["failed phone check"] += 1
            continue
        e = r[f"{col}_e164"]
        if e in seen:
            skipped["duplicate number in the list"] += 1
            continue
        seen.add(e)
        out.append({"row": str(i), "number": e, "market": r.get(f"{col}_market", ""), "account": "",
                    "contact": "", "uen": mc.norm(r.get("uen"))})
    return out, skipped


def book_targets(root: Path, user: dict) -> tuple[list[dict], collections.Counter]:
    me = user["id"]
    skipped: collections.Counter = collections.Counter()
    accounts = {p.meta.get("id") or p.path.stem: p.meta for p in mc.iter_pages("account", root)
                if p.meta and mc.norm(p.meta.get("owner")) == me}
    out, seen = [], set()
    for p in mc.iter_pages("contact", root):
        m = p.meta or {}
        acc = mc.link_id(m.get("account"))
        am = accounts.get(acc)
        if not am or not mc.norm(m.get("phone")):
            continue
        if mc.norm(am.get("stage")) in ("do_not_contact", "closed_lost") or mc.norm(m.get("status")) != "active":
            skipped["account or contact not active"] += 1
            continue
        v = pc.classify(str(m.get("phone")), mc.norm(am.get("market")) or "SG")
        if v["valid"] != "Y":
            skipped["failed phone check"] += 1
            continue
        if v["e164"] in seen:
            continue
        seen.add(v["e164"])
        out.append({"row": acc, "number": v["e164"], "market": v["market"], "account": acc,
                    "contact": m.get("id") or p.path.stem, "uen": ""})
    return out, skipped


def dnc_accounts(root: Path) -> set[str]:
    """Registry ids (UEN etc.) of accounts at stage do_not_contact."""
    return {mc.norm(p.meta.get("reg_id")).upper() for p in mc.iter_pages("account", root)
            if p.meta and mc.norm(p.meta.get("stage")) == "do_not_contact" and mc.norm(p.meta.get("reg_id"))}


def per_number_problem(root: Path, conf: dict, t: dict, *, sup: set, dnc: dict, blocked_uens: set,
                       reached: set, on: dt.date) -> str:
    mk = market_problem(conf, t["market"])
    if mk:
        return mk
    if t["number"] in sup:
        return "suppressed number"
    if t.get("uen") and t["uen"].upper() in blocked_uens:
        return "company is do_not_contact"
    if t["number"] in reached:
        return f"reached in the last {int(conf.get('no_repeat_days') or 30)} days"
    d = dnc_problem(conf, dnc, t["number"], t["market"], on)
    if d:
        return d
    return ""


def targets_hash(ts: list[dict]) -> str:
    return hashlib.sha256("\n".join(f"{t['row']}|{t['number']}" for t in ts).encode()).hexdigest()


def approved_path(root: Path, cid: str) -> Path:
    """The previewed eligible numbers: kept out of git (voice/data/), bound to the preview by its hash."""
    return root / "voice" / "data" / "campaigns" / f"{cid}.txt"


# ----------------------------------------------------------------------------
# Commands
# ----------------------------------------------------------------------------
def cmd_render(root: Path, user: dict, conf: dict, only: str) -> dict:
    if not is_manager(user):
        return {"ok": False, "error": "render is for the manager"}
    iw = conf.get("inworld") or {}
    if not iw.get("voice"):
        return {"ok": False, "error": "set inworld.voice in knowledge/voice.yaml first"}
    out_dir = build_dir(root) / "audio"
    man_p = build_dir(root) / "manifest.json"
    manifest = json.loads(mc.read_text(man_p)) if man_p.is_file() else {}
    done = []
    for sid, sc in scripts(root).items():
        if only and sid != only:
            continue
        probs = script_problems(sid, sc, need_approved=False)
        if probs:
            done.append({"script": sid, "status": "skipped", "problems": probs})
            continue
        h = script_hash(sc, conf)
        if manifest.get(sid, {}).get("hash") == h and all(
                (out_dir / sid / f).is_file() for f in manifest[sid]["files"].values()):
            done.append({"script": sid, "status": "unchanged", "hash": h[:12]})
            continue
        files = {}
        for part, text in (sc.get("parts") or {}).items():
            audio = vc.tts(str(text).strip(), voice=iw["voice"], model=iw.get("model") or "inworld-tts-2",
                           speaking_rate=float(iw.get("speaking_rate") or 1.0))
            ph = hashlib.sha256(audio).hexdigest()[:10]
            name = f"{part}-{ph}.mp3"
            (out_dir / sid).mkdir(parents=True, exist_ok=True)
            (out_dir / sid / name).write_bytes(audio)
            files[part] = name
        manifest[sid] = {"hash": h, "files": files, "rendered": mc.now_stamp(), "status": sc.get("status")}
        done.append({"script": sid, "status": "rendered", "hash": h[:12], "parts": len(files)})
    build_dir(root).mkdir(parents=True, exist_ok=True)
    mc.write_text(man_p, json.dumps(manifest, indent=2) + "\n")
    return {"ok": True, "scripts": done, "audio_dir": mc.rel_posix(out_dir, root)}


def cmd_deploy(root: Path, user: dict, conf: dict) -> dict:
    if not is_manager(user):
        return {"ok": False, "error": "deploy is for the manager"}
    man_p = build_dir(root) / "manifest.json"
    manifest = json.loads(mc.read_text(man_p)) if man_p.is_file() else {}
    flow_scripts, assets, hashes, skipped = {}, {}, {}, []
    for sid, sc in scripts(root).items():
        probs = script_problems(sid, sc)
        h = script_hash(sc, conf)
        if probs:
            skipped.append({"script": sid, "why": probs})
            continue
        if manifest.get(sid, {}).get("hash") != h:
            skipped.append({"script": sid, "why": ["audio not rendered for this text: run call.py render"]})
            continue
        audio = {}
        for part, name in manifest[sid]["files"].items():
            path = f"/audio/{sid}/{name}"
            assets[path] = ((build_dir(root) / "audio" / sid / name).read_bytes(), "public", "audio/mpeg")
            audio[part] = path
        flow_scripts[sid] = {"audio": audio}
        hashes[sid] = h
    if not flow_scripts:
        return {"ok": False, "error": "no approved, rendered script to deploy", "skipped": skipped}
    g = conf.get("gather") or {}
    flow = {"scripts": flow_scripts, "digits": DIGITS, "keywords": KEYWORDS,
            "hints": ", ".join(w for _, ws in KEYWORDS for w in ws),
            "gather": {"timeout": int(g.get("timeout_seconds") or 6), "speech_timeout": 2,
                       "language": g.get("speech_language") or "en-US", "model": g.get("speech_model") or "phone_call"}}
    assets["/flow.json"] = (json.dumps(flow).encode(), "private", "application/json")
    fdir = root / "voice" / "functions"
    functions = {"/answer": (fdir / "answer.js").read_bytes(), "/gather": (fdir / "gather.js").read_bytes()}
    try:
        sync_sid, map_sid = vc.ensure_sync()
        dep = vc.deploy_flow(functions=functions, assets=assets,
                             variables={"SYNC_SERVICE_SID": sync_sid, "SYNC_MAP_SID": map_sid})
    except vc.VoiceError as exc:
        return {"ok": False, "error": str(exc)}
    rec = {**dep, "sync_service_sid": sync_sid, "sync_map_sid": map_sid, "scripts": hashes,
           "deployed": mc.now_stamp(), "by": user["id"]}
    mc.write_text(root / "log" / "voice" / "deployment.json", json.dumps(rec, indent=2) + "\n")
    mc.append_log("call", user["id"], "voice/deployment", f"call flow deployed: {', '.join(hashes)}", root)
    return {"ok": True, "deployment": rec, "skipped": skipped}


def cmd_dnc_import(root: Path, user: dict, path: Path, checked_on: str) -> dict:
    if not is_manager(user):
        return {"ok": False, "error": "DNC import is for the manager"}
    day = mc.to_date(checked_on)
    if not day:
        return {"ok": False, "error": "--checked-on must be YYYY-MM-DD (the date of the DNC Registry check)"}
    if not path.is_file():
        return {"ok": False, "error": f"no such file: {path}"}
    dest = root / "raw" / "dnc" / f"{day.isoformat()}-{mc.slugify(path.stem)}.csv"
    if dest.exists():
        return {"ok": False, "error": f"{mc.rel_posix(dest, root)} already exists (raw/ is add-only)"}
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, dest)
    n = sum(1 for _ in mc.read_csv(dest))
    mc.append_log("call", user["id"], mc.rel_posix(dest, root), f"DNC Registry results added ({n} numbers, {day})", root)
    return {"ok": True, "file": mc.rel_posix(dest, root), "numbers": n}


def _targets(root: Path, user: dict, list_file: str, col: str, book: bool):
    if book:
        ts, skipped = book_targets(root, user)
        return ts, skipped, {"source": "book", "owner": user["id"]}
    path = Path(list_file).expanduser()
    if not path.is_absolute():
        path = (root / path) if (root / path).exists() else path.resolve()
    ts, skipped = list_targets(path, col)
    return ts, skipped, {"source": f"list:{path.stem}", "list": str(path), "list_sha256": file_sha(path), "col": col}


def _estimate(conf: dict, n: int, markets: collections.Counter) -> dict:
    cps = float(conf.get("calls_per_second") or 1)
    dial_hours = n / cps / 3600
    days_by_cap = n / max(int(conf.get("daily_cap") or 1), 1)
    ans = float(conf.get("answer_rate_guess") or 0.35)
    mins = float(conf.get("minutes_per_answered_call") or 0.75)
    prices = conf.get("price_per_minute") or {}
    cost = None
    if all(prices.get(m) is not None for m in markets):
        cost = round(sum(markets[m] * ans * mins * float(prices[m]) for m in markets), 2)
    return {"dial_hours_at_cps": round(dial_hours, 1), "min_days_by_daily_cap": round(days_by_cap, 1),
            "expected_answered": int(n * ans), "est_cost_usd": cost,
            "note": "Twilio queues calls at the account's calls-per-second; calls only run inside the call windows"}


def cmd_preview(root: Path, user: dict, conf: dict, script_id: str, list_file: str, col: str, book: bool,
                limit: int) -> dict:
    if not book and not is_manager(user):
        return {"ok": False, "error": "a list campaign is the manager's; reps call their own book (--book)"}
    sc = scripts(root).get(script_id) or {}
    problems = script_problems(script_id, sc)
    dep = deployment(root)
    h = script_hash(sc, conf) if sc else ""
    if sc and dep.get("scripts", {}).get(script_id) != h:
        problems.append("the deployed audio is not this script text: run call.py render, then call.py deploy")
    try:
        ts, skipped, src = _targets(root, user, list_file, col, book)
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}
    on = mc.today()
    sup, dnc = suppressed_numbers(root), dnc_index(root)
    blocked_uens = dnc_accounts(root)
    reached = recently_reached(root, int(conf.get("no_repeat_days") or 30))
    eligible = []
    for t in ts:
        why = per_number_problem(root, conf, t, sup=sup, dnc=dnc, blocked_uens=blocked_uens, reached=reached, on=on)
        if why:
            skipped[re.sub(r"from \d{4}-\d\d-\d\d ", "", why)] += 1
            continue
        if sc and t["market"] not in [str(m).upper() for m in mc.as_list(sc.get("markets"))]:
            skipped[f"script not for {t['market']}"] += 1
            continue
        eligible.append(t)
    if limit and len(eligible) > limit:
        skipped["beyond --limit"] += len(eligible) - limit
        eligible = eligible[:limit]
    markets = collections.Counter(t["market"] for t in eligible)
    windows = {m: window_now(root, conf, m)[1] for m in markets}
    cid = f"call-{dt.datetime.now():%Y%m%d-%H%M%S}-{user['id']}"
    prev = {"id": cid, "by": user["id"], "created": mc.now_stamp(), "calling_enabled": bool(conf.get("enabled")),
            "script": script_id, "script_hash": h, "script_problems": problems,
            "script_text": (sc.get("parts") or {}), **src, "targets": len(ts), "eligible": len(eligible),
            "eligible_sha256": targets_hash(eligible), "skipped": dict(skipped.most_common()),
            "markets": dict(markets), "windows_now": windows, "estimate": _estimate(conf, len(eligible), markets),
            "caller_id": conf.get("caller_id"), "max_per_run": int(conf.get("max_per_run") or 2000),
            "daily_cap": int(conf.get("daily_cap") or 5000), "calls_today": calls_today(root),
            "sample": [f"{t['number'][:-4]}****" for t in eligible[:20]],
            "valid_days": int(conf.get("campaign_days") or 14)}
    folder = root / "log" / "outbox"
    folder.mkdir(parents=True, exist_ok=True)
    mc.write_text(folder / f"{cid}.json", json.dumps(prev, indent=2, ensure_ascii=False) + "\n")
    ap = approved_path(root, cid)
    ap.parent.mkdir(parents=True, exist_ok=True)
    mc.write_text(ap, "\n".join(f"{t['row']}|{t['number']}" for t in eligible) + "\n")
    prev["file"] = mc.rel_posix(folder / f"{cid}.json", root)
    prev["ok"] = True
    return prev


def global_refusal(user: dict | None, conf: dict) -> str:
    if os.environ.get("MAMA_RUNNER"):
        return "the nightly runner never calls (ADR-0011)"
    if not user:
        return "unknown user: run mama-setup"
    if not conf.get("enabled"):
        return "calling is switched off (knowledge/voice.yaml `enabled: false`); the manager turns it on"
    if not mc.norm(conf.get("caller_id")):
        return "no caller_id in knowledge/voice.yaml"
    return ""


def _campaign_state(root: Path, cid: str) -> dict[str, dict]:
    """number -> {attempts, last_outcome, last_ts} for this campaign."""
    st: dict[str, dict] = {}
    latest = latest_by_sid([r for r in load_calls(root) if r.get("campaign") == cid])
    for r in latest.values():
        s = st.setdefault(r["number"], {"attempts": 0, "last_outcome": "", "last_ts": ""})
        s["attempts"] += 1
        if r.get("ts", "") >= s["last_ts"]:
            s["last_ts"], s["last_outcome"] = r.get("ts", ""), mc.norm(r.get("outcome")) or mc.norm(r.get("status"))
    return st


def _due(conf: dict, s: dict | None) -> bool:
    if not s:
        return True
    oc = s["last_outcome"]
    if oc not in RETRYABLE:
        return False
    retry = conf.get("retry") or {}
    if s["attempts"] >= 1 + int(retry.get(oc, 0) or 0):
        return False
    last = dt.datetime.strptime(s["last_ts"][:16], "%Y-%m-%d %H:%M") if s["last_ts"] else None
    gap = dt.timedelta(hours=float(retry.get("gap_hours") or 24))
    return not last or dt.datetime.strptime(mc.now_stamp(), "%Y-%m-%d %H:%M") - last >= gap


def cmd_run(root: Path, user: dict, conf: dict, cid: str, max_n: int, log=print) -> dict:
    p = root / "log" / "outbox" / f"{cid}.json"
    if not p.is_file():
        return {"ok": False, "error": f"no campaign preview {cid}: run call.py preview first"}
    prev = json.loads(mc.read_text(p))
    if prev.get("by") != user["id"]:
        return {"ok": False, "error": f"campaign {cid} belongs to {prev.get('by')}"}
    created = dt.datetime.strptime(prev["created"], "%Y-%m-%d %H:%M")
    if dt.datetime.strptime(mc.now_stamp(), "%Y-%m-%d %H:%M") - created > dt.timedelta(days=prev.get("valid_days", 14)):
        return {"ok": False, "error": f"campaign {cid} is older than {prev.get('valid_days', 14)} days: preview again"}
    if prev.get("source") != "book" and not is_manager(user):
        return {"ok": False, "error": "a list campaign is the manager's"}
    sc = scripts(root).get(prev["script"]) or {}
    probs = script_problems(prev["script"], sc)
    if script_hash(sc, conf) != prev["script_hash"]:
        probs.append("the script changed since the preview: preview again")
    dep = deployment(root)
    if dep.get("scripts", {}).get(prev["script"]) != prev["script_hash"]:
        probs.append("the deployed audio is not the previewed script: deploy, then preview again")
    if probs:
        return {"ok": False, "error": "; ".join(probs)}
    try:
        ts, _, src = _targets(root, user, prev.get("list", ""), prev.get("col", "phone"), prev.get("source") == "book")
    except (ValueError, OSError) as exc:
        return {"ok": False, "error": str(exc)}
    if src.get("list_sha256") and src["list_sha256"] != prev.get("list_sha256"):
        return {"ok": False, "error": "the list file changed since the preview: preview again"}
    ap = approved_path(root, cid)
    if not ap.is_file():
        return {"ok": False, "error": f"the approved number list for {cid} is not on this machine: preview again here"}
    approved_lines = [ln for ln in mc.read_text(ap).splitlines() if ln.strip()]
    if hashlib.sha256("\n".join(approved_lines).encode()).hexdigest() != prev["eligible_sha256"]:
        return {"ok": False, "error": f"the approved number list for {cid} changed: preview again"}
    approved = {ln.split("|", 1)[1] for ln in approved_lines}
    on = mc.today()
    sup, dnc = suppressed_numbers(root), dnc_index(root)
    blocked_uens = dnc_accounts(root)
    state = _campaign_state(root, cid)
    reached = recently_reached(root, int(conf.get("no_repeat_days") or 30)) - set(state)
    sc_markets = [str(m).upper() for m in mc.as_list(sc.get("markets"))]
    # re-check every approved number now: numbers can drop out (suppressed, DNC aged), never be added
    eligible = [t for t in ts if t["number"] in approved and t["market"] in sc_markets and not per_number_problem(
        root, conf, t, sup=sup, dnc=dnc, blocked_uens=blocked_uens, reached=reached, on=on)]
    allowed = {t["number"] for t in eligible}
    cap_run = min(int(conf.get("max_per_run") or 2000), max_n or 10 ** 9)
    cap_day = int(conf.get("daily_cap") or 5000) - calls_today(root)
    if cap_day <= 0:
        return {"ok": False, "error": "today's daily_cap is used up"}
    url = f"https://{dep['domain']}/answer?script={prev['script']}"
    cps = max(float(conf.get("calls_per_second") or 1), 0.1)
    stop = conf.get("stop_rules") or {}
    dialled, errors, refused = 0, 0, collections.Counter()
    stopped = ""
    mc.append_csv(root / "log" / "approvals.csv", {
        "ts": mc.now_stamp(), "rep": user["id"], "preview": cid, "item": "run", "draft": "", "account": "",
        "contact": "", "channel": "phone", "step": "call", "to": f"{prev['eligible']} numbers",
        "body_sha256": prev["script_hash"], "decision": "sent", "detail": "run approved", "ref": f"campaign:{cid}"},
        sd.APPROVAL_FIELDS)
    for t in ts:
        if dialled >= min(cap_run, cap_day):
            stopped = "reached max_per_run or daily_cap"
            break
        if t["number"] not in allowed:
            continue
        if not _due(conf, state.get(t["number"])):
            continue
        ok, why = window_now(root, conf, t["market"])
        if not ok:
            stopped = f"{t['market']} call window closed ({why}); run again in the next window"
            break
        row = {"ts": mc.now_stamp(), "campaign": cid, "by": user["id"], "source": prev.get("source"), "row": t["row"],
               "number": t["number"], "market": t["market"], "account": t["account"], "contact": t["contact"]}
        try:
            sid = vc.create_call(to=t["number"], from_=conf["caller_id"], url=url,
                                 ring_timeout=int(conf.get("ring_timeout_seconds") or 25),
                                 amd_timeout=int(conf.get("amd_timeout_seconds") or 6))
            append_call(root, {**row, "call_sid": sid, "status": "queued"})
            dialled += 1
            if t["account"]:
                mc.append_csv(root / "log" / "touches.csv", {
                    "ts": mc.now_stamp(), "rep": user["id"], "account": t["account"], "contact": t["contact"],
                    "channel": "phone", "step": "first", "pattern": prev["script"], "products": "", "status": "sent",
                    "reply_class": "", "ref": f"call:{sid}"}, mc.TOUCH_FIELDS)
        except vc.VoiceError as exc:
            errors += 1
            append_call(root, {**row, "status": "refused", "outcome": "refused", "detail": str(exc)[:200]})
            if re.search(r"Twilio (13227|21215|21216|21210|20003|20404)", str(exc)):
                stopped = f"Twilio refused: {exc} (check voice geographic permissions, caller ID and credentials)"
                break
        n = dialled + errors
        if n >= int(stop.get("min_calls") or 50) and errors / n > float(stop.get("failed_share") or 0.3):
            stopped = f"stop rule: {errors} of {n} calls refused by Twilio"
            break
        if dialled and dialled % 100 == 0:
            log(f"  dialled {dialled}")
        time.sleep(0 if vc.fake() else 1.0 / cps)
    mc.append_log("call", user["id"], f"campaign/{cid}", f"dialled {dialled}, refused {errors}"
                  + (f"; stopped: {stopped}" if stopped else ""), root)
    return {"ok": True, "campaign": cid, "dialled": dialled, "refused": errors, "stopped": stopped,
            "remaining": sum(1 for t in eligible if _due(conf, _campaign_state(root, cid).get(t["number"])))}


def _outcome(status: str, answered_by: str, synced: str) -> str:
    if synced:
        return synced
    if status == "no-answer":
        return "no_answer"
    if status == "busy":
        return "busy"
    if status in ("failed", "canceled"):
        return "failed"
    if status == "completed":
        return "machine" if re.match(r"machine|fax", answered_by or "") else "no_response"
    return ""


def cmd_sync(root: Path, user: dict, conf: dict, since: str) -> dict:
    rows = load_calls(root)
    latest = latest_by_sid(rows)
    open_ = {sid: r for sid, r in latest.items() if mc.norm(r.get("status")) not in FINAL_STATUS | {"refused"}
             or not mc.norm(r.get("outcome"))}
    if not open_:
        return {"ok": True, "updated": 0, "detail": "nothing to sync"}
    day = since or min((r.get("ts") or "")[:10] for r in open_.values())
    dep = deployment(root)
    try:
        status = {c["sid"]: c for c in vc.calls_since(day, conf.get("caller_id") or "")}
        oc = {}
        if dep.get("sync_service_sid"):
            oc = {i["key"]: (i.get("data") or {}) for i in vc.outcomes(dep["sync_service_sid"], dep["sync_map_sid"])}
    except vc.VoiceError as exc:
        return {"ok": False, "error": str(exc)}
    sup = suppressed_numbers(root)
    updated, counts, leads = 0, collections.Counter(), []
    for sid, r in open_.items():
        c = status.get(sid)
        if not c:
            continue
        st = mc.norm(c.get("status"))
        if st not in FINAL_STATUS:
            continue
        out = _outcome(st, c.get("answered_by", ""), mc.norm((oc.get(sid) or {}).get("outcome")))
        append_call(root, {**r, "ts": mc.now_stamp(), "status": st, "answered_by": c.get("answered_by", ""),
                           "duration": c.get("duration", ""), "outcome": out,
                           "detail": "IVR or voicemail: rep to call" if out == "machine" else ""})
        updated += 1
        counts[out] += 1
        if out == "stop" and r["number"] not in sup:
            mc.append_csv(root / "wiki" / "suppression.csv", {"value": r["number"], "type": "phone",
                                                              "reason": "call opt-out (pressed 9 / said stop)",
                                                              "added_by": user["id"], "added_on": mc.today().isoformat()},
                          ("value", "type", "reason", "added_by", "added_on"))
            sup.add(r["number"])
        if r.get("account") and out in ("interested", "callback", "not_interested", "wrong_person", "stop"):
            rc = {"interested": "interested", "callback": "not_now", "not_interested": "objection",
                  "wrong_person": "wrong_person", "stop": "unsubscribe"}[out]
            mc.append_csv(root / "log" / "touches.csv", {
                "ts": mc.now_stamp(), "rep": r.get("by"), "account": r["account"], "contact": r.get("contact"),
                "channel": "phone", "step": "reply", "pattern": "", "products": "", "status": "replied",
                "reply_class": rc, "ref": f"call:{sid}"}, mc.TOUCH_FIELDS)
        if not r.get("account") and out in ("interested", "callback"):
            leads.append({"campaign": r["campaign"], "row": r["row"], "number": r["number"], "market": r["market"],
                          "outcome": out, "call_sid": sid})
    lead_file = ""
    if leads:
        lp = root / "raw" / "lists" / f"{mc.today().isoformat()}-call-leads-{int(time.time())}.csv"
        for x in leads:
            mc.append_csv(lp, x, ("campaign", "row", "number", "market", "outcome", "call_sid"))
        lead_file = mc.rel_posix(lp, root)
    mc.append_log("call", user["id"], "log/calls.csv", f"synced {updated} calls: "
                  + ", ".join(f"{k} {v}" for k, v in counts.most_common()), root)
    return {"ok": True, "updated": updated, "outcomes": dict(counts), "suppressed": counts.get("stop", 0),
            "leads_file": lead_file}


def test_audio_url(root: Path, conf: dict, text: str, log=print) -> str:
    """Render `text` in the configured Inworld voice and host it on the test Serverless service; return its URL."""
    iw = conf.get("inworld") or {}
    if not iw.get("voice"):
        raise vc.VoiceError("set inworld.voice in knowledge/voice.yaml first")
    audio = vc.tts(text.strip(), voice=iw["voice"], model=iw.get("model") or "inworld-tts-2",
                   speaking_rate=float(iw.get("speaking_rate") or 1.0))
    path = f"/test/say-{hashlib.sha256(audio).hexdigest()[:10]}.mp3"
    (build_dir(root) / "test").mkdir(parents=True, exist_ok=True)
    (build_dir(root) / "test" / path.rsplit("/", 1)[-1]).write_bytes(audio)
    log(f"Rendered {len(audio) // 1024} KB in voice {iw['voice']}; uploading to Twilio (test service)…")
    dep = vc.deploy_flow(functions={}, assets={path: (audio, "public", "audio/mpeg")}, variables={},
                         name="sales-mama-voice-test", log=log)
    return f"https://{dep['domain']}{path}"


INTRO_LINES = {"greeting": "Hi, I am Praveen. How are you?",
               "ask_name": "Good to hear. May I know your name, please?",
               "ask_again": "Sorry, I didn't catch that. What is your name?",
               "bye": "No problem. Thank you, and have a great day. Goodbye."}


def intro_flow_url(root: Path, conf: dict, log=print) -> str:
    """Deploy the intro flow (listen, greet, ask name, thank by name) to the test service; return its entry URL."""
    import secrets as _secrets
    iw = conf.get("inworld") or {}
    if not iw.get("voice"):
        raise vc.VoiceError("set inworld.voice in knowledge/voice.yaml first")
    assets, paths = {}, {}
    for part, text in INTRO_LINES.items():
        audio = vc.tts(text, voice=iw["voice"], model=iw.get("model") or "inworld-tts-2",
                       speaking_rate=float(iw.get("speaking_rate") or 1.0))
        path = f"/intro/{part}-{hashlib.sha256(audio).hexdigest()[:10]}.mp3"
        assets[path] = (audio, "public", "audio/mpeg")
        paths[part] = path
    log(f"Rendered {len(assets)} lines in voice {iw['voice']}; deploying the intro flow to Twilio (test service)…")
    fdir = root / "voice" / "functions"
    sync_sid, map_sid = vc.ensure_sync()
    dep = vc.deploy_flow(
        functions={"/intro": (fdir / "intro.js").read_bytes(), "/say": ((fdir / "say.js").read_bytes(), "public")},
        assets=assets, name="sales-mama-voice-test", log=log,
        variables={"SYNC_SERVICE_SID": sync_sid, "SYNC_MAP_SID": map_sid, "GREETING_PATH": paths["greeting"],
                   "ASK_NAME_PATH": paths["ask_name"], "ASK_AGAIN_PATH": paths["ask_again"], "BYE_PATH": paths["bye"], "LISTEN_SECONDS": "4",
                   "LANGUAGE": (conf.get("gather") or {}).get("speech_language") or "en-US",
                   "INWORLD_KEY": vc.inworld_key(), "INWORLD_VOICE": iw["voice"],
                   "INWORLD_MODEL": iw.get("model") or "inworld-tts-2", "SAY_TOKEN": _secrets.token_urlsafe(24)})
    return f"https://{dep['domain']}/intro?step=listen", sync_sid, map_sid


def cmd_test_call(root: Path, user: dict, conf: dict, to: str, hold: int, say: str = "", flow: str = "",
                  log=print) -> dict:
    """One call to the manager's own phone to prove the Twilio line works: answer -> AMD -> hold -> hang up."""
    if not is_manager(user):
        return {"ok": False, "error": "test calls are for the manager, to their own phone"}
    v = pc.classify(to, "SG")
    if v["valid"] != "Y":
        return {"ok": False, "error": f"{to}: {v['fail_reason']} ({v['detail']})"}
    if v["market"] in NEVER:
        return {"ok": False, "error": "Indian number: never called automatically (TRAI)"}
    caller = mc.norm(conf.get("caller_id"))
    if not caller:
        return {"ok": False, "error": "no caller_id in knowledge/voice.yaml"}
    hold = max(0, min(int(hold), 5))
    twiml = f'<Response><Pause length="{hold}"/><Hangup/></Response>' if hold else "<Response><Hangup/></Response>"
    flow_url, sync_ids = "", None
    try:
        if flow == "intro":
            flow_url, *sync_ids = intro_flow_url(root, conf, log)
        elif say:
            url = test_audio_url(root, conf, say, log)
            twiml = f"<Response><Play>{url}</Play><Hangup/></Response>"
        sid = vc.create_call(to=v["e164"], from_=caller, url=flow_url, twiml="" if flow_url else twiml,
                             ring_timeout=int(conf.get("ring_timeout_seconds") or 25), amd_timeout=3,
                             amd=not (say or flow_url))
        log(f"Calling {v['e164'][:-4]}**** from {caller} · {sid}")
        last = {}
        for _ in range(60):
            last = vc.get_call(sid)
            if mc.norm(last.get("status")) in FINAL_STATUS:
                break
            time.sleep(0 if vc.fake() else 2)
        heard = {}
        if sync_ids:
            time.sleep(0 if vc.fake() else 2)
            heard = next((i.get("data") or {} for i in vc.outcomes(*sync_ids) if i.get("key") == sid), {})
    except vc.VoiceError as exc:
        return {"ok": False, "error": str(exc)}
    note = (f"heard name: {heard.get('name')}" if heard.get("name") else f"outcome: {heard.get('outcome') or 'none recorded'}") \
        if flow else "played the line, then hung up" if say and last.get("status") == "completed" else \
        {"human": "a person answered and spoke: hung up", "unknown": "answered, nobody spoke within 3 s: hung up",
            "": ""}.get(last.get("answered_by", ""), f"answered by {last.get('answered_by')}: hung up")
    out_dir = root / "voice" / "data"
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "test-calls.log", "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"ts": mc.now_stamp(), "by": user["id"], "sid": sid, **last}) + "\n")
    mc.append_log("call", user["id"], "test-call", f"test call to own phone: {last.get('status')} "
                  f"{last.get('answered_by') or ''} {last.get('duration')}s", root)
    return {"ok": True, "sid": sid, "status": last.get("status"), "answered_by": last.get("answered_by"),
            "name_heard": heard.get("name", "") if flow else None,
            "duration_s": last.get("duration"), "price": last.get("price"), "note": note}


def cmd_status(root: Path, cid: str) -> dict:
    latest = latest_by_sid([r for r in load_calls(root) if not cid or r.get("campaign") == cid])
    by_c: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for r in latest.values():
        by_c[r["campaign"]][mc.norm(r.get("outcome")) or mc.norm(r.get("status")) or "queued"] += 1
    out = {}
    for c, cnt in by_c.items():
        p = root / "log" / "outbox" / f"{c}.json"
        prev = json.loads(mc.read_text(p)) if p.is_file() else {}
        out[c] = {"eligible": prev.get("eligible"), "dialled": sum(cnt.values()), "outcomes": dict(cnt.most_common()),
                  "script": prev.get("script"), "source": prev.get("source")}
    return {"ok": True, "campaigns": out}


# ----------------------------------------------------------------------------
def _print_preview(p: dict) -> None:
    print(f"Campaign {p['id']} · calling {'on' if p['calling_enabled'] else 'OFF'} · {p['source']} · script {p['script']}")
    for prob in p["script_problems"]:
        print(f"  ! {prob}")
    print(f"  Numbers: {p['targets']} · eligible {p['eligible']} · caller ID {p['caller_id']}")
    for k, v in p["skipped"].items():
        print(f"    not called {v}: {k}")
    print("  Markets: " + ", ".join(f"{m} {n} ({p['windows_now'].get(m)})" for m, n in p["markets"].items()))
    e = p["estimate"]
    print(f"  Estimate: {e['dial_hours_at_cps']} h of dialling at the account's rate; at least "
          f"{e['min_days_by_daily_cap']} days by the daily cap; ~{e['expected_answered']} answered"
          + (f"; ~USD {e['est_cost_usd']}" if e["est_cost_usd"] is not None else "; cost: set price_per_minute"))
    print(f"  Per run: at most {p['max_per_run']} · daily cap {p['daily_cap']} (used today {p['calls_today']})")
    print("  Script (what people hear):")
    for part, text in (p.get("script_text") or {}).items():
        print(f"    {part}: {text}")
    print("  Sample: " + ", ".join(p["sample"][:10]))
    if p["eligible"] and not p["script_problems"]:
        print(f"\nTo call, approve: python3 scripts/call.py run {p['id']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Outbound voice calls (ADR-0011): checked, approved, scripted.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("render")
    r.add_argument("--script", default="")
    dp = sub.add_parser("deploy")
    d = sub.add_parser("dnc-import")
    d.add_argument("--file", required=True)
    d.add_argument("--checked-on", required=True)
    pv = sub.add_parser("preview")
    pv.add_argument("--script", required=True)
    g = pv.add_mutually_exclusive_group(required=True)
    g.add_argument("--list", help="phone_check.py output CSV")
    g.add_argument("--book", action="store_true", help="contacts of accounts you own")
    pv.add_argument("--col", default="phone")
    pv.add_argument("--limit", type=int, default=0)
    ru = sub.add_parser("run")
    ru.add_argument("campaign")
    ru.add_argument("--max", type=int, default=0)
    sy = sub.add_parser("sync")
    sy.add_argument("--since", default="")
    st = sub.add_parser("status")
    st.add_argument("campaign", nargs="?", default="")
    tc = sub.add_parser("test-call")
    tc.add_argument("--to", required=True, help="your own phone number")
    tc.add_argument("--hold", type=int, default=1, help="seconds to stay on after a person is detected (0-5)")
    tc.add_argument("--say", default="", help="a short line to play in the Inworld voice when answered")
    tc.add_argument("--flow", choices=["intro"], default="", help="intro: listen, greet, ask the name, thank by name")
    for sp in (r, dp, d, pv, ru, sy, st, tc):
        sp.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    if mc.yaml is None:
        print(mc.YAML_MISSING)
        return 1
    root = mc.repo_root()
    user = mc.current_user(root)
    conf = cfg(root)
    if os.environ.get("MAMA_RUNNER") and args.cmd in ("render", "deploy", "dnc-import", "run", "test-call"):
        out = {"ok": False, "error": "the nightly runner never calls or deploys (ADR-0011)"}
    elif not user:
        out = {"ok": False, "error": "unknown user: run mama-setup"}
    elif args.cmd == "render":
        try:
            out = cmd_render(root, user, conf, args.script)
        except vc.VoiceError as exc:
            out = {"ok": False, "error": str(exc)}
    elif args.cmd == "deploy":
        out = cmd_deploy(root, user, conf)
    elif args.cmd == "dnc-import":
        out = cmd_dnc_import(root, user, Path(args.file).expanduser(), args.checked_on)
    elif args.cmd == "preview":
        out = cmd_preview(root, user, conf, args.script, args.list or "", args.col, args.book, args.limit)
        if out.get("ok") and not args.json:
            _print_preview(out)
            return 0
    elif args.cmd == "run":
        refusal = global_refusal(user, conf)
        out = {"ok": False, "error": refusal} if refusal else cmd_run(root, user, conf, args.campaign, args.max)
    elif args.cmd == "sync":
        out = cmd_sync(root, user, conf, args.since)
    elif args.cmd == "test-call":
        out = cmd_test_call(root, user, conf, args.to, args.hold, args.say, args.flow)
    else:
        out = cmd_status(root, args.campaign)
    if args.json:
        print(json.dumps(out, indent=2, ensure_ascii=False))
    elif not out.get("ok"):
        print(f"Not done: {out.get('error')}")
    elif args.cmd == "status":
        if not out["campaigns"]:
            print("No calls yet.")
        for c, v in out["campaigns"].items():
            print(f"{c} · {v['source']} · {v['script']} · dialled {v['dialled']} of {v['eligible']} eligible")
            print("   " + " · ".join(f"{k} {n}" for k, n in v["outcomes"].items()))
    else:
        print(json.dumps({k: v for k, v in out.items() if k != "ok"}, indent=2, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
