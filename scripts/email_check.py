"""Is this business email address legitimate? Check D1 of /company-check. Nothing is ever sent.

    python3 scripts/email_check.py check sales@brightpath.com.sg [--name "Brightpath Logistics"] [--website URL]
    python3 scripts/email_check.py check sales@brightpath.com.sg --uen 202012345K      (name + website from ACRA/evidence)

Checks, all passive (DNS and RDAP lookups only):
  syntax      the address is well formed (email-validator if installed, else a strict pattern)
  mx          the domain has mail servers (MX, or an A record as the fallback); none = fail
  disposable  the domain is a throwaway-inbox service (knowledge/disposable_email_domains.txt) = fail
  free_mail   gmail, yahoo, outlook ... (knowledge/company_check.yaml `email.free_mail`) = warn for a company
  match       the domain matches the company's website or legal name; no match = warn
  age         domain registration date from RDAP; younger than `email.min_domain_age_days` = warn
  auth        SPF and DMARC records; neither = warn
Never probes a mailbox over SMTP: unreliable on Gmail / Microsoft 365 and catch-all domains, port 25 is
usually blocked, and probing can get the sender's IP blocklisted.

Result: pass | warn | fail | unknown, with a short detail. Lookups are cached for `email.cache_days` in
company-check/data/email_cache.json (git-ignored). DNS uses dnspython if installed, else `dig`.
Tests: env MAMA_DNS_FIXTURE=<json> answers every lookup from a file; MAMA_EMAIL_OFFLINE=1 skips the network.
"""
from __future__ import annotations

import argparse
import datetime as dt
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mama_common as mc  # noqa: E402

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+)$")
TWO_LEVEL = {"com.sg", "edu.sg", "gov.sg", "org.sg", "net.sg", "per.sg", "com.my", "net.my", "org.my", "edu.my",
             "gov.my", "co.in", "net.in", "org.in", "firm.in", "gen.in", "ind.in", "co.uk", "org.uk", "com.au",
             "net.au", "org.au", "com.hk", "com.cn", "co.id", "co.th", "com.ph", "com.vn", "co.jp", "co.nz", "com.tw"}
FREE_MAIL_DEFAULT = ["gmail.com", "googlemail.com", "yahoo.com", "yahoo.com.sg", "ymail.com", "hotmail.com",
                     "hotmail.sg", "outlook.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com",
                     "gmx.com", "mail.com", "proton.me", "protonmail.com", "zoho.com", "qq.com", "163.com",
                     "126.com", "singnet.com.sg", "pacific.net.sg", "starhub.net.sg", "rediffmail.com"]
STOP = {"pte", "ltd", "limited", "private", "llp", "sdn", "bhd", "pvt", "the", "and", "co", "company", "group",
        "holdings", "singapore", "sg", "services", "service", "enterprise", "enterprises", "trading", "international"}
RESULT_RANK = {"pass": 0, "unknown": 1, "warn": 2, "fail": 3}


# ----------------------------------------------------------------------------
# Config, lists, cache
# ----------------------------------------------------------------------------
def config(root: Path) -> dict:
    p = root / "knowledge" / "company_check.yaml"
    data = (mc.yaml.safe_load(mc.read_text(p)) if mc.yaml and p.is_file() else {}) or {}
    e = data.get("email") or {}
    return {"free_mail": [d.lower() for d in (e.get("free_mail") or FREE_MAIL_DEFAULT)],
            "min_domain_age_days": int(e.get("min_domain_age_days", 180)),
            "cache_days": int(e.get("cache_days", 30)),
            "rdap_url": e.get("rdap_url", "https://rdap.org/domain/{domain}"),
            "timeout": float(e.get("timeout_seconds", 8))}


_DISPOSABLE: set[str] | None = None


def disposable(root: Path) -> set[str]:
    global _DISPOSABLE
    if _DISPOSABLE is None:
        p = root / "knowledge" / "disposable_email_domains.txt"
        _DISPOSABLE = {ln.strip().lower() for ln in (mc.read_text(p).splitlines() if p.is_file() else [])
                       if ln.strip() and not ln.startswith("#")}
    return _DISPOSABLE


def registrable(domain: str) -> str:
    parts = domain.lower().strip(".").split(".")
    n = 3 if len(parts) >= 3 and ".".join(parts[-2:]) in TWO_LEVEL else 2
    return ".".join(parts[-n:])


def _cache_path(root: Path) -> Path:
    return root / "company-check" / "data" / "email_cache.json"


def _load_cache(root: Path) -> dict:
    p = _cache_path(root)
    try:
        return json.loads(mc.read_text(p)) if p.is_file() else {}
    except (ValueError, OSError):
        return {}


def _save_cache(root: Path, cache: dict) -> None:
    p = _cache_path(root)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        mc.write_text(p, json.dumps(cache, indent=1, sort_keys=True) + "\n")
    except OSError:
        pass


# ----------------------------------------------------------------------------
# Lookups (fixture -> cache -> network)
# ----------------------------------------------------------------------------
def _dns(name: str, rtype: str, timeout: float) -> tuple[str, list[str]]:
    """(status, records): status is ok | nxdomain | error. Records are text (MX = host names)."""
    try:
        import dns.resolver  # type: ignore
        res = dns.resolver.Resolver()
        res.lifetime = timeout
        try:
            ans = res.resolve(name, rtype)
        except dns.resolver.NXDOMAIN:
            return "nxdomain", []
        except (dns.resolver.NoAnswer, dns.resolver.NoNameservers):
            return "ok", []
        if rtype == "MX":
            return "ok", [str(r.exchange).rstrip(".") for r in ans]
        if rtype == "TXT":
            return "ok", ["".join(s.decode("utf-8", "replace") for s in r.strings) for r in ans]
        return "ok", [r.to_text() for r in ans]
    except ImportError:
        pass
    except Exception:  # noqa: BLE001 - timeouts and resolver errors: unknown, never a verdict
        return "error", []
    dig = shutil.which("dig")
    if not dig:
        return "error", []
    try:
        out = subprocess.run([dig, "+noall", "+comments", "+answer", f"+time={int(timeout)}", "+tries=2",
                              rtype, name], capture_output=True, text=True, timeout=timeout * 3).stdout
    except (subprocess.SubprocessError, OSError):
        return "error", []
    m = re.search(r"status: (\w+)", out)
    if not m:
        return "error", []
    if m.group(1) == "NXDOMAIN":
        return "nxdomain", []
    if m.group(1) != "NOERROR":
        return "error", []
    recs = []
    for ln in out.splitlines():
        if ln.startswith(";") or not ln.strip():
            continue
        f = ln.split(None, 4)
        if len(f) == 5 and f[3] == rtype:
            v = f[4]
            recs.append(v.split()[-1].rstrip(".") if rtype == "MX" else
                        "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', v)) if rtype == "TXT" else v)
    return "ok", recs


def _rdap_created(domain: str, url: str, timeout: float) -> str:
    """Registration date (YYYY-MM-DD) from RDAP, or "" if the registry does not publish it."""
    try:
        req = urllib.request.Request(url.format(domain=domain),
                                     headers={"Accept": "application/rdap+json", "User-Agent": "company-check/1.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:  # noqa: S310 - fixed https RDAP endpoint
            data = json.loads(r.read().decode("utf-8", "replace"))
    except Exception:  # noqa: BLE001 - 404 (no RDAP for this TLD), timeouts: unknown
        return ""
    for e in data.get("events") or []:
        if e.get("eventAction") == "registration" and e.get("eventDate"):
            return str(e["eventDate"])[:10]
    return ""


def domain_facts(root: Path, domain: str, cfg: dict) -> dict:
    """{status, mx, has_a, spf, dmarc, created, looked_up} for a domain."""
    fx = os.environ.get("MAMA_DNS_FIXTURE", "").strip()
    if fx:
        table = json.loads(mc.read_text(Path(fx)))
        d = table.get(domain) or table.get(registrable(domain)) or {"status": "nxdomain"}
        return {"status": "ok", "mx": [], "has_a": False, "spf": False, "dmarc": False, "created": "",
                "looked_up": mc.today().isoformat(), **d}
    if os.environ.get("MAMA_EMAIL_OFFLINE", "").strip() == "1":
        return {"status": "error", "mx": [], "has_a": False, "spf": None, "dmarc": None, "created": "",
                "looked_up": ""}
    cache = _load_cache(root)
    hit = cache.get(domain)
    if hit and hit.get("status") != "error" and hit.get("looked_up", "") >= (
            mc.today() - dt.timedelta(days=cfg["cache_days"])).isoformat():
        return hit
    t = cfg["timeout"]
    status, mx = _dns(domain, "MX", t)
    has_a = False
    if status == "ok" and not mx:
        has_a = bool(_dns(domain, "A", t)[1])
    spf = dmarc = None
    created = ""
    if status == "ok":
        spf = any(r.lower().startswith("v=spf1") for r in _dns(domain, "TXT", t)[1])
        dmarc = any(r.lower().startswith("v=dmarc1") for r in _dns(f"_dmarc.{registrable(domain)}", "TXT", t)[1])
        created = _rdap_created(registrable(domain), cfg["rdap_url"], t)
    facts = {"status": status, "mx": mx[:5], "has_a": has_a, "spf": spf, "dmarc": dmarc, "created": created,
             "looked_up": mc.today().isoformat()}
    if status != "error":
        cache[domain] = facts
        _save_cache(root, cache)
    return facts


# ----------------------------------------------------------------------------
# The check
# ----------------------------------------------------------------------------
def _host(url: str) -> str:
    u = re.sub(r"^[a-z]+://", "", (url or "").strip().lower()).split("/")[0].split(":")[0]
    return u[4:] if u.startswith("www.") else u


def _words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in STOP]


def name_match(domain: str, name: str, website: str = "") -> tuple[bool, str]:
    """Does the email domain belong to this company? By website domain first, then by legal name."""
    reg = registrable(domain)
    site = _host(website)
    if site and registrable(site) == reg:
        return True, f"same domain as the website {site}"
    label = reg.split(".")[0].replace("-", "")
    words = _words(name)
    if not label or not words:
        return False, "no company name or website to compare"
    joined = "".join(words)
    initials = "".join(w[0] for w in words)
    if (len(label) >= 3 and (label in joined or joined.startswith(label) or words[0] in label)) \
            or (len(initials) >= 2 and label.startswith(initials)) \
            or difflib.SequenceMatcher(None, label, joined).ratio() >= 0.75:
        return True, f"'{label}' matches the name {name}"
    return False, f"'{reg}' does not match the website ({site or 'none'}) or the name {name}"


def check_email(root: Path, email: str, name: str = "", website: str = "") -> dict:
    """D1. Returns {email, domain, result, detail, parts{...}, facts{...}}."""
    cfg = config(root)
    email = (email or "").strip().strip("<>").removeprefix("mailto:")
    out = {"email": email, "domain": "", "result": "unknown", "detail": "", "parts": {}, "facts": {}}
    parts = out["parts"]
    m = EMAIL_RE.fullmatch(email)
    if m:
        try:
            import email_validator  # type: ignore
            email_validator.validate_email(email, check_deliverability=False)
        except ImportError:
            pass
        except Exception as e:  # noqa: BLE001 - EmailNotValidError
            m = None
            out["detail"] = f"badly formed: {e}"
    if not m:
        parts["syntax"] = "fail"
        out.update(result="fail", detail=out["detail"] or f"badly formed address: {email or '(empty)'}")
        return out
    parts["syntax"] = "pass"
    domain = m.group(1).lower()
    out["domain"] = domain
    warns, fails, notes = [], [], []
    reg = registrable(domain)
    if domain in disposable(root) or reg in disposable(root):
        parts["disposable"] = "fail"
        fails.append(f"throwaway-inbox domain ({reg})")
    else:
        parts["disposable"] = "pass"
    free = domain in cfg["free_mail"] or reg in cfg["free_mail"]
    parts["free_mail"] = "warn" if free else "pass"
    if free:
        warns.append(f"free webmail ({reg}), not a company domain")
    facts = domain_facts(root, domain, cfg)
    out["facts"] = facts
    if facts["status"] == "nxdomain":
        parts["mx"] = "fail"
        fails.append(f"domain {domain} does not exist")
    elif facts["status"] == "error":
        parts["mx"] = "unknown"
        notes.append("DNS lookup failed")
    elif facts["mx"] or facts["has_a"]:
        parts["mx"] = "pass"
        notes.append(f"mail servers {', '.join(facts['mx'][:2])}" if facts["mx"] else "no MX, A-record fallback")
    else:
        parts["mx"] = "fail"
        fails.append(f"{domain} has no mail servers (no MX or A record)")
    if not free:
        ok, why = name_match(domain, name, website)
        parts["match"] = "pass" if ok else ("unknown" if not (name or website) else "warn")
        (notes if ok else warns if parts["match"] == "warn" else notes).append(why)
        if facts["status"] == "ok":
            if facts.get("spf") or facts.get("dmarc"):
                parts["auth"] = "pass"
                notes.append("+".join(x for x, v in (("SPF", facts.get("spf")), ("DMARC", facts.get("dmarc"))) if v))
            else:
                parts["auth"] = "warn"
                warns.append("no SPF or DMARC record")
        created = mc.to_date(facts.get("created") or "")
        if created:
            days = (mc.today() - created).days
            parts["age"] = "warn" if days < cfg["min_domain_age_days"] else "pass"
            (warns if parts["age"] == "warn" else notes).append(f"domain registered {created} ({days} days ago)")
        else:
            parts["age"] = "unknown"
    out["result"] = ("fail" if fails else "warn" if warns else
                     "unknown" if parts.get("mx") == "unknown" else "pass")
    out["detail"] = f"{email}: " + "; ".join(fails + warns if fails else warns + notes)
    return out


def best(results: list[dict]) -> dict | None:
    """The single result to show when a company has several addresses: the best-supported one wins,
    so one stray gmail contact does not outweigh a working company domain."""
    return min(results, key=lambda r: RESULT_RANK.get(r["result"], 1)) if results else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a business email address without sending anything.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("email", nargs="+")
    c.add_argument("--name", default="", help="company legal name, for the domain match")
    c.add_argument("--website", default="", help="company website, for the domain match")
    c.add_argument("--uen", default="", help="take name (ACRA index) and website (latest report) from this UEN")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    root = mc.repo_root()
    name, site = args.name, args.website
    if args.uen:
        rp = sorted((root / "company-check" / "reports").glob(f"*-{args.uen.upper()}.json"))
        if rp:
            rep = json.loads(mc.read_text(rp[-1]))
            name = name or rep.get("name", "")
            site = site or ((rep.get("evidence") or {}).get("website") or {}).get("url", "")
    res = [check_email(root, e, name, site) for e in args.email]
    print(json.dumps(res if len(res) > 1 else res[0], indent=2, ensure_ascii=False))
    return 0 if all(r["result"] != "fail" for r in res) else 2


if __name__ == "__main__":
    sys.exit(main())
