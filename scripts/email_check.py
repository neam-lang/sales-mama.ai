"""Is this business email address legitimate? Check D1 of /company-check. Nothing is ever sent.

    python3 scripts/email_check.py check sales@brightpath.com.sg [--name "Brightpath Logistics"] [--website URL]
    python3 scripts/email_check.py check sales@brightpath.com.sg --uen 202012345K      (name + website from the report)
    python3 scripts/email_check.py batch --file emails.csv [--mailbox] [--sample 50] [--out results.csv]
    python3 scripts/email_check.py refresh-lists                       (manager: update the throwaway-domain list)

Result: pass or fail ("unknown" only when the DNS lookup itself failed). It fails for:
  syntax      a badly formed address (unicode letters allowed; emoji, spaces, misplaced dots are not)
  placeholder example.com, sentry.wixpress.com ... (`email.placeholder_domains`): not a real mailbox
  disposable  a throwaway-inbox domain (knowledge/disposable_email_domains.txt; `refresh-lists` updates it)
  typo        a misspelt free-mail domain (gmai.com, outlok.com)
  lookalike   a near-copy of the company's own website domain (nipp0npaint.com.sg for nipponpaint.com.sg)
  mx          a domain that does not exist, has no mail servers, or publishes a null MX
  mailbox     the domain's mail server says this mailbox does not exist (SMTP RCPT; DATA is never sent)
  shared      (batch only) the same address appears on `email.shared_fail` or more companies
Notes only: free webmail, generic (info@) vs possibly personal address, whether the domain matches the
company's website or name, domain age (RDAP, or SGNIC WHOIS for .sg), SPF/DMARC.

`mailbox` says what the mail server told us: confirmed | not found | can't verify (catch-all server, refused,
try-later, unreachable) | not checked. It runs for single checks; batches skip it unless --mailbox, because
many lookups from one IP get it rate-limited or blocklisted. Servers often refuse checks from home or office
IP ranges (Spamhaus PBL) and catch-all servers accept any name: those stay "can't verify".

Lookups are cached in company-check/data/email_cache.json (git-ignored): domains and confirmed mailboxes for
`email.cache_days`, "not found" for `email.negative_cache_days`. DNS uses dnspython if installed, else `dig`.
Tests: env MAMA_DNS_FIXTURE=<json> answers every lookup from a file; MAMA_EMAIL_OFFLINE=1 skips the network.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import difflib
import json
import os
import re
import random
import shutil
import smtplib
import socket
import string
import subprocess
import unicodedata
import time
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mama_common as mc  # noqa: E402

EMAIL_RE = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]{1,64}@([A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                      r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+)$")
ROLE = {"info", "sales", "enquiry", "enquiries", "inquiry", "contact", "admin", "office", "hello", "support", "service",
        "services", "hr", "accounts", "account", "finance", "billing", "marketing", "general", "mail", "team", "ops",
        "operations", "booking", "bookings", "reservations", "cs", "customerservice", "help", "careers", "jobs",
        "procurement", "purchasing", "orders", "order", "admin1", "corporate", "biz", "business", "trade", "export",
        "import", "logistics", "postmaster", "webmaster", "media", "pr", "ir", "legal", "compliance", "reception"}
WHOIS = {"sg": "whois.sgnic.sg", "my": "whois.mynic.my", "in": "whois.registry.in"}
TWO_LEVEL = {"com.sg", "edu.sg", "gov.sg", "org.sg", "net.sg", "per.sg", "com.my", "net.my", "org.my", "edu.my",
             "gov.my", "co.in", "net.in", "org.in", "firm.in", "gen.in", "ind.in", "co.uk", "org.uk", "com.au",
             "net.au", "org.au", "com.hk", "com.cn", "co.id", "co.th", "com.ph", "com.vn", "co.jp", "co.nz", "com.tw"}
FREE_MAIL_DEFAULT = ["gmail.com", "googlemail.com", "yahoo.com", "yahoo.com.sg", "ymail.com", "hotmail.com",
                     "hotmail.sg", "outlook.com", "live.com", "msn.com", "icloud.com", "me.com", "aol.com",
                     "gmx.com", "mail.com", "proton.me", "protonmail.com", "zoho.com", "qq.com", "163.com",
                     "126.com", "singnet.com.sg", "pacific.net.sg", "starhub.net.sg", "rediffmail.com",
                     "yandex.com", "yandex.ru", "mail.ru", "gmx.de", "gmx.net", "web.de", "tutanota.com", "tuta.io",
                     "fastmail.com", "hey.com", "sina.com", "sohu.com", "naver.com", "daum.net", "hanmail.net",
                     "yahoo.co.in", "yahoo.co.uk", "yahoo.com.my", "outlook.sg", "live.com.sg", "streamyx.com",
                     "tm.net.my", "aim.com", "inbox.com", "zohomail.com", "pm.me", "foxmail.com", "aliyun.com"]
FREE_BRANDS = {"gmail", "googlemail", "yahoo", "ymail", "hotmail", "outlook", "live", "msn", "icloud", "aol", "gmx",
               "proton", "protonmail", "zoho", "zohomail", "qq", "163", "126", "yandex", "rediffmail", "foxmail",
               "tutanota", "fastmail", "naver", "hanmail"}
STOP = {"pte", "ltd", "limited", "private", "llp", "sdn", "bhd", "pvt", "the", "and", "co", "company", "group",
        "holdings", "singapore", "sg", "services", "service", "enterprise", "enterprises", "trading", "international"}
RESULT_RANK = {"pass": 0, "unknown": 1, "fail": 3}
PLACEHOLDER_DEFAULT = ["example.com", "example.org", "example.net", "domain.com", "yourdomain.com", "email.com",
                       "test.com", "sentry.io", "sentry.wixpress.com", "sentry-next.wixpress.com", "wixpress.com",
                       "ingest.sentry.io", "localhost"]


# ----------------------------------------------------------------------------
# Config, lists, cache
# ----------------------------------------------------------------------------
def config(root: Path) -> dict:
    p = root / "knowledge" / "company_check.yaml"
    data = (mc.yaml.safe_load(mc.read_text(p)) if mc.yaml and p.is_file() else {}) or {}
    e = data.get("email") or {}
    return {"free_mail": [d.lower() for d in (e.get("free_mail") or FREE_MAIL_DEFAULT)],
            "placeholder": [d.lower() for d in (e.get("placeholder_domains") or PLACEHOLDER_DEFAULT)],
            "min_domain_age_days": int(e.get("min_domain_age_days", 180)),
            "cache_days": int(e.get("cache_days", 30)),
            "negative_cache_days": int(e.get("negative_cache_days", 7)),
            "shared_fail": int(e.get("shared_fail", 10)),
            "smtp_retry_seconds": float(e.get("smtp_retry_seconds", 20)),
            "rdap_url": e.get("rdap_url", "https://rdap.org/domain/{domain}"),
            "timeout": float(e.get("timeout_seconds", 8)),
            "mailbox": bool(e.get("mailbox_check", True)),
            "smtp_timeout": float(e.get("smtp_timeout_seconds", 12)),
            "smtp_pause": float(e.get("smtp_pause_seconds", 1.5)),
            "helo": str(e.get("smtp_helo", "mail-check.localdomain"))}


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
            return "ok", [str(r.exchange).rstrip(".") for r in sorted(ans, key=lambda r: r.preference)]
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
            recs.append(v if rtype == "MX" else
                        "".join(re.findall(r'"((?:[^"\\]|\\.)*)"', v)) if rtype == "TXT" else v)
    if rtype == "MX":  # "10 mx1.example.com." -> host names, lowest preference first
        recs = [h.rstrip(".") for _, h in sorted((int(p) if p.isdigit() else 99, h) for p, h in
                                                 (r.split()[:2] for r in recs if len(r.split()) >= 2))]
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


def _whois_created(domain: str, timeout: float) -> str:
    """Creation date from the registry's WHOIS (port 43) for ccTLDs that RDAP does not cover (.sg, .my, .in)."""
    srv = WHOIS.get(domain.rsplit(".", 1)[-1])
    if not srv:
        return ""
    try:
        with socket.create_connection((srv, 43), timeout=timeout) as c:
            c.sendall((domain + "\r\n").encode("ascii", "ignore"))
            data = b""
            while len(data) < 65536:
                chunk = c.recv(4096)
                if not chunk:
                    break
                data += chunk
    except OSError:
        return ""
    m = re.search(r"(?:Creation Date|Created(?: On)?|Registration Date|Record created)\s*:\s*(\d{4}-\d{2}-\d{2})",
                  data.decode("utf-8", "replace"), re.I)
    return m.group(1) if m else ""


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
        created = _rdap_created(registrable(domain), cfg["rdap_url"], t) or _whois_created(registrable(domain), t)
    facts = {"status": status, "mx": mx[:5], "has_a": has_a, "spf": spf, "dmarc": dmarc, "created": created,
             "looked_up": mc.today().isoformat()}
    if status != "error":
        cache[domain] = facts
        _save_cache(root, cache)
    return facts


# ----------------------------------------------------------------------------
# Mailbox (SMTP RCPT, no message is ever sent)
# ----------------------------------------------------------------------------
MAILBOX_NOTE = {"catch_all": "mail server accepts any mailbox name, so this one can't be confirmed",
                "blocked": "mail server refused the check", "temp": "mail server asked to try later",
                "unreachable": "could not reach the mail server", "skipped": "mailbox not checked"}
# "mailbox does not exist" wording. Deliberately narrow: a vague "recipient rejected" (often a policy block) is
# not enough on its own; it needs a 5.1.x code or a phrase that names the user or mailbox.
NO_USER = re.compile(r"\b5\.1\.(?:0|1|10)\b|\b5\.4\.1\b.*recipient address rejected: access denied|user unknown|"
                     r"unknown (?:user|recipient|mailbox)|no such (?:user|mailbox|recipient|address)|"
                     r"(?:account|mailbox|user|recipient|address)[^.;]{0,40}(?:does not exist|doesn't exist|not found)|"
                     r"mailbox (?:not found|unavailable|is disabled)|invalid (?:recipient|mailbox)|"
                     r"recipient (?:address )?rejected: (?:user|unknown|no such|invalid|undeliverable)|"
                     r"account (?:is )?disabled|unrouteable address", re.I)
POLICY = re.compile(r"\b5\.7\.\d+\b|spamhaus|blocked|block ?list|blacklist|\bpolicy\b|reputation|rbl|dnsbl|"
                    r"not permitted|relay|authentication required|\bPTR\b|reverse dns", re.I)
_LAST_HOST: dict[str, float] = {}


def _classify(code: int, msg: str) -> str:
    """One RCPT reply -> ok | no_user | temp | blocked."""
    if 200 <= code < 300:
        return "ok"
    if 400 <= code < 500:
        return "temp"
    if POLICY.search(msg) and not re.search(r"\b5\.1\.\d+\b", msg):
        return "blocked"
    return "no_user" if code in (550, 551, 553, 554, 511) and NO_USER.search(msg) else "blocked"


def _smtp_probe(host: str, rcpts: list[str], cfg: dict) -> tuple[str, list[tuple[int, str]]]:
    """Connect, EHLO, MAIL FROM:<>, RCPT TO each address, QUIT. Never sends DATA."""
    wait = cfg["smtp_pause"] - (time.time() - _LAST_HOST.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _LAST_HOST[host] = time.time()
    try:
        with smtplib.SMTP(host, 25, timeout=cfg["smtp_timeout"], local_hostname=cfg["helo"]) as s:
            s.ehlo_or_helo_if_needed()
            code, msg = s.mail("")
            if code >= 400:
                return ("temp" if code < 500 else "blocked"), [(code, msg.decode("utf-8", "replace"))]
            out = []
            for r in rcpts:
                c, m = s.rcpt(r)
                out.append((c, m.decode("utf-8", "replace")))
                if c >= 400 and _classify(c, out[-1][1]) in ("blocked", "temp"):
                    break
            try:
                s.rset()
            except smtplib.SMTPException:
                pass
            return "ok", out
    except smtplib.SMTPServerDisconnected as e:
        return ("unreachable" if "timed out" in str(e).lower() else "blocked"), [(0, str(e))]
    except smtplib.SMTPResponseException as e:
        return ("temp" if 400 <= e.smtp_code < 500 else "blocked"), [(e.smtp_code, e.smtp_error.decode("utf-8", "replace"))]
    except (OSError, socket.timeout, smtplib.SMTPException) as e:
        return "unreachable", [(0, str(e)[:80])]


def mailbox(root: Path, email: str, mx: list[str], cfg: dict) -> dict:
    """{state, reply, host}: exists | no_mailbox | catch_all | blocked | temp | unreachable.
    The address is asked about together with a random made-up one on the same domain: if the server
    accepts both, it accepts anything (catch-all) and the answer for the real one proves nothing."""
    fx = os.environ.get("MAMA_DNS_FIXTURE", "").strip()
    domain = email.rsplit("@", 1)[1].lower()
    if fx:
        smtp = (json.loads(mc.read_text(Path(fx))).get(domain) or {}).get("smtp")
        if not smtp:
            return {"state": "skipped", "reply": "", "host": ""}
        if isinstance(smtp, str):
            return {"state": smtp, "reply": "", "host": "fixture"}
        if smtp.get("catch_all"):
            return {"state": "catch_all", "reply": "250 OK for any name", "host": "fixture"}
        ok = email.split("@")[0].lower() in [u.lower() for u in smtp.get("users", [])]
        return {"state": "exists" if ok else "no_mailbox", "reply": "250 OK" if ok else "550 5.1.1 no such user",
                "host": "fixture"}
    if os.environ.get("MAMA_EMAIL_OFFLINE", "").strip() == "1":
        return {"state": "skipped", "reply": "offline", "host": ""}
    cache = _load_cache(root)
    key = f"mailbox:{email.lower()}"
    hit = cache.get(key)
    keep = cfg["negative_cache_days"] if (hit or {}).get("state") == "no_mailbox" else cfg["cache_days"]
    if hit and hit.get("state") in ("exists", "no_mailbox", "catch_all") and hit.get("looked_up", "") >= (
            mc.today() - dt.timedelta(days=keep)).isoformat():
        return hit
    fake = "zz" + "".join(random.choices(string.ascii_lowercase + string.digits, k=14)) + "@" + domain
    res = {"state": "unreachable", "reply": "", "host": ""}
    for host in [h for h in mx if h][:3]:
        status, replies = _smtp_probe(host, [email, fake], cfg)
        if status == "ok" and replies and _classify(*replies[0]) == "temp" or status == "temp":
            time.sleep(cfg["smtp_retry_seconds"])  # greylisting: the same question again after a pause is usually answered
            status, replies = _smtp_probe(host, [email, fake], cfg)
        res["host"] = host
        if status != "ok":
            res.update(state=status, reply=f"{replies[0][0]} {replies[0][1][:100]}".strip() if replies else "")
            if status == "unreachable":
                continue
            break
        (c1, m1), second = replies[0], (replies[1] if len(replies) > 1 else None)
        k1 = _classify(c1, m1)
        res["reply"] = f"{c1} {' '.join(m1.split())[:110]}"
        k2 = _classify(*second) if second else ""
        if k1 == "no_user" and k2 == "ok":  # rejects the real name but accepts a made-up one: answers can't be trusted
            res["state"] = "blocked"
            res["reply"] += " (but accepted a made-up name)"
        elif k1 == "no_user":
            res["state"] = "no_mailbox"
        elif k1 == "ok":
            res["state"] = "catch_all" if k2 == "ok" else "exists"
        else:
            res["state"] = k1
        break
    res["looked_up"] = mc.today().isoformat()
    if res["state"] in ("exists", "no_mailbox", "catch_all"):
        cache[key] = res
        _save_cache(root, cache)
    return res


# ----------------------------------------------------------------------------
# The check
# ----------------------------------------------------------------------------
def _host(url: str) -> str:
    u = re.sub(r"^[a-z]+://", "", (url or "").strip().lower()).split("/")[0].split(":")[0]
    return u[4:] if u.startswith("www.") else u


def _words(name: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", (name or "").lower()) if w not in STOP]


def typo_of(domain: str, free: list[str], website: str = "") -> str:
    """A near-miss of a free-mail domain (gmial.com, yahooo.com): a typo or a typo-squat, never a company.
    Not for the company's own website domain (ycloud.com) or short names (man.com, home.com are real firms)."""
    d = domain.lower()
    if website and registrable(_host(website)) == registrable(d):
        return ""
    label, tld = registrable(d).split(".", 1)[0], registrable(d).split(".", 1)[-1]
    if len(label) < 5:  # short names: only a free-mail name with one letter dropped (gmai, gmal, yaho), same TLD
        for f in free:
            fl, ft = f.split(".", 1)
            if len(fl) >= 5 and ft == tld and label in {fl[:i] + fl[i + 1:] for i in range(len(fl))}:
                return f
        return ""
    for f in free:
        if d != f and d.split(".")[0] != f.split(".")[0] and difflib.SequenceMatcher(None, d, f).ratio() >= 0.85:
            return f
    return ""


def lookalike_of(domain: str, website: str) -> str:
    """A near-copy of the company's own website domain (nipp0npaint.com.sg, nipponpaint-sg.com): a classic
    impersonation trick. Same registrable domain or a clearly different one returns ""."""
    site = registrable(_host(website)) if website else ""
    reg = registrable(domain)
    if not site or reg == site:
        return ""
    a, b = reg.split(".")[0], site.split(".")[0]
    if a == b:  # same name on another TLD (brand.com vs brand.com.sg) is normal
        return ""
    swap = str.maketrans("01358", "olbes")
    norm = lambda x: re.sub(r"^(?:my|the|get|go)|(?:sg|singapore|asia|global|group|hq|online)$", "", x.replace("-", ""))
    na, nb = norm(a), norm(b)
    # the same brand with a hyphen, a my-/the- prefix or an -sg suffix, or one name containing the other
    # (sensenow vs sensenowai, cmcexpertisedelivered vs expertisedelivered): usually the company's own second domain
    if na == nb or (min(len(na), len(nb)) >= 5 and (na in nb or nb in na)):
        return ""
    if len(b) >= 5 and (a.translate(swap) == b or difflib.SequenceMatcher(None, a, b).ratio() >= 0.88):
        return site
    return ""


def _syntax(email: str) -> tuple[str, str]:
    """(ascii domain, "") if well formed, else ("", reason). Unicode letters are allowed in the local part and
    the domain (IDN, encoded to punycode for DNS); emoji, spaces, quotes and misplaced dots are not."""
    if email.count("@") != 1:
        return "", f"badly formed address: {email or '(empty)'}"
    local, dom = email.split("@")
    if not local or len(local) > 64 or local.startswith(".") or local.endswith(".") or ".." in local:
        return "", f"badly formed: local part {local!r} is empty, too long, or has misplaced dots"
    for ch in local:
        if ord(ch) < 128:
            if not (ch.isalnum() or ch in ".!#$%&'*+/=?^_`{|}~-"):
                return "", f"badly formed: character {ch!r} not allowed"
        elif unicodedata.category(ch)[0] not in "LMN":
            return "", f"badly formed: character {ch!r} not allowed"
    try:
        dom_ascii = dom.encode("idna").decode("ascii").lower() if any(ord(c) > 127 for c in dom) else dom.lower()
    except UnicodeError:
        return "", f"badly formed domain: {dom}"
    m = EMAIL_RE.fullmatch("x@" + dom_ascii)
    return (m.group(1), "") if m else ("", f"badly formed domain: {dom or '(empty)'}")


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


def check_email(root: Path, email: str, name: str = "", website: str = "", want_mailbox: bool = True) -> dict:
    """D1. Returns {email, domain, result, detail, parts{...}, facts{...}}."""
    cfg = config(root)
    email = (email or "").strip().strip("<>").removeprefix("mailto:")
    out = {"email": email, "domain": "", "result": "unknown", "detail": "", "parts": {}, "facts": {}}
    parts = out["parts"]
    out["mailbox_status"] = "not checked"
    domain, why_bad = _syntax(email)
    if domain:
        try:
            import email_validator  # type: ignore
            email_validator.validate_email(email, check_deliverability=False)
        except ImportError:
            pass
        except Exception as e:  # noqa: BLE001 - EmailNotValidError
            domain, why_bad = "", f"badly formed: {e}"
    if not domain:
        parts["syntax"] = "fail"
        out.update(result="fail", detail=f"{email}: {why_bad}")
        return out
    parts["syntax"] = "pass"
    out["domain"] = domain
    fails, notes = [], []
    reg = registrable(domain)
    if domain in cfg["placeholder"] or reg in cfg["placeholder"] or domain.endswith(".sentry.io") \
            or domain.endswith("wixpress.com"):
        parts["placeholder"] = "fail"
        fails.append(f"placeholder or website-tracking address ({domain}), not a real mailbox")
    if domain in disposable(root) or reg in disposable(root):
        parts["disposable"] = "fail"
        fails.append(f"throwaway-inbox domain ({reg})")
    else:
        parts["disposable"] = "pass"
    brands = FREE_BRANDS | {f.split(".")[0] for f in cfg["free_mail"] if len(f.split(".")[0]) >= 5}
    free = domain in cfg["free_mail"] or reg in cfg["free_mail"] or reg.split(".")[0] in brands  # yahoo.co.uk, gmx.de
    parts["free_mail"] = "note" if free else "pass"
    if free:
        notes.append(f"free webmail ({reg}), not a company domain")
    local = email.split("@")[0].lower()
    role = re.sub(r"[\d._+-]+$", "", local) in ROLE or local.split("+")[0] in ROLE
    parts["role"] = "generic" if role else "personal?"
    if not role:
        notes.append("may be a personal address (rule 8: business contact details only)")
    look = "" if free else lookalike_of(domain, website)
    if look:
        parts["lookalike"] = "fail"
        fails.append(f"lookalike of the company's website domain {look}")
    if not free:
        typo = typo_of(domain, cfg["free_mail"], website)
        if typo:
            parts["typo"] = "fail"
            fails.append(f"looks like a misspelling of {typo}")
    facts = domain_facts(root, domain, cfg)
    out["facts"] = facts
    if facts["status"] == "nxdomain":
        parts["mx"] = "fail"
        fails.append(f"domain {domain} does not exist")
    elif facts["status"] == "error":
        parts["mx"] = "unknown"
        notes.append("DNS lookup failed")
    elif facts["mx"] and not any(facts["mx"]):  # RFC 7505 null MX ("0 ."): the domain refuses all mail
        parts["mx"] = "fail"
        fails.append(f"{domain} publishes a null MX: it accepts no email")
    elif facts["mx"] or facts["has_a"]:
        parts["mx"] = "pass"
        notes.append(f"mail servers {', '.join(x for x in facts['mx'][:2] if x)}" if facts["mx"] else "no MX, A-record fallback")
    else:
        parts["mx"] = "fail"
        fails.append(f"{domain} has no mail servers (no MX or A record)")
    if not free:
        ok, why = name_match(domain, name, website)
        parts["match"] = "pass" if ok else ("unknown" if not (name or website) else "note")
        notes.append(why)
        if facts["status"] == "ok":
            if facts.get("spf") or facts.get("dmarc"):
                parts["auth"] = "pass"
                notes.append("+".join(x for x, v in (("SPF", facts.get("spf")), ("DMARC", facts.get("dmarc"))) if v))
            else:
                parts["auth"] = "note"
                notes.append("no SPF or DMARC record")
        created = mc.to_date(facts.get("created") or "")
        if created:
            days = (mc.today() - created).days
            parts["age"] = "note" if days < cfg["min_domain_age_days"] else "pass"
            notes.append(f"domain registered {created} ({days} days ago)" + (" - new domain" if parts["age"] == "note" else ""))
        else:
            parts["age"] = "unknown"
    if not fails and parts.get("mx") == "pass" and facts["mx"] and cfg["mailbox"] and want_mailbox:
        mb = mailbox(root, email, facts["mx"], cfg)
        out["mailbox"] = mb
        parts["mailbox"] = {"exists": "pass", "no_mailbox": "fail"}.get(mb["state"], "unknown")
        out["mailbox_status"] = {"exists": "confirmed", "no_mailbox": "not found",
                                 "skipped": "not checked"}.get(mb["state"], "can't verify")
        if mb["state"] == "no_mailbox":
            fails.append(f"mailbox does not exist (mail server said: {mb['reply']})")
        elif mb["state"] == "exists":
            notes.insert(0, "mailbox confirmed by the mail server")
        else:
            notes.insert(0, MAILBOX_NOTE.get(mb["state"], "mailbox not confirmed") + (f" ({mb['reply']})" if mb.get("reply") else ""))
    out["result"] = ("fail" if fails else
                     "unknown" if parts.get("mx") == "unknown" else "pass")
    out["detail"] = f"{email}: " + "; ".join(fails if fails else notes)
    return out


def best(results: list[dict]) -> dict | None:
    """The single result to show when a company has several addresses: the best-supported one wins,
    so one stray gmail contact does not outweigh a working company domain."""
    return min(results, key=lambda r: RESULT_RANK.get(r["result"], 1)) if results else None


def shared_counts(emails: list[str]) -> dict[str, int]:
    """How many records carry each address (lower-cased)."""
    c: dict[str, int] = {}
    for e in emails:
        k = (e or "").strip().lower()
        if k:
            c[k] = c.get(k, 0) + 1
    return c


def group_match(domain: str, name: str) -> bool:
    """The domain carries the company's own brand: its first distinctive name word (Mapletree -> mapletree.com.sg,
    KKR Asia II -> kkr.com). Group entities legitimately share one group address."""
    label = registrable(domain).split(".")[0].replace("-", "")
    words = _words(name)
    if not label or not words:
        return False
    first = words[0]
    return (len(first) >= 3 and (label == first or label.endswith(first) or (len(first) >= 4 and label.startswith(first)))) \
        or (len(label) >= 5 and label in "".join(words))


def apply_shared(res: dict, n: int, cfg: dict, name: str = "") -> dict:
    """Batch rule: one address on many companies is a vendor or directory artefact, not this company's address,
    unless the domain is the company's own brand (a group address shared by its entities)."""
    res["shared_by"] = n
    group = bool(name) and bool(res.get("domain")) and group_match(res["domain"], name)
    if n >= cfg["shared_fail"] and group and res["result"] != "fail":
        res["detail"] += f"; group address shared by {n} companies of the same brand"
    elif n >= cfg["shared_fail"] and res["result"] != "fail":
        res["result"] = "fail"
        res["detail"] = f"{res['email']}: the same address is on {n} companies, so it is not this company's own"
    elif n > 1:
        res["detail"] += f"; also on {n - 1} other compan{'y' if n == 2 else 'ies'}"
    return res


def refresh_lists(root: Path) -> str:
    url = ("https://raw.githubusercontent.com/disposable-email-domains/disposable-email-domains/main/"
           "disposable_email_blocklist.conf")
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "company-check/1.0"}),
                                timeout=30) as r:  # noqa: S310 - fixed https URL
        body = r.read().decode("utf-8", "replace")
    doms = sorted({ln.strip().lower() for ln in body.splitlines()
                   if ln.strip() and not ln.startswith("#") and re.fullmatch(r"[a-z0-9.-]+", ln.strip().lower())})
    if len(doms) < 1000:
        raise SystemExit(f"refused: only {len(doms)} domains downloaded")
    p = root / "knowledge" / "disposable_email_domains.txt"
    mc.write_text(p, "# Disposable / throwaway-inbox email domains (D1 fail). Source: github.com/disposable-email-domains/"
                     "disposable-email-domains\n# disposable_email_blocklist.conf, CC0 1.0. Fetched "
                     f"{mc.today().isoformat()}. Refresh: python3 scripts/email_check.py refresh-lists\n"
                  + "\n".join(doms) + "\n")
    return f"{len(doms)} domains -> {mc.rel_posix(p, root)}"


def batch(root: Path, path: Path, mailbox_on: bool, sample: int, seed: int) -> list[dict]:
    """CSV with an email column (and optionally uen, name, website). Shared addresses are counted over the
    whole file even when only a sample is checked."""
    rows = mc.read_csv(path)
    col = lambda r, *ks: next((r.get(k) or r.get(k.title()) or r.get(k.upper()) or "" for k in ks
                               if (r.get(k) or r.get(k.title()) or r.get(k.upper()))), "")
    counts = shared_counts([col(r, "email") for r in rows])
    todo = [r for r in rows if col(r, "email")]
    if sample and sample < len(todo):
        todo = random.Random(seed).sample(todo, sample)
    cfg = config(root)
    out = []
    for r in todo:
        site = col(r, "website")
        site = site if not site or site.startswith("http") else "https://" + site
        res = check_email(root, col(r, "email"), col(r, "name", "company name"), site, want_mailbox=mailbox_on)
        res = apply_shared(res, counts.get(col(r, "email").strip().lower(), 1), cfg, col(r, "name", "company name"))
        out.append({"uen": col(r, "uen"), "name": col(r, "name", "company name"), "website": col(r, "website"),
                    "email": res["email"], "result": res["result"], "mailbox": res["mailbox_status"],
                    "shared_by": res["shared_by"], "detail": res["detail"].split(": ", 1)[-1]})
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Check a business email address without sending anything.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check")
    c.add_argument("email", nargs="+")
    c.add_argument("--name", default="", help="company legal name, for the domain match")
    c.add_argument("--website", default="", help="company website, for the domain match")
    c.add_argument("--no-mailbox", action="store_true", help="skip the SMTP mailbox step (domain checks only)")
    b = sub.add_parser("batch", help="check a CSV of emails (columns: email, optional uen, name, website)")
    b.add_argument("--file", required=True)
    b.add_argument("--mailbox", action="store_true", help="also ask each mail server (slow; can get your IP limited)")
    b.add_argument("--sample", type=int, default=0, help="check only N random rows (shares still counted on all)")
    b.add_argument("--seed", type=int, default=2026)
    b.add_argument("--out", help="write results CSV here (default: print JSON)")
    sub.add_parser("refresh-lists", help="download the latest throwaway-domain list into knowledge/ (manager)")
    c.add_argument("--uen", default="", help="take name (ACRA index) and website (latest report) from this UEN")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    root = mc.repo_root()
    if args.cmd == "refresh-lists":
        print(refresh_lists(root))
        return 0
    if args.cmd == "batch":
        rows = batch(root, Path(args.file), args.mailbox, args.sample, args.seed)
        if args.out:
            with open(args.out, "w", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=list(rows[0].keys()) if rows else ["email"])
                w.writeheader()
                w.writerows(rows)
            n = {k: sum(1 for r in rows if r["result"] == k) for k in ("pass", "fail", "unknown")}
            print(f"{len(rows)} checked: {n} -> {args.out}")
        else:
            print(json.dumps(rows, indent=2, ensure_ascii=False))
        return 0
    name, site = args.name, args.website
    if args.uen:
        rp = sorted((root / "company-check" / "reports").glob(f"*-{args.uen.upper()}.json"))
        if rp:
            rep = json.loads(mc.read_text(rp[-1]))
            name = name or rep.get("name", "")
            site = site or ((rep.get("evidence") or {}).get("website") or {}).get("url", "")
    res = [check_email(root, e, name, site, want_mailbox=not args.no_mailbox) for e in args.email]
    print(json.dumps(res if len(res) > 1 else res[0], indent=2, ensure_ascii=False))
    return 0 if all(r["result"] != "fail" for r in res) else 2


if __name__ == "__main__":
    sys.exit(main())
