"""Is this Singapore company legitimate? Registry checks plus web evidence (/company-check, ADR-0008).

    python3 scripts/company_check.py check 202524169M [--json]
    python3 scripts/company_check.py check "Kestrel Physio" [--json]
    python3 scripts/company_check.py check 202524169M --evidence a.json --evidence b.json --save
    python3 scripts/company_check.py batch --owner me | --pool | --file uens.csv [--save]
    python3 scripts/company_check.py leads [--industries fnb,retail] [--limit 100] [--save]
    python3 scripts/company_check.py enrich-leads company-check/leads/<file>.csv vendor.json

Needs the local index: `python3 scripts/registry_data.py refresh`. Thresholds live in
knowledge/company_check.yaml. Each check returns pass, warn, fail, unknown or n/a, and the
verdict is one of: Not found, Not active, Red flag, Verified, Likely legitimate,
Registry OK - needs web check, Caution.

Evidence files come from the `verifier` subagents (one per focus: identity, people, size, risk):
    {"uen": "...", "website": {"url", "shows_name", "shows_uen", "snapshot"},
     "premises": {"seen", "detail", "snapshot"}, "employees": {"min", "max", "detail", "snapshot"},
     "headcount": [{"kind", "min", "max", "detail", "source", "date", "estimate", "snapshot"}],
     "revenue": [{"min", "max", "currency", "year", "detail", "source", "estimate", "snapshot"}],
     "sites": [{"kind", "name", "area", "count", "source", "snapshot"}],
     "activity": [{"date", "what", "snapshot"}], "adverse": [{"what", "snapshot"}], "mas_alert": false}
Headcount comes only from the web, a vendor or the CRM, never from ACRA (officers are not employees).
Revenue (S1) and sites/outlets (S2) are shown for information and never change the verdict or score.
Vendor lookups (CompanyData, RocketReach, Apollo MCP) add {"vendor": [{"name", "employees", "industry",
"website", "founded", "snapshot"}]} and may set employees {"min", "max", "estimate": true, "source"}.
A vendor headcount is an estimate: it can pass E1 but never fails it on its own.
Business emails ({"email": "sales@..."} or {"emails": [...]}, or `check --email`) get check D1 from
scripts/email_check.py (format, mail servers, throwaway or free-mail domain, match to the company, domain age,
SPF/DMARC; nothing is sent). D1 is shown for information and never changes the verdict or score.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
import json
import re
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mama_common as mc  # noqa: E402
import email_check as emc  # noqa: E402
import registry_data as rd  # noqa: E402
from resolve import legal_form, name_tokens, norm_name  # noqa: E402

UEN_RE = mc.REG_PATTERNS["uen"][0]
RANK = {"pass": 0, "n/a": 0, "info": 0, "unknown": 1, "warn": 2, "fail": 3}
NO_AR = ("sole proprietorship", "partnership", "limited liability partnership", "limited partnership")


# ----------------------------------------------------------------------------
# Lookup
# ----------------------------------------------------------------------------
def connect(root: Path) -> sqlite3.Connection:
    p = rd.db_path(root)
    if not p.is_file():
        raise SystemExit("No registry index yet: run `python3 scripts/registry_data.py refresh` (about 1 GB, "
                         "a few minutes).")
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def name_conf(query: str, name: str) -> float:
    q, n = name_tokens(query), name_tokens(name)
    if not q or not n:
        return 0.0
    if q == n:
        qf, nf = legal_form(query), legal_form(name)
        return 1.0 if not qf or qf == nf else 0.85
    qc, nc = "".join(q), "".join(n)
    if qc == nc:
        return 0.91
    seq = difflib.SequenceMatcher(None, qc, nc).ratio()
    conf = min(0.88, 0.9 * seq)
    if set(q) <= set(n) or set(n) <= set(q):
        conf = max(conf, 0.80 if len(set(q) & set(n)) >= 2 else conf)
    return round(conf, 3)


def lookup(con: sqlite3.Connection, query: str, cfg: dict) -> dict:
    """{'match': row|None, 'live': bool, 'candidates': [...], 'how': str}"""
    q = re.sub(r"\s+", "", query).upper()
    if UEN_RE.match(q):
        row = con.execute("SELECT * FROM live WHERE uen = ?", (q,)).fetchone()
        if row:
            return {"match": dict(row), "live": True, "candidates": [], "how": "UEN"}
        row = con.execute("SELECT * FROM all_entities WHERE uen = ?", (q,)).fetchone()
        return {"match": dict(row) if row else None, "live": False, "candidates": [], "how": "UEN"}
    nm = cfg.get("name_match") or {}
    auto, floor = float(nm.get("auto", 0.90)), float(nm.get("candidates", 0.70))
    nn = norm_name(query)
    toks = [t for t in re.findall(r"[a-z0-9]+", nn) if len(t) > 1]
    rows: dict[str, dict] = {}
    for r in con.execute("SELECT * FROM live WHERE name_norm = ?", (nn,)):
        rows[r["uen"]] = dict(r)
    if toks:
        fts = " AND ".join(f'"{t}"*' for t in toks[:6])
        for r in con.execute("SELECT l.* FROM names_fts f JOIN live l ON l.uen = f.uen WHERE names_fts MATCH ? "
                             "LIMIT 200", (fts,)):
            rows.setdefault(r["uen"], dict(r))
    scored = sorted(((name_conf(query, r["name"]), r) for r in rows.values()), key=lambda x: -x[0])
    cands = [{"uen": r["uen"], "name": r["name"], "conf": c, "status": r["status"]} for c, r in scored if c >= floor][:8]
    if scored and scored[0][0] >= auto and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.05):
        return {"match": scored[0][1], "live": True, "candidates": cands, "how": f"name ({scored[0][0]:.2f})"}
    if not cands:  # maybe it exists but isn't live
        r = con.execute("SELECT * FROM all_entities WHERE name_norm = ? LIMIT 1", (nn,)).fetchone()
        if r:
            return {"match": dict(r), "live": False, "candidates": [], "how": "name (not live)"}
    return {"match": None, "live": False, "candidates": cands, "how": "name"}


# ----------------------------------------------------------------------------
# Checks
# ----------------------------------------------------------------------------
def months_between(a: dt.date, b: dt.date) -> float:
    return (b - a).days / 30.44


def chk(cid: str, name: str, result: str, detail: str, source: str = "ACRA") -> dict:
    return {"id": cid, "check": name, "result": result, "detail": detail, "source": source}


LIST_KEYS = ("activity", "adverse", "vendor", "headcount", "revenue", "sites", "emails")
RISK_KEYS = {"adverse", "mas_alert"}


def merge_evidence(paths: list) -> dict:
    """Merge verifier / data evidence (file paths or dicts). `searched` records which topics were actually
    looked at, so a topic nobody searched stays unknown instead of reading as "none found"."""
    ev: dict = {k: [] for k in LIST_KEYS}
    searched: set[str] = set()
    for p in paths:
        data = p if isinstance(p, (dict, list)) else json.loads(Path(p).read_text(encoding="utf-8"))
        for item in data if isinstance(data, list) else [data]:
            for k, v in (item or {}).items():
                if k == "email":  # one address -> the emails list
                    k, v = "emails", [v] if v else []
                if k in LIST_KEYS or k == "mas_alert" or k == "premises":
                    searched.add(k)
                elif k == "website" and isinstance(v, dict) and ("shows_name" in v or "shows_uen" in v):
                    searched.add(k)
                if k in LIST_KEYS:  # skip items already merged, so re-merging saved evidence is idempotent
                    have = {json.dumps(i, sort_keys=True, default=str) for i in ev[k]}
                    ev[k] += [i for i in (v or []) if json.dumps(i, sort_keys=True, default=str) not in have]
                elif k == "mas_alert":
                    ev[k] = bool(ev.get(k)) or bool(v)
                elif isinstance(v, dict) and isinstance(ev.get(k), dict):
                    ev[k] = {**ev[k], **{a: b for a, b in v.items() if b not in (None, "")}}
                elif v not in (None, ""):
                    ev.setdefault(k, v)
    ev["searched"] = sorted(searched | set(ev.get("searched") or []))
    return ev


def web_checked(ev: dict | None) -> bool:
    """A verifier searched the risk topic (legacy saved evidence without `searched` counts as web-checked)."""
    if not ev:
        return False
    s = ev.get("searched")
    return True if s is None else bool(RISK_KEYS & set(s))


_CRM_CACHE: dict[str, dict[str, tuple[int | None, str]]] = {}


def crm_employees(root: Path, uen: str) -> tuple[int | None, str]:
    """Headcount from the account page with this registry ID (read once per process; batches call it a lot)."""
    key = str(root)
    if key not in _CRM_CACHE:
        idx: dict[str, tuple[int | None, str]] = {}
        for page in mc.iter_pages("account", root):
            m = page.meta or {}
            rid = re.sub(r"\s+", "", mc.norm(m.get("reg_id"))).upper()
            if rid and rid not in idx:
                try:
                    idx[rid] = (int(m.get("employees")), page.rel)
                except (TypeError, ValueError):
                    idx[rid] = (None, page.rel)
        _CRM_CACHE[key] = idx
    return _CRM_CACHE[key].get(uen, (None, ""))


HEADCOUNT_RANK = {"stated": 0, "team_page": 1, "job_postings": 2, "award": 3, "news": 3, "crm": 4,
                  "size_band": 5, "vendor": 6}


def _int(x) -> int | None:
    return x if isinstance(x, int) and not isinstance(x, bool) else None


def headcount_items(ev: dict, crm_n: int | None, crm_src: str) -> list[dict]:
    """Every headcount claim from the web, a vendor or the CRM, best first. Never ACRA."""
    items = [{**h, "kind": h.get("kind") or "news"} for h in ev.get("headcount") or []
             if _int(h.get("min")) is not None or _int(h.get("max")) is not None]
    emp = ev.get("employees") or {}
    if _int(emp.get("min")) is not None or _int(emp.get("max")) is not None:  # legacy single-claim shape
        items.append({**emp, "kind": "vendor" if emp.get("estimate") else "stated",
                      "source": emp.get("source") or ("vendor" if emp.get("estimate") else "web")})
    if crm_n is not None:
        items.append({"kind": "crm", "min": crm_n, "max": crm_n, "detail": f"{crm_n} employees", "source": "CRM",
                      "snapshot": crm_src})
    for h in items:
        if h["kind"] in ("size_band", "vendor"):
            h["estimate"] = True
    return sorted(items, key=lambda h: (bool(h.get("estimate")), HEADCOUNT_RANK.get(h["kind"], 3),
                                        -(_int(h.get("min")) or 0)))


def _hc_text(h: dict) -> str:
    lo, hi = _int(h.get("min")), _int(h.get("max"))
    src = f"{h.get('source') or h['kind']}{', estimate' if h.get('estimate') else ''}"
    if h.get("detail"):
        return f"{h['detail']} · {src}"
    n = f"{lo}-{hi}" if lo is not None and hi is not None and lo != hi else f"{lo if lo is not None else hi} people"
    return f"{n} ({src})"


def revenue_text(r: dict) -> str:
    code = str(r.get("currency") or "").strip().upper()  # never assume SGD: a missing currency stays unknown
    cur = {"SGD": "S$", "MYR": "RM", "INR": "₹", "USD": "US$"}.get(code, f"{code} " if code else "")

    def money(x):
        return f"{cur}{x / 1e6:g}M" if x >= 1e6 else f"{cur}{x:,.0f}"
    lo, hi = _int(r.get("min")), _int(r.get("max"))
    amt = (f"{money(lo)}-{money(hi)[len(cur):]}" if lo is not None and hi is not None and lo != hi
           else money(lo if lo is not None else hi) if (lo is not None or hi is not None) else (r.get("detail") or "?"))
    if not code and (lo is not None or hi is not None):
        amt += " (currency unknown)"
    year = f" {r['year']}" if r.get("year") else ""
    return f"{amt}{year} ({r.get('source') or 'web'}{', estimate' if r.get('estimate') else ''})"


def evaluate(root: Path, con: sqlite3.Connection, row: dict, cfg: dict, ev: dict | None) -> list[dict]:
    f = cfg.get("filters") or {}
    today = mc.today()
    meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
    as_of = mc.to_date(str(meta.get("acra_updated") or "")[:10]) or today  # filings are as of the data, not today
    out: list[dict] = []
    ev = ev or {}
    etype = (row.get("entity_type") or "").lower()

    # C1 annual return within N months (companies only)
    reg = mc.to_date(row.get("reg_date"))
    ar = mc.to_date(row.get("ar_date"))
    age = months_between(reg, today) if reg else None
    if any(x in etype for x in NO_AR):
        out.append(chk("C1", "Annual return", "n/a", f"{row.get('entity_type')}: no annual return"))
    elif age is not None and age < float(f.get("new_company_months", 19)) and not ar:
        out.append(chk("C1", "Annual return", "n/a", f"incorporated {reg} ({age:.0f} months): first annual return not due"))
    elif ar and months_between(ar, as_of) <= float(f.get("annual_return_months", 13)):
        out.append(chk("C1", "Annual return", "pass", f"filed {ar} ({months_between(ar, as_of):.0f} months before the "
                                                      f"{as_of} data)"))
    else:
        due0 = mc.to_date(row.get("acct_due"))
        grace = int(f.get("filing_grace_days", 60))
        if due0 and 0 <= (as_of - due0).days <= grace:
            out.append(chk("C1", "Annual return", "warn", f"last filed {ar or 'never'}; next was due {due0}, "
                                                          f"{(as_of - due0).days} days before the {as_of} data: may be "
                                                          "filed but not yet in this month's data"))
        else:
            out.append(chk("C1", "Annual return", "fail",
                           f"last filed {ar or 'never'}; more than {f.get('annual_return_months', 13)} months before "
                           f"the {as_of} data"))

    # C2 accounts overdue
    due = mc.to_date(row.get("acct_due"))
    if due and (as_of - due).days > int(f.get("accounts_overdue_days", 30)) and not any(x in etype for x in NO_AR):
        out.append(chk("C2", "Accounts due", "warn", f"accounts were due {due}"))
    else:
        out.append(chk("C2", "Accounts due", "pass" if due else "n/a", f"next due {due}" if due else "none on record"))

    # C3 age
    if age is None:
        out.append(chk("C3", "Age", "unknown", "no registration date"))
    elif age < float(f.get("min_age_months", 12)):
        out.append(chk("C3", "Age", "warn", f"new company: registered {reg} ({age:.0f} months)"))
    else:
        out.append(chk("C3", "Age", "pass", f"registered {reg} ({age / 12:.1f} years)"))

    # P1-P3 address
    postal = row.get("postal") or ""
    has_addr = bool(postal and (row.get("street") or row.get("building")))
    out.append(chk("P1", "Address on record", "pass" if has_addr else "fail",
                   f"postal sector {postal[:2]}" if has_addr else "no local address in ACRA"))
    n_same = 0
    if postal:
        key = rd.address_key(postal, row.get("level"), row.get("unit"))
        r = con.execute("SELECT n FROM address_counts WHERE key = ?", (key,)).fetchone()
        n_same = int(r["n"]) if r else 0
    vo = postal in [str(x) for x in mc.as_list(f.get("virtual_office_postal_codes"))]
    group = 0
    if n_same >= int(f.get("shared_address_warn", 20)) and not vo and not (row.get("level") or row.get("unit")):
        # no unit number: the count is the whole building (a tower), so it can't show a virtual office
        out.append(chk("P2", "Physical or virtual", "info",
                       f"no unit number in ACRA; {n_same} live entities list this building without a unit"))
    elif n_same >= int(f.get("shared_address_warn", 20)) and not vo:
        # a group headquarters (DBS, Singtel…) houses many related entities: not a registered-address service
        first = next((t for t in (row.get("name_norm") or "").split() if len(t) >= 3), "")
        names = [r[0] for r in con.execute(
            "SELECT name_norm FROM live WHERE postal = ? AND UPPER(LTRIM(level, '0')) = ? AND UPPER(LTRIM(unit, '0')) = ? "
            "LIMIT 1000", (postal, (row.get("level") or "").upper().lstrip("0"), (row.get("unit") or "").upper().lstrip("0")))]
        stem = first[:4]
        group = sum(1 for nm in names if stem and nm.split()[:1] and nm.split()[0][:4] == stem) if names else 0
        if names and group / len(names) >= float(f.get("group_address_share", 0.5)):
            out.append(chk("P2", "Physical or virtual", "pass",
                           f"group address: {group} of {len(names)} entities here share the name “{first.upper()}…”"))
    if any(c["id"] == "P2" for c in out):
        pass
    elif vo or n_same >= int(f.get("shared_address_strong", 100)):
        out.append(chk("P2", "Physical or virtual", "warn",
                       f"{n_same} live entities share this address" + (" (known virtual office)" if vo else "")
                       + ": corporate secretary or virtual office"))
    elif n_same >= int(f.get("shared_address_warn", 20)):
        out.append(chk("P2", "Physical or virtual", "warn", f"{n_same} live entities share this address: likely a "
                                                               "registered-address service"))
    else:
        out.append(chk("P2", "Physical or virtual", "pass" if has_addr else "unknown",
                       f"{n_same} live entit{'y' if n_same == 1 else 'ies'} at this address"))
    home = False
    if row.get("block") and row.get("street"):
        h = con.execute("SELECT residential, commercial FROM hdb WHERE key = ?",
                        (rd.norm_block(row["block"]) + "|" + rd.norm_street(row["street"]),)).fetchone()
        home = bool(h and h["residential"].startswith("Y") and not h["commercial"].startswith("Y"))
    out.append(chk("P3", "Home-based", "info" if home else "n/a",
                   "HDB residential block: home-based business" if home else "not an HDB residential block",
                   "HDB"))
    prem = ev.get("premises") or {}
    out.append(chk("P4", "Premises seen", "pass" if prem.get("seen") else ("unknown" if not prem else "warn"),
                   prem.get("detail") or ("no web evidence yet" if not prem else "no operating premises found"),
                   prem.get("snapshot") or "web"))

    # E1 employees > 3: web, vendor or CRM evidence only, never ACRA, never guessed
    need = int(f.get("min_employees", 4))
    crm_n, crm_src = crm_employees(root, row["uen"])
    items = headcount_items(ev, crm_n, crm_src)
    firm = [h for h in items if not h.get("estimate")]
    passing = next((h for h in items if (_int(h.get("min")) or 0) >= need), None)
    below = next((h for h in firm if _int(h.get("max")) is not None and h["max"] < need), None)
    if passing and not (passing.get("estimate") and below):
        out.append(chk("E1", "Employees > 3", "pass", _hc_text(passing), passing.get("snapshot") or "web"))
    elif below:
        out.append(chk("E1", "Employees > 3", "fail", _hc_text(below), below.get("snapshot") or "web"))
    elif items and _int(items[0].get("max")) is not None and items[0]["max"] < need:
        # an estimate (profile-based counts undercount frontline staff) can warn, never fail
        out.append(chk("E1", "Employees > 3", "warn", _hc_text(items[0]), items[0].get("snapshot") or "web"))
    elif items:
        out.append(chk("E1", "Employees > 3", "unknown", "inconclusive: " + _hc_text(items[0]),
                       items[0].get("snapshot") or "web"))
    else:
        out.append(chk("E1", "Employees > 3", "unknown", "no headcount found on the web or in the CRM", "web"))

    # A1-A4 external
    b = con.execute("SELECT * FROM bca WHERE uen = ? ORDER BY expiry DESC LIMIT 1", (row["uen"],)).fetchone()
    if b and (mc.to_date(b["expiry"]) or today) >= today:
        out.append(chk("A1", "BCA contractor", "pass", f"{b['workhead']} grade {b['grade']}, valid to {b['expiry']}", "BCA"))
    else:
        out.append(chk("A1", "BCA contractor", "info" if b else "n/a",
                       f"registration expired {b['expiry']}" if b else "not a BCA registered contractor", "BCA"))
    since = (today - dt.timedelta(days=365 * int(f.get("gebiz_years", 3)))).isoformat()
    g = con.execute("SELECT COUNT(*) n, MAX(award_date) last, SUM(amount) total FROM gebiz WHERE name_norm = ? "
                    "AND award_date >= ?", (row.get("name_norm") or norm_name(row.get("name", "")), since)).fetchone()
    if g and g["n"]:
        out.append(chk("A2", "GeBIZ supplier", "pass", f"{g['n']} award(s), last {g['last']}, S${(g['total'] or 0):,.0f}", "GeBIZ"))
    else:
        out.append(chk("A2", "GeBIZ supplier", "n/a", f"no government award since {since}", "GeBIZ"))
    web = ev.get("website") or {}
    if web.get("url") and (web.get("shows_uen") or web.get("shows_name")):
        out.append(chk("A3", "Website identity", "pass",
                       f"{web['url']} shows the {'UEN' if web.get('shows_uen') else 'legal name'}", web.get("snapshot") or "web"))
    else:
        looked = bool(web) and (ev.get("searched") is None or "website" in ev["searched"])
        out.append(chk("A3", "Website identity", "warn" if web and looked else "unknown",
                       f"{web.get('url') or 'no website'}: name/UEN not shown" if web and looked
                       else (f"{web['url']}: identity not checked" if web.get("url") else "no web evidence yet"),
                       web.get("snapshot") or "web"))
    cutoff = (today - dt.timedelta(days=365)).isoformat()
    recent = [a for a in ev.get("activity") or [] if str(a.get("date", "")) >= cutoff]
    act_looked = bool(ev) and (ev.get("searched") is None or "activity" in ev["searched"])
    out.append(chk("A4", "Recent activity", "pass" if recent else ("warn" if act_looked else "unknown"),
                   f"{len(recent)} item(s) in 12 months, e.g. {recent[0].get('what', '')}" if recent
                   else ("nothing found in 12 months" if act_looked else "not searched yet"),
                   recent[0].get("snapshot", "web") if recent else "web"))

    # R1-R3 red flags
    adverse = ev.get("adverse") or []
    since = (today - dt.timedelta(days=365 * int(f.get("adverse_years", 5)))).isoformat()
    # a red flag is recent and about this company; historic, subsidiary or undated items only warn
    serious = [a for a in adverse if str(a.get("about", "company")) in ("company", "")
               and str(a.get("date", ""))[:10] >= since and re.match(r"\d{4}-\d{2}", str(a.get("date", "")))]
    if serious or ev.get("mas_alert"):
        out.append(chk("R1", "Adverse media / MAS alert", "fail",
                       "; ".join(a.get("what", "") for a in serious) or "on the MAS Investor Alert List",
                       (serious[0].get("snapshot") if serious else "") or "web"))
    elif adverse:
        out.append(chk("R1", "Adverse media / MAS alert", "warn",
                       "historic, subsidiary or undated: " + "; ".join(a.get("what", "")[:120] for a in adverse),
                       adverse[0].get("snapshot") or "web"))
    else:
        out.append(chk("R1", "Adverse media / MAS alert", "pass" if web_checked(ev) else "unknown",
                       "none found" if web_checked(ev) else "not searched yet", "web"))
    shell = any(str(row.get("ssic") or "").startswith(str(p)) for p in mc.as_list(f.get("shell_ssic_prefixes")))
    shared = any(c["id"] == "P2" and c["result"] == "warn" for c in out)
    no_web = not (web.get("url"))
    if shell and shared and (no_web or not ev):
        out.append(chk("R2", "Shell-like profile", "warn",
                       f"SSIC {row.get('ssic')} ({row.get('ssic_desc')}) at a shared address"
                       + (" with no website" if ev else "; check the web")))
    else:
        out.append(chk("R2", "Shell-like profile", "pass", "no"))
    fn = int(row.get("former_names") or 0)
    out.append(chk("R3", "Name changes", "warn" if fn >= int(f.get("name_changes_flag", 3)) else "pass",
                   f"{fn} former name(s)"))

    # D1 business email: shown for information, never part of the verdict or score
    emails = list(dict.fromkeys(str(e).strip().lower() for e in ev.get("emails") or [] if str(e).strip()))
    if emails:
        site = (ev.get("website") or {}).get("url", "") or (
            ((latest_report(root, row.get("uen", "")) or {}).get("evidence") or {}).get("website") or {}).get("url", "")
        best = emc.best([emc.check_email(root, e, row.get("name", ""), site, want_mailbox=bool(cfg.get("_mailbox", True)))
                         for e in emails[:5]])
        more = f" (best of {len(emails)} addresses)" if len(emails) > 1 else ""
        out.append({**chk("D1", "Business email", best["result"], best["detail"] + more, "DNS/RDAP/SMTP"),
                    "email": best["email"], "mailbox": best.get("mailbox_status", "not checked")})
    else:
        out.append(chk("D1", "Business email", "unknown", "no business email on record", "web"))

    # S1-S2 size: shown for information, never part of the verdict or score
    rev = best_revenue(ev)
    out.append(chk("S1", "Revenue", "info" if rev else "unknown",
                   revenue_text(rev) if rev else ("no revenue found on the web" if ev else "no web evidence yet"),
                   (rev or {}).get("snapshot") or "web"))
    st = sites_summary(ev)
    out.append(chk("S2", "Sites / outlets", "info" if st else "unknown",
                   st["text"] if st else ("no sites or outlets found on the web" if ev else "no web evidence yet"),
                   (st or {}).get("snapshot") or "web"))
    return out


def best_revenue(ev: dict) -> dict | None:
    """Prefer a stated figure over an estimate band, then the latest year."""
    items = [r for r in ev.get("revenue") or [] if _int(r.get("min")) is not None or _int(r.get("max")) is not None]
    return sorted(items, key=lambda r: (bool(r.get("estimate")), -int(r.get("year") or 0)))[0] if items else None


def sites_summary(ev: dict) -> dict | None:
    """Distinct operating sites (outlets, branches, clinics, offices, warehouses) seen on the web."""
    sites = ev.get("sites") or []
    seen, uniq = set(), []
    for s in sites:
        key = mc.norm(s.get("name") or s.get("area") or "").lower()
        if key and key not in seen:
            seen.add(key)
            uniq.append(s)
    n = max([len(uniq)] + [_int(s.get("count")) or 0 for s in sites])
    if not n:
        return None
    kinds = sorted({str(s.get("kind") or "site") for s in sites})
    src = sorted({str(s.get("source") or "web") for s in sites})
    areas = ", ".join(dict.fromkeys(str(s.get("area")) for s in uniq if s.get("area")))
    text = (f"{n} {'/'.join(kinds)}{'s' if n > 1 else ''}" + ("" if n > 1 else " (single site)")
            + (f": {areas[:120]}" if areas else "") + f" ({', '.join(src)[:60]})")
    return {"count": n, "multi": n > 1, "text": text, "snapshot": next((s.get("snapshot") for s in sites
                                                                         if s.get("snapshot")), "")}


def verdict(checks: list[dict], has_evidence: bool, cfg: dict) -> tuple[str, int, list[str]]:
    r = {c["id"]: c["result"] for c in checks}
    w = cfg.get("weights") or {}
    external = sum(1 for k in ("A1", "A2", "A3", "A4") if r.get(k) == "pass")
    score = (int(w.get("live", 25))
             + (int(w.get("annual_return", 20)) if r.get("C1") in ("pass", "n/a")
                else int(w.get("annual_return", 20)) // 2 if r.get("C1") == "warn" else 0)
             + (int(w.get("physical_address", 15)) if r.get("P1") == "pass" and r.get("P2") != "warn" else 0)
             + (int(w.get("employees", 10)) if r.get("E1") == "pass" else 0)
             + min(int(w.get("external", 20)), 5 * external)
             + (int(w.get("age", 10)) if r.get("C3") == "pass" else 0))
    reasons = [f"{c['check']}: {c['detail']}" for c in checks if c["result"] in ("warn", "fail")]
    if r.get("R1") == "fail":
        return "Red flag", score, reasons
    ar_ok = r.get("C1") in ("pass", "n/a")
    physical = r.get("P1") == "pass" and r.get("P2") != "warn"
    if not has_evidence:
        return ("Registry OK - needs web check" if ar_ok and physical and r.get("C2") != "warn" else "Caution"), \
            score, reasons
    if ar_ok and physical and r.get("E1") == "pass" and external >= 2 and r.get("R2") != "warn":
        return "Verified", score, reasons
    if (ar_ok or r.get("C1") == "warn") and r.get("P1") == "pass" and external >= 1 and r.get("R2") != "warn":
        return "Likely legitimate", score, reasons  # a filing only just due (grace window) doesn't block this
    return "Caution", score, reasons


def run_check(root: Path, con, cfg: dict, query: str, evidence: list | None = None) -> dict:
    found = lookup(con, query, cfg)
    row = found["match"]
    base = {"query": query, "how": found["how"], "candidates": found["candidates"],
            "checked": mc.today().isoformat(), "dataset": _dataset(con)}
    if not row:
        return {**base, "verdict": "Not found" if not found["candidates"] else "Ambiguous", "score": 0,
                "checks": [chk("G1", "Found in ACRA", "fail" if not found["candidates"] else "unknown",
                               "no match" if not found["candidates"] else "several possible matches: pick one")]}
    if not found["live"]:
        return {**base, "uen": row["uen"], "name": row["name"], "status": row.get("status"), "verdict": "Not active",
                "score": 0, "checks": [chk("G1", "Found in ACRA", "pass", row["uen"]),
                                       chk("G2", "Live", "fail", f"status: {row.get('status') or 'unknown'}")]}
    ev = merge_evidence(evidence) if evidence else None
    checks = [chk("G1", "Found in ACRA", "pass", f"{row['uen']} by {found['how']}"),
              chk("G2", "Live", "pass", row["status"])] + evaluate(root, con, row, cfg, ev)
    v, score, reasons = verdict(checks, web_checked(ev), cfg)
    home = any(c["id"] == "P3" and c["result"] == "info" for c in checks)
    address = (f"Home-based (HDB residential), postal sector {row['postal'][:2]}" if home else
               " ".join(x for x in (row.get("block"), row.get("street"), f"#{row['level']}-{row['unit']}"
                                    if row.get("level") or row.get("unit") else "", row.get("building"),
                                    f"Singapore {row['postal']}" if row.get("postal") else "") if x))
    return {**base, "uen": row["uen"], "name": row["name"], "status": row["status"],
            "entity_type": row["entity_type"], "registered": row["reg_date"], "ssic": f"{row['ssic']} {row['ssic_desc']}",
            "address": address, "verdict": v, "score": score, "reasons": reasons, "checks": checks,
            "size": size_of(root, row["uen"], ev or {}), "evidence": ev or {}}


def size_of(root: Path, uen: str, ev: dict) -> dict:
    """Headcount, revenue and sites with their sources, for the report and the console. Never from ACRA."""
    crm_n, crm_src = crm_employees(root, uen)
    hc = headcount_items(ev, crm_n, crm_src)
    rev = sorted(ev.get("revenue") or [], key=lambda r: (bool(r.get("estimate")), -int(r.get("year") or 0)))
    st = sites_summary(ev)
    return {"headcount": [{**h, "text": _hc_text(h)} for h in hc],
            "revenue": [{**r, "text": revenue_text(r)} for r in rev],
            "sites": {"count": st["count"], "multi": st["multi"], "text": st["text"], "items": ev.get("sites") or []}
            if st else {}}


def _dataset(con) -> str:
    m = dict(con.execute("SELECT key, value FROM meta").fetchall())
    return f"ACRA data updated {m.get('acra_updated') or '?'}, index built {m.get('built', '?')}"


# ----------------------------------------------------------------------------
# Reports
# ----------------------------------------------------------------------------
def report_md(res: dict, user: str) -> tuple[dict, str]:
    """The audit record kept in git. The full result is data in the sibling .json; the console draws it
    as an A2UI surface and plain chat as markdown written by the agent (ADR-0009)."""
    meta = {"type": "company_check", "uen": res.get("uen", ""), "name": res.get("name", ""),
            "verdict": res["verdict"], "score": res["score"], "checked": res["checked"], "by": user,
            "dataset": res["dataset"]}
    lines = [f"# {res.get('name') or res['query']} · {res['verdict']} ({res['score']}/100)", ""]
    if res.get("uen"):
        lines += [f"UEN {res['uen']} · {res.get('entity_type', '')} · {res.get('status', '')} · "
                  f"registered {res.get('registered', '')}", ""]
    lines += ["## Checks", ""]
    lines += [f"- {c['id']} {c['check']}: {c['result']} ({c['source']})" for c in res["checks"]]
    size = res.get("size") or {}
    if any(size.values()):
        lines += ["", "## Size (web, vendor or CRM; never ACRA)", ""]
        lines += [f"- Headcount: {h['text']}" + (f" · {h['snapshot']}" if h.get("snapshot") else "")
                  for h in size.get("headcount") or []]
        lines += [f"- Revenue: {r['text']}" + (f" · {r['snapshot']}" if r.get("snapshot") else "")
                  for r in size.get("revenue") or []]
        if size.get("sites"):
            lines += [f"- Sites / outlets: {size['sites']['text']}"]
    lines += ["", "## Sources", "", rd.LICENCE.format(what="ACRA, BCA, GeBIZ and HDB datasets", date=res["checked"]),
              "Details, vendor estimates and reasons: the sibling .json. Web evidence: company-check/evidence/."]
    return meta, "\n".join(lines) + "\n"


def save(root: Path, res: dict, user: str) -> Path:
    folder = root / "company-check" / "reports"
    stem = f"{res['checked']}-{res.get('uen') or mc.slugify(res['query'])}"
    md = folder / f"{stem}.md"
    folder.mkdir(parents=True, exist_ok=True)
    mc.write_page(md, *report_md(res, user))
    mc.write_text(folder / f"{stem}.json", json.dumps(res, indent=2, ensure_ascii=False) + "\n")
    mc.append_log("check", user, f"company-check/{res.get('uen') or stem}", f"{res['verdict']} ({res['score']}/100)", root)
    return md


def batch_queries(root: Path, args) -> list[tuple[str, str]]:
    out = []
    if args.file:
        seen = set()
        for r in mc.read_csv(Path(args.file)):
            q = mc.norm(r.get("uen") or r.get("UEN") or r.get("name") or r.get("company") or r.get("Company"))
            if q and q.upper() not in seen:
                seen.add(q.upper())
                out.append((q, q))
        return out
    user = mc.current_user(root) or {}
    for page in mc.iter_pages("account", root):
        m = page.meta or {}
        if mc.norm(m.get("market")) != "SG":
            continue
        owner = mc.norm(m.get("owner"))
        if (args.owner and owner != (user.get("id") if args.owner == "me" else args.owner)) or (args.pool and owner):
            continue
        q = re.sub(r"\s+", "", mc.norm(m.get("reg_id"))).upper() if mc.norm(m.get("reg_type")) == "uen" else ""
        out.append((page.id, q or mc.norm(m.get("name"))))
    return out


def latest_report(root: Path, uen: str) -> dict | None:
    """The newest saved check for a UEN (with its merged web evidence), or None."""
    files = sorted((root / "company-check" / "reports").glob(f"*-{uen}.json")) if uen else []
    if not files:
        return None
    try:
        return json.loads(mc.read_text(files[-1])) | {"report_file": mc.rel_posix(files[-1].with_suffix(".md"), root)}
    except ValueError:
        return None


TABLE_FIELDS = ("input", "uen", "name", "status", "verdict", "score", "evidence_level", "checked",
                "employees", "employees_source", "employees_estimate", "revenue", "revenue_source", "revenue_estimate",
                "sites_count", "multi_site", "sites_source", "website", "email", "email_check", "email_mailbox",
                "email_shared", "gebiz", "bca", "adverse", "issues", "report")
UNRESOLVED = ("Not found", "Ambiguous", "Not active")


def table_row(root: Path, label: str, res: dict) -> dict:
    """One flat row for the bulk table. Blank = unknown; size values always carry their source."""
    by = {c["id"]: c for c in res.get("checks", [])}
    ev = res.get("evidence") or {}
    size = res.get("size") or (size_of(root, res["uen"], ev) if res.get("uen") else {})
    hc = (size.get("headcount") or [None])[0]
    rev = (size.get("revenue") or [None])[0]
    st = size.get("sites") or {}

    def num(h):
        lo, hi = _int(h.get("min")), _int(h.get("max"))
        return "" if lo is None and hi is None else (f"{lo}-{hi}" if lo is not None and hi is not None and lo != hi
                                                     else f"{lo}+" if hi is None else str(lo if lo is not None else hi))

    def detail(cid, ok=("pass",)):
        c = by.get(cid)
        return c["detail"] if c and c["result"] in ok else ""
    srcs = sorted({str(s.get("source") or "web") for s in st.get("items") or []})
    return {
        "input": label, "uen": res.get("uen", ""), "name": res.get("name", ""), "status": res.get("status", ""),
        "verdict": res["verdict"], "score": res["score"],
        "evidence_level": "web" if web_checked(ev) else ("data" if ev else "registry"),
        "checked": res.get("checked", ""),
        "employees": num(hc) if hc else "", "employees_source": (hc or {}).get("source") or (hc or {}).get("kind", ""),
        "employees_estimate": ("yes" if hc.get("estimate") else "no") if hc else "",
        "revenue": revenue_text(rev).rsplit(" (", 1)[0] if rev else "", "revenue_source": (rev or {}).get("source", ""),
        "revenue_estimate": ("yes" if rev.get("estimate") else "no") if rev else "",
        "sites_count": st.get("count", ""), "multi_site": ("yes" if st.get("multi") else "no") if st else "",
        "sites_source": ", ".join(srcs),
        "website": (ev.get("website") or {}).get("url", ""),
        "email": ((by.get("D1") or {}).get("email") or (by.get("D1") or {}).get("detail", "").split(": ", 1)[0])
        if ev.get("emails") else "",
        "email_check": (by.get("D1") or {}).get("result", "") if ev.get("emails") else "",
        "email_mailbox": (by.get("D1") or {}).get("mailbox", "not checked") if ev.get("emails") else "",
        "email_shared": "",
        "gebiz": detail("A2"), "bca": detail("A1"),
        "adverse": detail("R1", ("warn", "fail")),
        "issues": "; ".join(res.get("reasons", [])[:3]), "report": res.get("report_file") or res.get("report", ""),
    }


def _yes(v) -> bool:
    return str(v).strip().lower() in ("true", "1", "yes", "y")


def extra_evidence(x: dict, src: str) -> dict:
    """Evidence from a bulk data extract (MyCareersFuture + web presence). Only values that exist."""
    snap = x.get("mcf_snapshot_date") or "?"
    ev: dict = {}
    n = _int(int(float(x["mcf_employee_count_declared"]))) if (x.get("mcf_employee_count_declared") or "").strip() else None
    jobs = int(float(x["mcf_jobs"])) if (x.get("mcf_jobs") or "").strip() else 0
    hc = []
    if n is not None:
        hc.append({"kind": "stated", "min": n, "max": n, "detail": f"{n} employees declared on MyCareersFuture ({snap})",
                   "source": "MyCareersFuture (employer-declared)", "date": snap, "snapshot": src})
    if jobs > 0:
        hc.append({"kind": "job_postings", "min": jobs, "max": None,
                   "detail": f"{jobs} live job posting(s) on MyCareersFuture ({snap})",
                   "source": "MyCareersFuture job postings", "date": snap, "snapshot": src})
    if hc:
        ev["headcount"] = hc
    new30 = int(float(x["mcf_jobs_new_30d"])) if (x.get("mcf_jobs_new_30d") or "").strip() else 0
    if new30 > 0:
        ev["activity"] = [{"date": snap, "what": f"{new30} new job posting(s) in the 30 days to {snap} (MyCareersFuture)",
                           "snapshot": src}]
    mails = [m for m in re.split(r"[;,\s]+", (x.get("email") or x.get("web_email") or "").strip()) if "@" in m]
    if mails:
        ev["emails"] = mails
    dom = (x.get("web_domain") or "").strip()
    if dom:
        ev["website"] = {"url": f"https://{dom}", "snapshot": src}
        if _yes(x.get("web_uen_verified")):
            ev["website"]["shows_uen"] = True
    return ev


def read_extra(path: str | None) -> tuple[dict, list[str], list[dict]]:
    """Bulk extract CSV keyed by UEN, its extra columns, and its sources (sibling .sources.json)."""
    if not path:
        return {}, [], []
    p = Path(path)
    rows = mc.read_csv(p)
    cols = [c for c in (rows[0].keys() if rows else []) if c.lower() != "uen"]
    src = p.with_name(p.stem + ".sources.json")
    sources = json.loads(mc.read_text(src)) if src.is_file() else [{"source": "extra data", "path": str(path)}]
    return {mc.norm(r.get("uen") or r.get("UEN")).upper(): r for r in rows}, cols, sources


def batch_rows(root: Path, con, cfg: dict, args) -> list[dict]:
    rows, seen = [], set()
    cfg = {**cfg, "_mailbox": bool(getattr(args, "mailbox", False))}  # batches skip SMTP unless --mailbox
    cutoff = (mc.today() - dt.timedelta(days=int(args.max_age))).isoformat()
    extra, cols, _ = read_extra(getattr(args, "extra", None))
    try:
        src = mc.rel_posix(Path(args.extra).resolve(), root) if extra else ""
    except ValueError:
        src = str(args.extra) if extra else ""
    for label, q in batch_queries(root, args):
        uen = q.upper() if UEN_RE.fullmatch(q.upper()) else (lookup(con, q, cfg).get("match") or {}).get("uen", "")
        saved = latest_report(root, uen) if uen else None
        x = extra.get(uen) or {}
        xe = extra_evidence(x, src) if x else {}
        if saved and str(saved.get("checked", "")) >= cutoff:
            res = saved
            if xe:  # add the bulk data on top of the saved evidence; keep the saved check's date and report
                res = run_check(root, con, cfg, q, [saved.get("evidence") or {}, xe]) | {
                    k: saved[k] for k in ("checked", "report_file") if k in saved}
        else:
            res = run_check(root, con, cfg, q, [xe] if xe else None)
        if res.get("uen") and res["uen"] in seen:
            continue
        seen.add(res.get("uen") or label)
        rows.append({**table_row(root, label, res), **{c: x.get(c, "") for c in cols}})
    # D1 shared-address rule: the same email on many companies is a vendor/directory artefact, not their own
    ecfg = emc.config(root)
    counts = emc.shared_counts([r.get("email", "") for r in rows])
    for r in rows:
        n = counts.get((r.get("email") or "").strip().lower(), 0)
        if n:
            r["email_shared"] = n
            dom = (r.get("email") or "").rsplit("@", 1)[-1]
            if n >= ecfg["shared_fail"] and not emc.group_match(dom, r.get("name", "")):
                r["email_check"] = "fail"
                r["issues"] = "; ".join(x for x in (f"Business email: same address on {n} companies", r.get("issues"))
                                        if x)
    return rows


def web_queue(rows: list[dict], limit: int = 0, by: str = "caution") -> list[dict]:
    """Live companies with no fresh web check. by=caution: Caution first, then Registry OK, then the rest;
    by=score: highest score first, older companies first on a tie."""
    order = {"Caution": 0, "Registry OK - needs web check": 1}
    q = [r for r in rows if r["uen"] and r["verdict"] not in UNRESOLVED and r["evidence_level"] != "web"]
    if by == "score":
        q.sort(key=lambda r: (-int(r["score"] or 0), r.get("acra_registration_incorporation_date") or "9999", r["uen"]))
    else:
        q.sort(key=lambda r: (order.get(r["verdict"], 2), -int(r["score"] or 0), r["uen"]))
    return [{"uen": r["uen"], "name": r["name"], "verdict": r["verdict"], "score": r["score"]}
            for r in (q[:limit] if limit else q)]


def write_xlsx(path: Path, fields: tuple | list, rows: list[dict], sheet: str = "Companies",
               more: list[tuple[str, list, list[dict]]] | None = None) -> None:
    """A minimal Excel workbook (stdlib only): bold frozen header, autofilter, numbers as numbers.
    `more` adds further sheets as (name, fields, rows)."""
    sheets = [(sheet, list(fields), rows)] + list(more or [])
    xml_sheets = [_sheet_xml(f, r) for _, f, r in sheets]
    _write_workbook(path, [(n, f, r) for n, f, r in sheets], xml_sheets)


def _xl_col(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def _sheet_xml(fields: list, rows: list[dict]) -> str:
    from xml.sax.saxutils import escape

    def cell(ref: str, v, style: int = 0) -> str:
        st = f' s="{style}"' if style else ""
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            return f'<c r="{ref}"{st}><v>{v}</v></c>'
        text = escape(re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", str(v if v is not None else "")))
        return f'<c r="{ref}"{st} t="inlineStr"><is><t xml:space="preserve">{text}</t></is></c>'
    last = _xl_col(len(fields) - 1)
    data = ['<row r="1">' + "".join(cell(f"{_xl_col(i)}1", f, 1) for i, f in enumerate(fields)) + "</row>"]
    for n, r in enumerate(rows, start=2):
        data.append(f'<row r="{n}">' + "".join(cell(f"{_xl_col(i)}{n}", r.get(f, "")) for i, f in enumerate(fields))
                    + "</row>")
    widths = "".join(f'<col min="{i + 1}" max="{i + 1}" width="'
                     f'{min(60, max(10, len(f) + 2, *(min(60, len(str(r.get(f, "")))) for r in rows[:200])))}" '
                     'customWidth="1"/>' for i, f in enumerate(fields))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" state="frozen"/>'
            '</sheetView></sheetViews>'
            f'<cols>{widths}</cols><sheetData>{"".join(data)}</sheetData>'
            f'<autoFilter ref="A1:{last}{len(rows) + 1}"/></worksheet>')


def _write_workbook(path: Path, sheets: list[tuple[str, list, list[dict]]], xml_sheets: list[str]) -> None:
    import zipfile
    from xml.sax.saxutils import escape
    ns = "http://schemas.openxmlformats.org"
    head = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
    ct = "".join(f'<Override PartName="/xl/worksheets/sheet{i + 1}.xml" ContentType="application/vnd.openxmlformats-'
                 'officedocument.spreadsheetml.worksheet+xml"/>' for i in range(len(sheets)))
    names = [escape(n[:31]) for n, _, _ in sheets]
    wb_sheets = "".join(f'<sheet name="{n}" sheetId="{i + 1}" r:id="rId{i + 1}"/>' for i, n in enumerate(names))
    filters = "".join(f'<definedName name="_xlnm._FilterDatabase" localSheetId="{i}" hidden="1">\'{names[i]}\'!$A$1:$'
                      f'{_xl_col(len(f) - 1)}${len(r) + 1}</definedName>' for i, (_, f, r) in enumerate(sheets))
    rels = "".join(f'<Relationship Id="rId{i + 1}" Type="{ns}/officeDocument/2006/relationships/worksheet" '
                   f'Target="worksheets/sheet{i + 1}.xml"/>' for i in range(len(sheets)))
    parts = {
        "[Content_Types].xml": f'{head}<Types xmlns="{ns}/package/2006/content-types"><Default Extension="rels" '
                               'ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default '
                               'Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" '
                               'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
                               f'{ct}<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-'
                               'officedocument.spreadsheetml.styles+xml"/></Types>',
        "_rels/.rels": f'{head}<Relationships xmlns="{ns}/package/2006/relationships"><Relationship Id="rId1" '
                       f'Type="{ns}/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                       '</Relationships>',
        "xl/workbook.xml": f'{head}<workbook xmlns="{ns}/spreadsheetml/2006/main" xmlns:r="{ns}/officeDocument/2006/'
                           f'relationships"><sheets>{wb_sheets}</sheets><definedNames>{filters}</definedNames></workbook>',
        "xl/_rels/workbook.xml.rels": f'{head}<Relationships xmlns="{ns}/package/2006/relationships">{rels}'
                                      f'<Relationship Id="rId{len(sheets) + 1}" Type="{ns}/officeDocument/2006/'
                                      'relationships/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": f'{head}<styleSheet xmlns="{ns}/spreadsheetml/2006/main"><fonts count="2"><font><sz val="11"/>'
                         '<name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font></fonts>'
                         '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill '
                         'patternType="gray125"/></fill></fills><borders count="1"><border/></borders><cellStyleXfs '
                         'count="1"><xf/></cellStyleXfs><cellXfs count="2"><xf/><xf fontId="1" applyFont="1"/>'
                         '</cellXfs></styleSheet>',
    }
    for i, x in enumerate(xml_sheets):
        parts[f"xl/worksheets/sheet{i + 1}.xml"] = x
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)


LEAD_FIELDS = ("name", "reg_id", "reg_type", "market", "industry", "city", "employees", "domain", "ssic",
               "ssic_desc", "registered", "annual_return", "officers", "rank", "why", "source")


def existing_keys(root: Path) -> tuple[set[str], set[str]]:
    uens, names = set(), set()
    for page in mc.iter_pages("account", root):
        m = page.meta or {}
        uens.add(re.sub(r"\s+", "", mc.norm(m.get("reg_id"))).upper())
        names.add(norm_name(mc.norm(m.get("name"))))
    return uens - {""}, names - {""}


def find_leads(root: Path, con, cfg: dict, industries: list[str], limit: int) -> list[dict]:
    """Live ACRA companies in the SG ICP industries that pass the registry rules (no vendor needed)."""
    f, lc = cfg.get("filters") or {}, cfg.get("leads") or {}
    fit = (mc.load_icp(root)["fit"].get("SG") or {})
    prefixes = fit.get("ssic_prefixes") or {}
    inds = industries or [str(i) for i in mc.as_list(fit.get("industries"))]
    pmap = {str(p): ind for ind in inds for p in mc.as_list(prefixes.get(ind))}
    if not pmap:
        raise SystemExit("no SSIC prefixes for those industries in knowledge/icp.md (SG ssic_prefixes)")
    today = mc.today()
    ar_cut = (today - dt.timedelta(days=int(30.44 * float(f.get("annual_return_months", 13))))).isoformat()
    age_cut = (today - dt.timedelta(days=int(30.44 * float(lc.get("min_age_months", 12))))).isoformat()
    types = [str(t) for t in mc.as_list(lc.get("entity_types"))] or ["Local Company"]
    shared = int(f.get("shared_address_warn", 20))
    shell = [str(x) for x in mc.as_list(f.get("shell_ssic_prefixes"))] if lc.get("exclude_shell", True) else []
    uens, names = existing_keys(root)
    where = " OR ".join("l.ssic LIKE ?" for _ in pmap)
    sql = (f"SELECT l.*, COALESCE(a.n, 0) AS same_addr FROM live l LEFT JOIN address_counts a ON a.key = "
           f"(l.postal || '|' || UPPER(LTRIM(l.level, '0')) || '|' || UPPER(LTRIM(l.unit, '0'))) "
           f"WHERE ({where}) AND l.entity_type IN ({','.join('?' * len(types))}) AND l.ar_date >= ? "
           f"AND l.reg_date <= ? AND l.postal != ''")
    rows = con.execute(sql, [p + "%" for p in pmap] + types + [ar_cut, age_cut]).fetchall()
    out = []
    for r in rows:
        r = dict(r)
        if r["uen"] in uens or r["name_norm"] in names or r["same_addr"] >= shared:
            continue
        if any(r["ssic"].startswith(x) for x in shell):
            continue
        if r.get("block") and r.get("street"):
            h = con.execute("SELECT residential, commercial FROM hdb WHERE key = ?",
                            (rd.norm_block(r["block"]) + "|" + rd.norm_street(r["street"]),)).fetchone()
            if h and h["residential"].startswith("Y") and not h["commercial"].startswith("Y"):
                continue  # home-based: not a fit and never listed (rule 8)
        ind = next(v for k, v in sorted(pmap.items(), key=lambda x: -len(x[0])) if r["ssic"].startswith(k))
        gebiz = con.execute("SELECT COUNT(*) FROM gebiz WHERE name_norm = ?", (r["name_norm"],)).fetchone()[0]
        bca = con.execute("SELECT COUNT(*) FROM bca WHERE uen = ?", (r["uen"],)).fetchone()[0]
        years = months_between(mc.to_date(r["reg_date"]), today) / 12
        rank = round(min(years, 10) * 2 + min(r["officers"] or 0, 5) * 3 + (5 if r["auditors"] else 0)
                     + (8 if gebiz else 0) + (5 if bca else 0), 1)
        why = [f"{years:.0f} yrs", f"AR {r['ar_date']}", f"{r['officers']} officers"]
        why += ["audited"] if r["auditors"] else []
        why += ["GeBIZ supplier"] if gebiz else []
        why += ["BCA contractor"] if bca else []
        out.append({"name": r["name"], "reg_id": r["uen"], "reg_type": "uen", "market": "SG", "industry": ind,
                    "city": "Singapore", "employees": "", "domain": "", "ssic": r["ssic"], "ssic_desc": r["ssic_desc"],
                    "registered": r["reg_date"], "annual_return": r["ar_date"], "officers": r["officers"],
                    "rank": rank, "why": "; ".join(why), "source": "acra-leads"})
    out.sort(key=lambda x: (-x["rank"], x["name"]))
    return out[:limit]


def write_leads(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=[*LEAD_FIELDS, *[k for k in (rows[0] if rows else {}) if k not in LEAD_FIELDS]])
        w.writeheader()
        w.writerows(rows)


def band(value) -> tuple[int | None, int | None]:
    """'11-50' -> (11, 50); '200+' -> (200, None); 42 -> (42, 42)."""
    if isinstance(value, int):
        return value, value
    nums = [int(x) for x in re.findall(r"\d+", str(value or "").replace(",", ""))]
    if not nums:
        return None, None
    return (nums[0], None) if "+" in str(value) and len(nums) == 1 else (nums[0], nums[-1])


def enrich_leads(root: Path, csv_path: Path, vendor_json: Path) -> dict:
    """Merge vendor results {uen: {employees, domain, vendor}} into a leads CSV; flag the ICP size band."""
    data = json.loads(vendor_json.read_text(encoding="utf-8"))
    items = data if isinstance(data, dict) else {str(x.get("uen")): x for x in data}
    lo_icp, hi_icp = (mc.as_list((mc.load_icp(root)["fit"].get("SG") or {}).get("employees")) + [None, None])[:2]
    rows = mc.read_csv(csv_path)
    n = 0
    for r in rows:
        v = items.get(r.get("reg_id", ""))
        if not v:
            continue
        n += 1
        r["employees"] = str(v.get("employees", r.get("employees", "")))
        r["domain"] = v.get("domain") or r.get("domain", "")
        r["vendor"] = v.get("vendor", "")
        a, b = band(v.get("employees"))
        fits = a is not None and (hi_icp is None or a <= int(hi_icp)) and (b is None or lo_icp is None or b >= int(lo_icp))
        r["icp_size"] = "yes" if fits else ("unknown" if a is None else "no")
    write_leads(csv_path, rows)
    return {"rows": len(rows), "enriched": n, "in_band": sum(1 for r in rows if r.get("icp_size") == "yes")}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check whether a Singapore company is legitimate: ACRA, BCA, GeBIZ, "
                                             "HDB open data plus web evidence.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="one company by UEN or name")
    c.add_argument("query")
    c.add_argument("--evidence", action="append", default=[], help="verifier JSON (repeatable)")
    c.add_argument("--email", action="append", default=[], help="business email to check as D1 (repeatable)")
    c.add_argument("--save", action="store_true", help="write company-check/reports/<date>-<uen>.md/.json")
    c.add_argument("--json", action="store_true", help="print JSON (the default for check)")
    b = sub.add_parser("batch", help="registry checks for many companies")
    g = b.add_mutually_exclusive_group(required=True)
    g.add_argument("--owner", help="'me' or a rep id: that book's SG accounts")
    g.add_argument("--pool", action="store_true", help="unowned SG accounts")
    g.add_argument("--file", help="CSV with a uen or name column")
    b.add_argument("--save", action="store_true", help="write company-check/reports/batch-<date>.csv, .xlsx and .json")
    b.add_argument("--json", action="store_true")
    b.add_argument("--max-age", type=int, default=90, help="reuse a saved check (with web evidence) this many days")
    b.add_argument("--extra", help="bulk data extract CSV by UEN (scripts/universe_extract.py): acra_* columns, "
                                   "MyCareersFuture and web-presence values")
    b.add_argument("--order", choices=("caution", "score"), default="caution", help="--queue order")
    b.add_argument("--mailbox", action="store_true", help="D1: also ask each mail server whether the mailbox exists "
                                                         "(off in batches: many lookups can get your IP blocklisted)")
    b.add_argument("--queue", type=int, nargs="?", const=0, default=None,
                   help="print the companies that still need a web check (optionally the first N), as JSON")
    ld = sub.add_parser("leads", help="live ACRA companies that fit the SG ICP and pass the registry rules")
    ld.add_argument("--industries", default="", help="ontology industries, comma-separated (default: icp.md SG)")
    ld.add_argument("--limit", type=int, default=0)
    ld.add_argument("--save", action="store_true", help="write company-check/leads/<date>-acra-leads.csv")
    ld.add_argument("--json", action="store_true")
    en = sub.add_parser("enrich-leads", help="merge vendor headcount/domain into a leads CSV")
    en.add_argument("csv")
    en.add_argument("vendor_json")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    if mc.yaml is None:
        print(mc.YAML_MISSING)
        return 1
    root = mc.repo_root()
    cfg = rd.config(root)
    con = connect(root)
    user = (mc.current_user(root) or {}).get("id", "unknown")
    if args.cmd == "enrich-leads":
        print(json.dumps(enrich_leads(root, Path(args.csv), Path(args.vendor_json))))
        return 0
    if args.cmd == "leads":
        lim = args.limit or int((cfg.get("leads") or {}).get("default_limit", 100))
        rows = find_leads(root, con, cfg, [i.strip() for i in args.industries.split(",") if i.strip()], lim)
        if args.save:
            p = root / "company-check" / "leads" / f"{mc.today().isoformat()}-acra-leads.csv"
            write_leads(p, rows)
            mc.append_log("check", user, "company-check/leads", f"{len(rows)} ACRA leads", root)
            print(f"saved {mc.rel_posix(p, root)}")
        if args.json:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        else:
            for r in rows:
                print(f"{r['rank']:>5}  {r['reg_id']:12} {r['industry']:22} {r['name']}  ({r['why']})")
            print(f"{len(rows)} lead(s)")
        return 0
    if args.cmd == "check":
        ev_in = list(args.evidence) + ([{"emails": args.email}] if args.email else [])
        res = run_check(root, con, cfg, args.query, ev_in or None)
        if args.save and res.get("uen"):
            res["report"] = mc.rel_posix(save(root, res, user), root)
        print(json.dumps(res, indent=2, ensure_ascii=False))
        return 0 if res.get("uen") else 1
    rows = batch_rows(root, con, cfg, args)
    if args.queue is not None:
        print(json.dumps(web_queue(rows, args.queue, args.order), indent=2, ensure_ascii=False))
        return 0
    if args.save:
        p = root / "company-check" / "reports" / f"batch-{mc.today().isoformat()}.csv"
        p.parent.mkdir(parents=True, exist_ok=True)
        _, xcols, xsources = read_extra(args.extra)
        fields = list(TABLE_FIELDS) + xcols
        sources = ([{"source": "ACRA, BCA, GeBIZ, HDB open data (local registry index)", "as_of": _dataset(con),
                     "path": "company-check/data/ (local, git-ignored)",
                     "licence": "Singapore Open Data Licence v1.0"}] + xsources
                   + [{"source": "Web verifiers (rows with evidence_level = web)", "as_of": "see the 'checked' column",
                       "path": "company-check/evidence/<uen>/ and company-check/reports/<date>-<uen>.md",
                       "licence": "public web pages; 60-word summaries only"}])
        with open(p, "w", encoding="utf-8", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=fields)
            w.writeheader()
            w.writerows(rows)
        mc.write_text(p.with_suffix(".json"), json.dumps({"type": "company_check_batch", "checked": mc.today().isoformat(),
                                                          "fields": fields, "sources": sources, "rows": rows},
                                                         indent=2, ensure_ascii=False) + "\n")
        write_xlsx(p.with_suffix(".xlsx"), fields, rows,
                   more=[("Sources", ["source", "as_of", "path", "licence"], sources)])
        mc.append_log("check", user, "company-check/batch", f"{len(rows)} companies", root)
    if args.json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
    else:
        for r in rows:
            size = " · ".join(x for x in (r["employees"] and f"{r['employees']} staff", r["revenue"],
                                          r["sites_count"] != "" and f"{r['sites_count']} site(s)") if x)
            print(f"{r['verdict']:32} {r['score']:>3}  {r['uen']:12} {(r['name'] or r['input'])[:40]:40} "
                  f"{r['evidence_level']:8} {size}")
        counts: dict[str, int] = {}
        for r in rows:
            counts[r["verdict"]] = counts.get(r["verdict"], 0) + 1
        print(f"{len(rows)} companies: " + ", ".join(f"{k} {v}" for k, v in sorted(counts.items()))
              + f"; web-checked {sum(r['evidence_level'] == 'web' for r in rows)}")
        if args.save:
            print(f"saved {mc.rel_posix(p, root)} (+ .xlsx, .json)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
