"""Test phone numbers without calling anyone (ADR-0011, stage 1).

    python3 scripts/phone_check.py check "+65 6265 0506" ["9123 4567" …] [--market SG] [--lookup] [--json]
    python3 scripts/phone_check.py batch --file numbers.csv [--cols phone,top_contact_phone] [--out-dir DIR]
                                         [--market SG] [--lookup] [--line-type --yes] [--workers 8]

Offline, for every number: tidy it into +E.164, work out the market (SG, MY, IN or OTHER) and the line type
from the numbering plan (mobile, landline, voip, toll_free, premium), and catch junk (too short or long, a
placeholder such as 99999999, a number shared by 10+ companies). Then, with --lookup, ask Twilio Lookup v2
(basic validation is free); --line-type adds Twilio's carrier and line type, a paid lookup, so it also needs
--yes after the count and estimate are shown. Nobody is called or messaged.

Batch output (default voice/data/<file stem>/, git-ignored; the folder must be git-ignored or outside the repo):
the input columns, then for each phone column <col>_valid (Y/N), <col>_fail_reason, <col>_e164, <col>_market,
<col>_line_type, <col>_carrier, <col>_detail; plus phone_checked_on. Also summary.json and progress.log.
Lookups are cached in the output folder, so a stopped run resumes where it left off.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures as cf
import csv
import json
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mama_common as mc  # noqa: E402
import voice as vc  # noqa: E402

CC = {"65": "SG", "60": "MY", "91": "IN"}
PHONE_COL_RE = re.compile(r"(^|_)(phone|mobile|tel|telephone|contact_no)($|_)", re.I)
TWILIO_TYPE = {"mobile": "mobile", "landline": "landline", "fixedVoip": "voip", "nonFixedVoip": "voip",
               "tollFree": "toll_free", "premium": "premium", "sharedCost": "shared_cost", "personal": "personal",
               "voicemail": "voicemail", "pager": "pager", "uan": "uan", "unknown": "unknown"}


def cfg(root: Path) -> dict:
    data = mc.load_yaml(root / "knowledge" / "voice.yaml", {}) or {}
    pc = data.get("phone_check") or {}
    return {"shared_fail": int(pc.get("shared_fail", 10)),
            "workers": int((data.get("lookup") or {}).get("workers", 8))}


# ----------------------------------------------------------------------------
# Offline: numbering plans for SG, MY, IN
# ----------------------------------------------------------------------------
def _junk(nsn: str) -> bool:
    """One digit repeated (99999999), a two-digit pattern repeated (12121212) or a straight run (12345678)."""
    return len(set(nsn)) == 1 or (len(nsn) >= 6 and nsn == (nsn[:2] * len(nsn))[:len(nsn)]) \
        or nsn in "01234567890123" or nsn in "98765432109876"


def _sg(nsn: str) -> tuple[str, str]:
    if re.fullmatch(r"1800\d{7}", nsn) or re.fullmatch(r"800\d{7}", nsn):
        return "toll_free", ""
    if re.fullmatch(r"1900\d{7}", nsn):
        return "premium", ""
    if len(nsn) != 8:
        return "", f"a Singapore number has 8 digits, this has {len(nsn)}"
    return {"6": ("landline", ""), "8": ("mobile", ""), "9": ("mobile", ""), "3": ("voip", "")}.get(
        nsn[0], ("", f"Singapore numbers start with 3, 6, 8 or 9, not {nsn[0]}"))


def _my(nsn: str) -> tuple[str, str]:
    if re.fullmatch(r"1[378]00\d{6}", nsn):
        return "toll_free" if nsn.startswith("1800") else "shared_cost", ""
    if nsn.startswith("15") and 9 <= len(nsn) <= 10:
        return "voip", ""
    if nsn.startswith("11") and len(nsn) == 10:
        return "mobile", ""
    if nsn.startswith("1") and len(nsn) in (9, 10):
        return "mobile", ""
    if nsn.startswith("3") and len(nsn) == 9:
        return "landline", ""
    if nsn[:1] in "456789" and len(nsn) == 8:
        return "landline", ""
    if nsn[:1] in "456789" and len(nsn) == 9 and nsn.startswith(("82", "83", "84", "85", "86", "87", "88", "89")):
        return "landline", ""
    return "", f"not a Malaysian numbering pattern ({len(nsn)} digits starting {nsn[:2]})"


def _in(nsn: str) -> tuple[str, str]:
    if re.fullmatch(r"1800\d{6,9}", nsn):
        return "toll_free", ""
    if len(nsn) != 10:
        return "", f"an Indian number has 10 digits, this has {len(nsn)}"
    if nsn[0] in "6789":
        return "mobile", ""
    if nsn[0] in "2345":
        return "landline", ""
    return "", "Indian numbers start with 2-9"


PLAN = {"SG": _sg, "MY": _my, "IN": _in}


def tidy(raw: str, market: str = "SG") -> tuple[str, str, str]:
    """(e164, market, problem). Takes the first number when a cell holds several."""
    s = (raw or "").strip()
    if not s:
        return "", "", ""
    s = re.split(r"\s*(?:/|,|;|\bor\b|\||&)\s*", s)[0]
    s = re.split(r"(?i)\s*(?:ext\.?|extn|x)\s*\d+$", s)[0]
    plus = s.lstrip().startswith("+")
    d = re.sub(r"\D", "", s)
    if not d:
        return "", "", "no digits"
    if d.startswith("00") and not plus:
        d, plus = d[2:], True
    if plus:
        for cc, mk in CC.items():
            if d.startswith(cc):
                return "+" + d, mk, ""
        if 8 <= len(d) <= 15:
            return "+" + d, "OTHER", ""
        return "", "", f"{len(d)} digits is not a valid international number"
    m = (market or "SG").upper()
    if m == "SG":
        if len(d) == 8 or re.fullmatch(r"1[89]00\d{7}", d):
            return "+65" + d, "SG", ""
        if d.startswith("65") and len(d) == 10:
            return "+" + d, "SG", ""
        if d.startswith("60") and len(d) in (11, 12):
            return "+" + d, "MY", ""
        if d.startswith("0") and 9 <= len(d) <= 11:
            return "+60" + d[1:], "MY", ""
        if d.startswith("91") and len(d) == 12:
            return "+" + d, "IN", ""
    elif m == "MY":
        if d.startswith("60") and len(d) in (11, 12):
            return "+" + d, "MY", ""
        if d.startswith("0"):
            return "+60" + d[1:], "MY", ""
        if d.startswith("1") and len(d) in (9, 10):
            return "+60" + d, "MY", ""
    elif m == "IN":
        if d.startswith("91") and len(d) == 12:
            return "+" + d, "IN", ""
        if d.startswith("0") and len(d) == 11:
            return "+91" + d[1:], "IN", ""
        if len(d) == 10:
            return "+91" + d, "IN", ""
    return "", "", f"cannot tell the country of {len(d)} digits without a + prefix"


def classify(raw: str, market: str = "SG") -> dict:
    """Offline verdict: {input, e164, market, line_type, valid, fail_reason, detail}."""
    out = {"input": (raw or "").strip(), "e164": "", "market": "", "line_type": "", "valid": "",
           "fail_reason": "", "detail": ""}
    if not out["input"]:
        return out
    e164, mk, problem = tidy(raw, market)
    out.update(e164=e164, market=mk)
    if problem:
        out.update(valid="N", fail_reason="Invalid format", detail=problem)
        return out
    cc = next((c for c in CC if e164[1:].startswith(c)), "")
    nsn = e164[1 + len(cc):] if cc else e164[1:]
    if _junk(nsn):
        out.update(valid="N", fail_reason="Placeholder number", detail=f"{e164} looks like a filler, not a real line")
        return out
    if mk in PLAN:
        lt, why = PLAN[mk](nsn)
        if not lt:
            out.update(valid="N", fail_reason="Not a valid number for its country", detail=why)
            return out
        out["line_type"] = lt
    else:
        out["line_type"] = "unknown"
    out["valid"] = "Y"
    notes = [f"{mk} {out['line_type']}"]
    if mk == "IN":
        notes.append("Indian number: call.py never calls it (TRAI)")
    if out["line_type"] in ("toll_free", "premium", "shared_cost"):
        notes.append("not a direct line")
    out["detail"] = "; ".join(notes)
    return out


def apply_lookup(v: dict, lk: dict, line_type: bool) -> dict:
    if not v.get("e164") or v.get("valid") != "Y":
        return v
    v = dict(v)
    if not lk.get("valid"):
        v.update(valid="N", fail_reason="Twilio Lookup: not a valid number",
                 detail="; ".join(lk.get("errors") or ["invalid"]))
        return v
    if line_type and lk.get("line_type"):
        v["line_type"] = TWILIO_TYPE.get(lk["line_type"], lk["line_type"])
        v["carrier"] = lk.get("carrier", "")
    v["detail"] = (v.get("detail", "") + "; Twilio Lookup: valid").strip("; ")
    return v


# ----------------------------------------------------------------------------
# Batch
# ----------------------------------------------------------------------------
def out_dir_ok(root: Path, out: Path) -> bool:
    """Results hold numbers: keep them out of git (git-ignored folders, or outside the repo)."""
    o = out.resolve()
    try:
        o.relative_to(root.resolve())
    except ValueError:
        return True
    return any(_under(o, root / p) for p in ("voice/data", "company-check/data"))


def _under(p: Path, base: Path) -> bool:
    try:
        p.relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _log(out: Path, msg: str) -> None:
    with open(out / "progress.log", "a", encoding="utf-8") as fh:
        fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")


def batch(root: Path, path: Path, cols: list[str], out: Path, market: str, lookup: bool, line_type: bool,
          workers: int, shared_fail: int) -> dict:
    rows = mc.read_csv(path)
    if not rows:
        return {"ok": False, "error": f"{path} has no rows"}
    fields = list(rows[0].keys())
    cols = cols or [c for c in fields if PHONE_COL_RE.search(c) and not c.endswith(("_source", "_name"))]
    missing = [c for c in cols if c not in fields]
    if missing or not cols:
        return {"ok": False, "error": f"phone columns not found: {missing or 'none'} (columns: {', '.join(fields)})"}
    out.mkdir(parents=True, exist_ok=True)
    _log(out, f"start: {len(rows)} rows, columns {cols}, lookup={lookup}, line_type={line_type}")
    uniq: dict[str, dict] = {}
    for r in rows:
        for c in cols:
            raw = (r.get(c) or "").strip()
            if raw and raw not in uniq:
                uniq[raw] = classify(raw, market)
    shared = {c: collections.Counter(uniq[(r.get(c) or '').strip()]["e164"] for r in rows
                                     if (r.get(c) or "").strip() and uniq[(r.get(c) or '').strip()]["e164"])
              for c in cols}
    _log(out, f"offline: {len(uniq)} unique numbers")
    if lookup:
        cache_p = out / "lookup_cache.json"
        cache = json.loads(mc.read_text(cache_p)) if cache_p.is_file() else {}
        key = "lt" if line_type else "basic"
        todo = sorted({v["e164"] for v in uniq.values() if v["valid"] == "Y"} - {k for k, v in cache.items() if key in v})
        _log(out, f"lookup: {len(todo)} to ask Twilio ({len(cache)} cached)")
        step = 1000
        for i in range(0, len(todo), step):
            chunk = todo[i:i + step]
            with cf.ThreadPoolExecutor(max(1, workers)) as ex:
                futs = {ex.submit(vc.lookup, e, line_type): e for e in chunk}
                for f in cf.as_completed(futs):
                    e = futs[f]
                    try:
                        cache.setdefault(e, {})[key] = f.result()
                    except vc.VoiceError as exc:
                        if "HTTP 401" in str(exc) or "HTTP 403" in str(exc) or "not connected" in str(exc):
                            mc.write_text(cache_p, json.dumps(cache))
                            return {"ok": False, "error": f"Twilio Lookup refused: {exc}"}
                        cache.setdefault(e, {})["error"] = str(exc)
            mc.write_text(cache_p, json.dumps(cache))
            _log(out, f"lookup: {min(i + step, len(todo))}/{len(todo)}")
        for raw, v in uniq.items():
            lk = (cache.get(v["e164"]) or {}).get(key)
            if lk:
                uniq[raw] = apply_lookup(v, lk, line_type)
    today = mc.today().isoformat()
    new = [f"{c}_{k}" for c in cols for k in ("valid", "fail_reason", "e164", "market", "line_type", "carrier", "detail")]
    new.append("phone_checked_on")
    summary = {c: collections.Counter() for c in cols}
    reasons = {c: collections.Counter() for c in cols}
    result = out / f"{path.stem}_phone_checked.csv"
    with open(result, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields + [n for n in new if n not in fields])
        w.writeheader()
        for r in rows:
            x = {n: "" for n in new}
            for c in cols:
                raw = (r.get(c) or "").strip()
                if not raw:
                    continue
                v = dict(uniq[raw])
                n = shared[c].get(v["e164"], 0)
                if v["valid"] == "Y" and n >= shared_fail:
                    v.update(valid="N", fail_reason=f"Shared number (on {n} companies)",
                             detail=v["detail"] + f"; the same number is on {n} rows, so it is not this company's own")
                elif v["valid"] == "Y" and n > 1:
                    v["detail"] += f"; also on {n - 1} other row{'s' if n > 2 else ''}"
                for k in ("valid", "fail_reason", "e164", "market", "line_type", "carrier", "detail"):
                    x[f"{c}_{k}"] = v.get(k, "")
                x["phone_checked_on"] = today
                summary[c][v["valid"]] += 1
                summary[c][f"{v['market'] or '?'}:{v['line_type'] or '-'}"] += 1 if v["valid"] == "Y" else 0
                if v["valid"] == "N":
                    reasons[c][re.sub(r" \(on \d+ companies\)", "", v["fail_reason"])] += 1
            w.writerow({**r, **x})
    summ = {"file": str(result), "rows": len(rows), "unique_numbers": len(uniq), "lookup": lookup,
            "line_type_lookup": line_type, "checked_on": today,
            "columns": {c: {"Y": summary[c]["Y"], "N": summary[c]["N"],
                            "valid_by_market_type": {k: v for k, v in summary[c].items() if ":" in k and v},
                            "fail_reasons": dict(reasons[c].most_common())} for c in cols}}
    mc.write_text(out / "summary.json", json.dumps(summ, indent=2) + "\n")
    _log(out, f"done -> {result}")
    return {"ok": True, **summ}


# ----------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Test phone numbers without calling anyone (ADR-0011).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="check one or more numbers")
    c.add_argument("number", nargs="+")
    c.add_argument("--market", default="SG", help="market for numbers without a + prefix (SG, MY, IN)")
    c.add_argument("--lookup", action="store_true", help="also ask Twilio Lookup (free basic validation)")
    c.add_argument("--line-type", action="store_true", help="Twilio line type + carrier (paid lookup)")
    c.add_argument("--json", action="store_true")
    b = sub.add_parser("batch", help="check the phone columns of a CSV")
    b.add_argument("--file", required=True)
    b.add_argument("--cols", default="", help="phone columns, comma-separated (default: columns named phone/mobile/tel)")
    b.add_argument("--out-dir", default="", help="default voice/data/<file stem>/ (git-ignored)")
    b.add_argument("--market", default="SG", help="market for numbers without a + prefix")
    b.add_argument("--lookup", action="store_true", help="ask Twilio Lookup for each valid number (free)")
    b.add_argument("--line-type", action="store_true", help="add Twilio line type + carrier (paid; needs --yes)")
    b.add_argument("--yes", action="store_true", help="confirm the paid line-type lookups after seeing the count")
    b.add_argument("--workers", type=int, default=0)
    b.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    root = mc.repo_root()
    conf = cfg(root)
    if args.cmd == "check":
        res = []
        for n in args.number:
            v = classify(n, args.market)
            if (args.lookup or args.line_type) and v["valid"] == "Y":
                try:
                    v = apply_lookup(v, vc.lookup(v["e164"], args.line_type), args.line_type)
                except vc.VoiceError as exc:
                    v["detail"] += f"; Twilio Lookup not run: {exc}"
            res.append(v)
        if args.json:
            print(json.dumps(res if len(res) > 1 else res[0], indent=2))
        else:
            for v in res:
                print(f"{v['input']}: {v['valid'] or '-'} · {v['e164'] or '-'} · {v['market'] or '-'} · "
                      f"{v['line_type'] or '-'}" + (f" · {v['fail_reason']}" if v["fail_reason"] else "")
                      + (f" · {v['detail']}" if v["detail"] else ""))
        return 0 if all(v["valid"] != "N" for v in res) else 2
    path = Path(args.file).expanduser()
    if not path.is_file():
        print(f"No such file: {path}")
        return 1
    out = Path(args.out_dir).expanduser() if args.out_dir else root / "voice" / "data" / path.stem
    if not out_dir_ok(root, out):
        print(f"Refused: {out} is inside the repo but not git-ignored. Use voice/data/… or a folder outside the repo.")
        return 1
    line_type = args.line_type
    if line_type and not args.yes:
        rows = mc.read_csv(path)
        n = len({r.get(c, "").strip() for r in rows for c in (args.cols.split(",") if args.cols else
                 [k for k in (rows[0] if rows else {}) if PHONE_COL_RE.search(k)]) if r.get(c, "").strip()})
        print(f"Line-type lookup is a paid Twilio lookup: up to {n} unique numbers. Check the price in your Twilio "
              "Console, then run again with --yes (or drop --line-type for the free validation).")
        return 1
    res = batch(root, path, [c.strip() for c in args.cols.split(",") if c.strip()], out, args.market,
                args.lookup or line_type, line_type, args.workers or conf["workers"], conf["shared_fail"])
    if args.json:
        print(json.dumps(res, indent=2))
    elif not res.get("ok"):
        print(f"Not done: {res.get('error')}")
    else:
        print(f"{res['rows']} rows, {res['unique_numbers']} unique numbers -> {res['file']}")
        for c, s in res["columns"].items():
            print(f"  {c}: Y {s['Y']} · N {s['N']}" + "".join(f"\n    N {v}: {k}" for k, v in s["fail_reasons"].items()))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
