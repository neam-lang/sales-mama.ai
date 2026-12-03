"""Market map: Singapore market questions answered as data for the 3D Insights scene (spec §4–5).

    python3 scripts/market_map.py overview --segment clinics                # island, regions, headline metrics
    python3 scripts/market_map.py area     --segment clinics --area tampines   # one planning area or region
    python3 scripts/market_map.py rank     --segment clinics --by whitespace --top 10
  segment: --segment <ICP industry> | --ssic <prefix> | nothing (all live companies)
  scope:   --owner me (default) | team (manager only) | <rep id>   -> whose accounts count as "ours"
  every command: --height <measure> --colour <measure> --exclude-hubs --out company-check/reports/map-<slug>.json

Every number is computed here from company-check/data/registry.sqlite (ACRA via data.gov.sg), the account pages
and knowledge/geo/ (planning areas, postal placement; scripts/build_geo.py). The model only chooses the question
and explains the result; it never types a number, a height or a coordinate (ADR-0003, ADR-0009).

Output: the company_analytics shape {title, summary[], as_of, licence, order[], sections{}} plus one section
  map3d  segment, height{key,label,unit}, colour{key,label,breaks[],scheme}, areas[{id,name,region,values{},approx}],
         focus[], camera, halos[], accounts[], method{}
Counts in an area are estimates when a company's exact postal code is not a known point ("approx": true, shown
as "≈"); area counts always add up exactly to the segment total (largest remainder).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import re
import statistics
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))
import company_analytics as ca  # noqa: E402
import geo_cache as gc  # noqa: E402
import mama_common as mc  # noqa: E402

GEO = Path("knowledge/geo")
TOUCHED = ("contacted", "replied", "meeting", "handed_over")   # stage >= contacted
CUSTOMER = ("handed_over",)                                     # won and handed to delivery
MIN_AREA = 5            # fewer companies than this: rates and medians are "too few"
MIN_GROWTH_BASE = 20    # growth needs at least this many registrations in the prior 12 months
HUB = 300               # a postal code with this many live registrations is a registration hub (273 codes, 2026-10)

MEASURES = {
    "base":        ("Live companies", "companies"),
    "addressable": ("Addressable", "companies"),
    "density":     ("Companies per km²", "per km²"),
    "growth":      ("New registrations vs prior year", "%"),
    "age":         ("Median age", "yrs"),
    "ontime":      ("Filing on time", "%"),
    "accounts":    ("Our accounts", "accounts"),
    "customers":   ("Customers", "accounts"),
    "penetration": ("Penetration", "%"),
    "coverage":    ("Coverage", "%"),
    "whitespace":  ("Whitespace", "companies"),
    "hubs":        ("At registration hubs", "%"),
    "tam":         ("Market size (TAM)", "S$ / yr"),
    "sam":         ("Serviceable (SAM)", "S$ / yr"),
    "hotspot":     ("Hot spot score (Gi*)", "z"),
}
DEFINITIONS = {
    "base": "Live companies whose primary SSIC matches the segment, placed by registered postal code.",
    "addressable": "Base minus home-based (HDB residential), SSIC 70 head offices, companies under 1 year old and "
                   "late annual-return filers. ACRA has no headcount, so the ICP's 10-200 employees is not applied.",
    "density": "Base divided by the planning area's land area (URA).",
    "growth": f"Registrations in the last 12 months (to the ACRA data date) over the 12 months before, minus 1, "
              f"counting companies still live. Shown only when the prior 12 months have at least {MIN_GROWTH_BASE}.",
    "age": "Median years since registration.",
    "ontime": "Share of annual-return filers that filed within 13 months.",
    "accounts": "Our accounts in the segment at stage contacted or later (scoped to the viewer).",
    "customers": "Our accounts at stage handed_over (won).",
    "penetration": "Customers divided by addressable. Not market share: there is no competitor data.",
    "coverage": "Our accounts divided by addressable.",
    "whitespace": "Addressable minus our accounts.",
    "tam": "Live companies x the product's typical yearly value (knowledge/products/*.yaml).",
    "sam": "Addressable companies x the typical yearly value, only for industries the product fits.",
    "hotspot": "Getis-Ord Gi* z-score of density over each area and the areas it touches; above 1.96 is a hot spot, "
               "below -1.96 a cold spot (95%).",
    "hubs": f"Share of the base registered at a postal code with {HUB}+ live companies (corporate secretaries, "
            "serviced offices): the registered address is not where these companies operate.",
}
PCT = {"growth", "ontime", "penetration", "coverage", "hubs"}
NOUNS = {"clinics": "clinic companies", "fnb": "F&B companies", "retail": "retail companies",
         "logistics": "logistics companies", "professional_services": "professional-services firms",
         "education": "education companies"}


# ----------------------------------------------------------------------------
# Geography
# ----------------------------------------------------------------------------
class Geo:
    def __init__(self, root: Path):
        self.fc = json.loads((root / GEO / "sg_planning_areas.geojson").read_text())
        self.geo = json.loads((root / GEO / "sg_postal_geo.json").read_text())
        self.meta = mc.load_yaml(root / GEO / "sg_geo.meta.yaml", {}) or {}
        self.areas = [f["properties"] for f in self.fc["features"]]
        self.cache = gc.load(root)               # Phase 3D-6: postal -> (lon, lat, area) from geo.sqlite
        self.index = {a["id"]: i for i, a in enumerate(self.areas)}
        if [a["id"] for a in self.areas] != self.geo["areas"]:
            raise SystemExit("knowledge/geo is out of step: run `python3 scripts/build_geo.py build`")
        self.regions = {}
        for a in self.areas:
            self.regions.setdefault(a["region"], {"id": a["region"], "name": a["region_name"], "areas": []})
            self.regions[a["region"]]["areas"].append(a["id"])

    def coord(self, postal: str) -> tuple[float, float] | None:
        hit = self.cache.get(re.sub(r"\D", "", str(postal or "")).zfill(6))
        return (hit[0], hit[1]) if hit else None

    def place(self, postal: str) -> tuple[list[tuple[int, float]], str]:
        """[(area index, weight)] and the method: exact | prefix | sector | none."""
        code = re.sub(r"\D", "", str(postal or "")).zfill(6)
        if code in self.geo["exact"]:
            return [(self.geo["exact"][code], 1.0)], "exact"
        hit = self.cache.get(code)
        if hit and hit[2] in self.index:
            return [(self.index[hit[2]], 1.0)], "exact"
        for key, table in ((code[:3], "prefixes"), (code[:2], "sectors")):
            hit = self.geo[table].get(key)
            if hit:
                return [(self.index[a], w) for a, w in hit["w"]], ("prefix" if table == "prefixes" else "sector")
        return [], "none"

    def find(self, query: str) -> tuple[str, list[str]] | None:
        """An area or region by id, name or a close spelling: ('area'|'region', [area ids])."""
        q = re.sub(r"[^a-z0-9]+", "-", (query or "").lower()).strip("-")
        q = {"amk": "ang-mo-kio", "cbd": "downtown-core", "ne": "north-east", "northeast": "north-east"}.get(q, q)
        q2 = re.sub(r"-region$", "", q)
        if q2 in self.regions:
            return "region", list(self.regions[q2]["areas"])
        if q in self.index:
            return "area", [q]
        cands = [a["id"] for a in self.areas if a["id"].replace("-", "") == q.replace("-", "")]
        if not cands:
            cands = [a["id"] for a in self.areas if a["id"].startswith(q) or q in a["id"]]
        return ("area", cands[:1]) if len(cands) == 1 else None

    def licence(self, date: str) -> str:
        return " ".join(str(self.meta.get("licence", "")).split()).format(date=date)


# ----------------------------------------------------------------------------
# Accumulate a segment over the 55 areas
# ----------------------------------------------------------------------------
def largest_remainder(values: list[float], total: int) -> list[int]:
    floors = [math.floor(v) for v in values]
    left = total - sum(floors)
    order = sorted(range(len(values)), key=lambda i: (-(values[i] - floors[i]), i))
    for i in order[:max(0, left)]:
        floors[i] += 1
    return floors


def wmedian(pairs: list[tuple[float, float]]) -> float | None:
    if not pairs:
        return None
    pairs = sorted(pairs)
    half, acc = sum(w for _, w in pairs) / 2, 0.0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return v
    return pairs[-1][0]


def scope(root: Path, owner: str) -> tuple[str, str]:
    """(label, owner filter) for 'our accounts'; a rep can never see the team (rule 16)."""
    me = mc.current_user(root) or {}
    if owner in ("me", "", None):
        return "my accounts", me.get("id", "")
    if owner == "team":
        if me.get("role") != "manager":
            raise SystemExit("Only the manager can see the team's accounts on the map; use --owner me.")
        return "team accounts", "*"
    if owner != me.get("id") and me.get("role") != "manager":
        raise SystemExit("A rep can see only their own accounts; use --owner me.")
    return f"{owner}'s accounts", owner


def our_accounts(root: Path, who: str) -> dict[str, dict]:
    out = {}
    for page in mc.iter_pages("account", root):
        m = page.meta or {}
        if mc.norm(m.get("market")).upper() != "SG" or not m.get("reg_id"):
            continue
        if who != "*" and mc.norm(m.get("owner")) != who:
            continue
        out[mc.norm(m["reg_id"]).upper()] = {"id": mc.norm(m.get("id")) or page.path.stem, "name": mc.norm(m.get("name")),
                                             "stage": mc.norm(m.get("stage")), "owner": mc.norm(m.get("owner"))}
    return out


class Market:
    def __init__(self, ctx: ca.Ctx, geo: Geo, rows: list[dict], accounts: dict[str, dict], exclude_hubs: bool):
        self.ctx, self.geo, self.rows = ctx, geo, rows
        n = len(geo.areas)
        z = lambda: [0.0] * n  # noqa: E731
        self.base, self.addr, self.new12, self.prev12, self.est = z(), z(), z(), z(), z()
        self.filers, self.ontime, self.acc, self.cust, self.hub = z(), z(), z(), z(), z()
        self.ages: list[list] = [[] for _ in range(n)]
        self.years: list[dict] = [{} for _ in range(n)]
        self.methods = {"exact": 0, "prefix": 0, "sector": 0, "none": 0}
        self.pins: list[dict] = []
        self.points: list[tuple[float, float]] = []
        self.hub_codes = {p for (p,) in ctx.con.execute(
            "SELECT postal FROM live WHERE postal != '' GROUP BY postal HAVING COUNT(*) >= ?", (HUB,))}
        self.excluded_hubs = 0
        y1 = ctx.as_of - dt.timedelta(days=365)
        y2 = ctx.as_of - dt.timedelta(days=730)
        for r in rows:
            at_hub = r.get("postal") in self.hub_codes
            if exclude_hubs and at_hub:
                self.excluded_hubs += 1
                continue
            weights, how = geo.place(r.get("postal"))
            xy = geo.coord(r.get("postal")) if how == "exact" else None
            if xy:
                self.points.append(xy)
            self.methods[how] += 1
            if not weights:
                continue
            reg = mc.to_date(r.get("reg_date"))
            age = ca.age_years(ctx, r)
            filing = ca.files_on_time(ctx, r)
            addressable = (not ca.is_home(ctx, r) and not str(r.get("ssic") or "").startswith("70")
                           and age is not None and age >= 1 and filing is not False)
            acct = accounts.get(str(r["uen"]).upper())
            for i, w in weights:
                self.base[i] += w
                if how != "exact":
                    self.est[i] += w
                if at_hub:
                    self.hub[i] += w
                if addressable:
                    self.addr[i] += w
                if reg and reg > y1:
                    self.new12[i] += w
                elif reg and reg > y2:
                    self.prev12[i] += w
                if reg:
                    self.years[i][reg.year] = self.years[i].get(reg.year, 0.0) + w
                if age is not None:
                    self.ages[i].append((age, w))
                if filing is not None:
                    self.filers[i] += w
                    self.ontime[i] += w if filing else 0
                if acct and acct["stage"] in TOUCHED:
                    self.acc[i] += w
                    if acct["stage"] in CUSTOMER:
                        self.cust[i] += w
            if acct:
                top = max(weights, key=lambda iw: iw[1])[0]
                self.pins.append({"account": acct["id"], "name": acct["name"], "stage": acct["stage"],
                                  "area": geo.areas[top]["id"], "approx": how != "exact",
                                  **({"lon": xy[0], "lat": xy[1]} if xy else {})})
        self.segment_total = len(rows) - self.excluded_hubs
        self.placed = self.segment_total - self.methods["none"]
        self.int_base = largest_remainder(self.base, self.placed)
        self.int_addr = largest_remainder(self.addr, round(sum(self.addr)))
        self.int_acc = largest_remainder(self.acc, round(sum(self.acc)))
        self.int_cust = largest_remainder(self.cust, round(sum(self.cust)))

    def values(self, i: int) -> dict:
        b, a = self.int_base[i], self.int_addr[i]
        few = b < MIN_AREA
        area_km2 = self.geo.areas[i]["area_km2"] or 0
        growth = (self.new12[i] / self.prev12[i] - 1) if self.prev12[i] >= MIN_GROWTH_BASE else None
        med = wmedian(self.ages[i])
        return {"base": b, "addressable": a,
                "density": round(b / area_km2, 1) if area_km2 >= 0.05 else None,
                "growth": None if few or growth is None else round(100 * growth, 1),
                "age": None if few or med is None else round(med, 1),
                "ontime": None if few or self.filers[i] < MIN_AREA else round(100 * self.ontime[i] / self.filers[i], 1),
                "accounts": self.int_acc[i], "customers": self.int_cust[i],
                "penetration": round(100 * self.int_cust[i] / a, 2) if a else None,
                "coverage": round(100 * self.int_acc[i] / a, 2) if a else None,
                "whitespace": max(0, a - self.int_acc[i]),
                "hubs": round(100 * self.hub[i] / self.base[i], 1) if self.base[i] and not few else None}

    def total(self, idx: list[int] | None = None) -> dict:
        whole = idx is None
        idx = list(range(len(self.geo.areas))) if idx is None else idx
        s = lambda xs: sum(xs[i] for i in idx)  # noqa: E731
        b, a = sum(self.int_base[i] for i in idx), sum(self.int_addr[i] for i in idx)
        unplaced = self.segment_total - self.placed if whole else 0
        b += unplaced
        acc, cust = sum(self.int_acc[i] for i in idx), sum(self.int_cust[i] for i in idx)
        prev = s(self.prev12)
        med = wmedian([p for i in idx for p in self.ages[i]])
        land = sum(self.geo.areas[i]["area_km2"] for i in idx)
        return {"base": b, "addressable": a, "density": round(b / land, 1) if land else None,
                "growth": round(100 * (s(self.new12) / prev - 1), 1) if prev >= MIN_GROWTH_BASE else None,
                "age": round(med, 1) if med is not None else None,
                "ontime": round(100 * s(self.ontime) / s(self.filers), 1) if s(self.filers) else None,
                "accounts": acc, "customers": cust,
                "penetration": round(100 * cust / a, 2) if a else None,
                "coverage": round(100 * acc / a, 2) if a else None,
                "whitespace": max(0, a - acc), "hubs": round(100 * s(self.hub) / s(self.base), 1) if s(self.base) else None,
                "approx_pct": round(100 * s(self.est) / s(self.base), 1) if s(self.base) else 0.0, "unplaced": unplaced}

    def by_year(self, idx: list[int], years: int = 10) -> list[dict]:
        last = self.ctx.as_of.year
        out = []
        for y in range(last - years + 1, last + 1):
            out.append({"label": str(y), "value": round(sum(self.years[i].get(y, 0.0) for i in idx))})
        return out


# ----------------------------------------------------------------------------
# Scene and sections
# ----------------------------------------------------------------------------
def fmt(key: str, v) -> str:
    if v is None:
        return "too few to tell"
    if key in ("tam", "sam"):
        return money(v)
    if key in PCT:
        return f"{v:g}%"
    unit = MEASURES[key][1]
    if isinstance(v, float):
        return f"{v:,.1f} {unit}" if unit in ("yrs", "per km²") else f"{v:,.1f}"
    return f"{v:,}"


def breaks(vals: list[float], k: int = 5) -> list[float]:
    """k stepped classes by quantile: k-1 rounded break points (deterministic)."""
    v = sorted(x for x in vals if x is not None)
    if len(v) < k:
        return sorted(set(v))[:k - 1]
    out = []
    for j in range(1, k):
        x = v[min(len(v) - 1, int(len(v) * j / k))]
        mag = 10 ** max(0, int(math.log10(abs(x))) - 1) if x else 1
        out.append(round(x / mag) * mag if abs(x) >= 10 else round(x, 1))
    return sorted(set(out))


def measure(key: str) -> dict:
    label, unit = MEASURES[key]
    return {"key": key, "label": label, "unit": unit}


def scene(mk: Market, seg: dict, height: str, colour: str, focus: list[str], camera: str, halos: list[str],
          pins: bool = True, extra: dict[str, dict] | None = None, arcs: list[dict] | None = None,
          story: list[dict] | None = None) -> dict:
    vals = [{**mk.values(i), **((extra or {}).get(a["id"]) or {})} for i, a in enumerate(mk.geo.areas)]
    areas = []
    for i, a in enumerate(mk.geo.areas):
        approx = mk.base[i] > 0 and mk.est[i] / mk.base[i] > 0.1
        areas.append({"id": a["id"], "name": a["name"], "region": a["region"], "area_km2": a["area_km2"],
                      "values": vals[i], "approx": approx})
    diverging = colour in ("growth", "hotspot")
    tot = mk.total()
    return ca.section(
        "map3d", seg["title"], refs=["knowledge/geo/sg_geo.meta.yaml", "docs/Sales-Mama-3D-Insights-design-spec.md"],
        segment=seg["id"], height=measure(height),
        colour={**measure(colour), "breaks": [-1.96, -1.0, 1.0, 1.96] if colour == "hotspot" else breaks([v[colour] for v in vals]),
                "scheme": "mama-div" if diverging else "mama-seq"},
        areas=areas, regions=[{"id": r["id"], "name": r["name"]} for r in mk.geo.regions.values()],
        focus=focus, camera=camera, halos=halos, arcs=arcs or [], story=story or [],
        accounts=mk.pins if pins else [],
        hexes={"radius_m": 175, "min_n": 5, "cells": gc.hexbin(mk.points),
               "coverage_pct": round(100 * len(mk.points) / mk.placed, 1) if mk.placed else 0.0} if mk.points else None,
        method={"placement": {k: v for k, v in mk.methods.items()}, "approx_pct": tot["approx_pct"],
                "excluded_hubs": mk.excluded_hubs, "definitions": {k: DEFINITIONS[k] for k in {height, colour,
                                                                                            "base", "addressable", "penetration"}},
                "note": "Registered address, not where a company operates. ≈ marks area counts estimated from the postal "
                        "sector; totals are exact."})


def headline(mk: Market, t: dict, who: str, title: str) -> dict:
    items = [
        {"key": "base", "label": "Live companies", "value": t["base"], "status": "neutral",
         **({"note": f"{t['unplaced']:,} without a usable postal code are not on the map"} if t.get("unplaced") else {})},
        {"key": "addressable", "label": "Addressable", "value": t["addressable"], "status": "neutral",
         "note": "not home-based, 1 yr+, filing on time"},
        {"key": "growth", "label": "New registrations vs prior year", "value": t["growth"], "unit": "%",
         "status": "neutral" if t["growth"] is None else ("good" if t["growth"] >= 0 else "warn")},
        {"key": "age", "label": "Median age", "value": t["age"], "unit": "yrs", "status": "neutral"},
        {"key": "accounts", "label": f"Our accounts ({who})", "value": t["accounts"], "status": "neutral"},
        {"key": "penetration", "label": "Penetration", "value": t["penetration"], "unit": "%", "status": "neutral",
         "note": "customers ÷ addressable; not market share"},
        {"key": "whitespace", "label": "Whitespace", "value": t["whitespace"], "status": "neutral"},
    ]
    return ca.section("metrics", title, subtitle=f"ACRA data as of {mk.ctx.as_of} · {t['approx_pct']}% of placements "
                                                 f"estimated (≈)", items=items)


def segment_of(ctx: ca.Ctx, args) -> tuple[dict, list[dict]]:
    ns = SimpleNamespace(industry=args.segment, ssic=args.ssic, district=None, name=None, type=None)
    where, params, label = ca.segment_filter(ctx, ns)
    rows = ca.rows_where(ctx, where, params)
    sid = args.segment or (f"ssic-{args.ssic}" if args.ssic else "all")
    noun = NOUNS.get(args.segment or "", label + " companies") if args.segment else \
        ("live companies" if label == "all live companies" else label + " companies")
    return {"id": sid, "label": label, "noun": noun, "title": f"Singapore market: {noun}"}, rows


def area_rows(mk: Market, key: str, idx: list[int] | None = None) -> list[dict]:
    idx = list(range(len(mk.geo.areas))) if idx is None else idx
    out = []
    for i in idx:
        v = mk.values(i)
        a = mk.geo.areas[i]
        out.append({"area": a["name"] + (" ≈" if mk.base[i] and mk.est[i] / mk.base[i] > 0.1 else ""),
                    "region": a["region_name"], "base": v["base"], key: v[key], "_id": a["id"], "_v": v[key]})
    return out


def ranked(mk: Market, key: str) -> list[int]:
    vals = [(mk.values(i)[key], i) for i in range(len(mk.geo.areas))]
    return [i for v, i in sorted((x for x in vals if x[0] is not None), key=lambda x: (-x[0], mk.geo.areas[x[1]]["id"]))]


def next_prompts(seg: dict, area: str | None = None) -> list[dict]:
    s = seg["id"] if seg["id"] != "all" else ""
    flag = f" --segment {s}" if s and not s.startswith("ssic-") else ""
    out = [{"label": "Where is the whitespace?", "prompt": f"Where is the whitespace for {seg['noun']} on the map?"},
           {"label": "Fastest growing areas", "prompt": f"Which areas are growing fastest for {seg['noun']}?"}]
    if area:
        out.insert(0, {"label": f"Compare {area} with its region", "prompt": f"Compare {area} with the rest of its region{flag}"})
    else:
        out.insert(0, {"label": "Biggest areas", "prompt": f"Which planning areas have the most {seg['noun']}?"})
    return out


# ----------------------------------------------------------------------------
# Questions
# ----------------------------------------------------------------------------
def colour_for(mk: Market, preferred: str) -> str:
    """The preferred colour measure when most areas have it; otherwise density (always known)."""
    known = sum(1 for i in range(len(mk.geo.areas)) if mk.values(i)[preferred] is not None)
    return preferred if known >= 25 else "density"


def q_overview(mk: Market, seg: dict, who: str, args) -> dict:
    t = mk.total()
    order = ranked(mk, "base")
    top = order[:5]
    regions = []
    for r in mk.geo.regions.values():
        idx = [mk.geo.index[a] for a in r["areas"]]
        regions.append({"label": r["name"], "value": sum(mk.int_base[i] for i in idx)})
    regions.sort(key=lambda x: -x["value"])
    halos = [mk.geo.areas[i]["id"] for i in ranked(mk, "whitespace")[:5]]
    parts = [
        ("overview", headline(mk, t, who, seg["title"])),
        ("map", scene(mk, seg, args.height or "base", args.colour or colour_for(mk, "growth"), [], "island", halos)),
        ("regions", ca.series("By region", "category", regions, share_of_total=True)),
        ("top", ca.rows_section("Biggest planning areas", [("area", "Area"), ("region", "Region"),
                                                           ("base", "Live companies", True), ("growth", "Growth 12m %", True)],
                                [{k: x[k] for k in ("area", "region", "base")} | {"growth": mk.values(x_i)["growth"]}
                                 for x, x_i in ((area_rows(mk, "base", [i])[0], i) for i in order[:10])],
                                next=next_prompts(seg))),
        ("trend", ca.series("New registrations per year", "time", mk.by_year(list(range(len(mk.geo.areas)))))),
    ]
    big = regions[0]
    lead = mk.geo.areas[top[0]]["name"] if top else "-"
    summary = [f"Singapore has {t['base']:,} {seg['noun']}; the {big['label']} region holds the most ({big['value']:,}).",
               f"The biggest planning area is {lead} with {mk.int_base[top[0]]:,}." if top else "",
               f"{t['addressable']:,} are addressable; we work {t['accounts']:,} of them, penetration "
               f"{fmt('penetration', t['penetration'])}." if t["addressable"] else ""]
    if mk.excluded_hubs:
        summary.append(f"Leaving out {mk.excluded_hubs:,} registered at {HUB}+-company postal codes (registration hubs).")
    return ca.spec_of(seg["title"], [s for s in summary if s], parts)


def q_area(mk: Market, seg: dict, who: str, args) -> dict:
    hit = mk.geo.find(args.area)
    if not hit:
        names = ", ".join(a["name"] for a in mk.geo.areas[:8])
        raise SystemExit(f"no planning area or region matches “{args.area}” (e.g. {names}, or east / west / central)")
    kind, ids = hit
    idx = [mk.geo.index[a] for a in ids]
    t = mk.total(idx)
    name = mk.geo.regions[mk.geo.areas[idx[0]]["region"]]["name"] + " region" if kind == "region" else mk.geo.areas[idx[0]]["name"]
    title = f"{name}: {seg['noun']}"
    order = ranked(mk, "base")
    parts = [("overview", headline(mk, t, who, title)),
             ("map", scene(mk, seg, args.height or "base", args.colour or colour_for(mk, "growth"), ids, "frame-focus",
                           [a for a in ids if mk.values(mk.geo.index[a])["whitespace"] > 0][:5])),
             ("trend", ca.series(f"New registrations per year, {name}", "time", mk.by_year(idx)))]
    if kind == "region":
        rows = sorted(area_rows(mk, "growth", idx), key=lambda r: -r["base"])
        parts.append(("areas", ca.rows_section(f"Planning areas in the {name}", [("area", "Area"), ("base", "Live companies", True),
                                                                                ("growth", "Growth 12m %", True)],
                                               [{k: r[k] for k in ("area", "base", "growth")} for r in rows],
                                               next=next_prompts(seg, name))))
        summary = [f"The {name} has {t['base']:,} {seg['noun']} across {len(idx)} planning areas.",
                   f"New registrations vs the year before: {fmt('growth', t['growth'])}; median age {fmt('age', t['age'])}."]
    else:
        i = idx[0]
        rank = order.index(i) + 1 if i in order else None
        approx = mk.base[i] and mk.est[i] / mk.base[i] > 0.1
        parts.append(("rank", ca.section("metrics", f"{name} among 55 planning areas", items=[
            {"key": "rank", "label": "Rank by size", "value": rank, "unit": f"of {len(order)}", "status": "neutral"},
            {"key": "density", "label": "Companies per km²", "value": mk.values(i)["density"], "status": "neutral"},
            {"key": "hubs", "label": "At registration hubs", "value": mk.values(i)["hubs"], "unit": "%", "status": "neutral"}],
            next=next_prompts(seg, name))))
        summary = [f"{name} has {'about ' if approx else ''}{t['base']:,} {seg['noun']}, rank {rank} of {len(order)}.",
                   f"New registrations vs the year before: {fmt('growth', t['growth'])}; whitespace {t['whitespace']:,}."]
    return ca.spec_of(title, summary, parts)


def q_rank(mk: Market, seg: dict, who: str, args) -> dict:
    key = args.by
    order = ranked(mk, key)[: args.top]
    ids = [mk.geo.areas[i]["id"] for i in order]
    rows = area_rows(mk, key, order)
    label = MEASURES[key][0]
    halos = ids[:5] if key == "whitespace" else []
    parts = [("map", scene(mk, seg, args.height or ("base" if key in ("growth", "penetration", "coverage", "age", "ontime") else key),
                           args.colour or key, ids[:5], "frame-focus", halos)),
             ("ranking", ca.rows_section(f"Top {len(rows)} planning areas by {label.lower()}",
                                         [("area", "Area"), ("region", "Region"), ("base", "Live companies", True),
                                          (key, label, True)],
                                         [{k: r[k] for k in ("area", "region", "base", key)} for r in rows],
                                         next=next_prompts(seg)))]
    if not rows:
        return ca.spec_of(f"{seg['title']} by {label.lower()}", [f"Too few {seg['noun']} to rank by {label.lower()}."], parts)
    first = rows[0]
    summary = [f"{first['area'].rstrip(' ≈')} leads on {label.lower()}: {fmt(key, first[key])}"
               + (f", from {first['base']:,} {seg['noun']}." if key != "base" else ".")]
    if len(rows) > 1:
        summary.append(f"Next: {rows[1]['area'].rstrip(' ≈')} ({fmt(key, rows[1][key])})"
                       + (f" and {rows[2]['area'].rstrip(' ≈')} ({fmt(key, rows[2][key])})." if len(rows) > 2 else "."))
    if key == "growth":
        summary.append(f"Growth is shown only where the prior 12 months had {MIN_GROWTH_BASE}+ registrations.")
    return ca.spec_of(f"{seg['title']} by {label.lower()}", summary, parts)


# ----------------------------------------------------------------------------
# Statistics (spec §4.5): stdlib only, deterministic, each result carries n, method and interval
# ----------------------------------------------------------------------------
Z95, Z80 = 1.959964, 1.281552


def money(v: float) -> str:
    v = float(v)
    if abs(v) >= 1e9:
        return f"S${v / 1e9:,.1f}B"
    if abs(v) >= 1e6:
        return f"S${v / 1e6:,.1f}M"
    if abs(v) >= 1e3:
        return f"S${v / 1e3:,.0f}K"
    return f"S${v:,.0f}"


def wilson(k: float, n: float, z: float = Z95) -> tuple[float, float] | None:
    if n <= 0:
        return None
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, c - h), min(1.0, c + h)


def two_prop(k1: float, n1: float, k2: float, n2: float) -> dict:
    """Two-proportion z-test (pooled). verdict: higher | lower | no-difference | too-few."""
    if min(n1, n2) < 30 or min(k1, k2, n1 - k1, n2 - k2) < 5:
        return {"method": "two-proportion z-test", "n": [round(n1), round(n2)], "verdict": "too-few"}
    p1, p2 = k1 / n1, k2 / n2
    pp = (k1 + k2) / (n1 + n2)
    se = math.sqrt(pp * (1 - pp) * (1 / n1 + 1 / n2))
    z = (p1 - p2) / se if se else 0.0
    pv = math.erfc(abs(z) / math.sqrt(2))
    se2 = math.sqrt(p1 * (1 - p1) / n1 + p2 * (1 - p2) / n2)
    diff = p1 - p2
    verdict = "no-difference" if pv >= 0.05 else ("higher" if diff > 0 else "lower")
    return {"method": "two-proportion z-test", "n": [round(n1), round(n2)], "value": round(100 * diff, 1),
            "ci": [round(100 * (diff - Z95 * se2), 1), round(100 * (diff + Z95 * se2), 1)], "z": round(z, 2),
            "p": round(pv, 4), "verdict": verdict,
            "rates": [round(100 * p1, 1), round(100 * p2, 1)],
            "wilson": [[round(100 * x, 1) for x in (wilson(k1, n1) or (0, 0))], [round(100 * x, 1) for x in (wilson(k2, n2) or (0, 0))]]}


def ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    r = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            r[order[k]] = (i + j) / 2 + 1
        i = j + 1
    return r


def pearson(a: list[float], b: list[float]) -> float:
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    num = sum((x - ma) * (y - mb) for x, y in zip(a, b))
    den = math.sqrt(sum((x - ma) ** 2 for x in a) * sum((y - mb) ** 2 for y in b))
    return num / den if den else 0.0


def spearman(x: list[float], y: list[float], shuffles: int = 1000, seed: int = 7) -> dict:
    import random
    n = len(x)
    if n < 10:
        return {"method": "Spearman rank correlation", "n": n, "verdict": "too-few"}
    rx, ry = ranks(x), ranks(y)
    rho = pearson(rx, ry)
    rnd = random.Random(seed)
    perm = list(ry)
    hits = 0
    for _ in range(shuffles):
        rnd.shuffle(perm)
        if abs(pearson(rx, perm)) >= abs(rho) - 1e-12:
            hits += 1
    pv = (hits + 1) / (shuffles + 1)
    strength = "strong" if abs(rho) >= 0.6 else "moderate" if abs(rho) >= 0.3 else "weak"
    return {"method": f"Spearman rank correlation, permutation p ({shuffles} shuffles, seed {seed})", "n": n,
            "value": round(rho, 2), "p": round(pv, 3), "verdict": "real" if pv < 0.05 else "could-be-chance",
            "strength": strength}


def theil_sen(points: list[tuple[float, float]]) -> dict:
    if len(points) < 4:
        return {"method": "Theil-Sen slope", "n": len(points), "verdict": "too-few"}
    slopes = sorted((y2 - y1) / (x2 - x1) for i, (x1, y1) in enumerate(points) for (x2, y2) in points[i + 1:] if x2 != x1)
    m = statistics.median(slopes)
    lo, hi = slopes[int(len(slopes) * 0.1)], slopes[min(len(slopes) - 1, int(len(slopes) * 0.9))]
    verdict = "rising" if lo > 0 else "falling" if hi < 0 else "flat"
    return {"method": "Theil-Sen slope (median of pairwise slopes; 10-90% range of slopes)", "n": len(points),
            "value": round(m, 1), "ci": [round(lo, 1), round(hi, 1)], "verdict": verdict}


def stat_section(title: str, res: dict, text: str) -> dict:
    return ca.section("stat", title, **res, text=text)


# ----------------------------------------------------------------------------
# compare / size / stats
# ----------------------------------------------------------------------------
def resolve(mk: Market, query: str) -> tuple[str, list[int]]:
    hit = mk.geo.find(query)
    if not hit:
        raise SystemExit(f"no planning area or region matches “{query}” (try a full name, e.g. 'jurong east', or east / west)")
    kind, ids = hit
    idx = [mk.geo.index[a] for a in ids]
    if kind == "region":
        return mk.geo.regions[mk.geo.areas[idx[0]]["region"]]["name"] + " region", idx
    return mk.geo.areas[idx[0]]["name"], idx


def q_compare(mk: Market, seg: dict, who: str, args) -> dict:
    names = [x.strip() for x in re.split(r",|\bvs\b|\band\b", args.areas) if x.strip()]
    if len(names) != 2:
        raise SystemExit("compare needs exactly two areas or regions, e.g. --areas 'tampines,jurong east'")
    (n1, i1), (n2, i2) = resolve(mk, names[0]), resolve(mk, names[1])
    if set(i1) & set(i2):
        raise SystemExit(f"{n1} and {n2} overlap; compare two separate places")
    t1, t2 = mk.total(i1), mk.total(i2)
    new1, new2 = sum(mk.new12[i] for i in i1), sum(mk.new12[i] for i in i2)
    f1, f2 = sum(mk.filers[i] for i in i1), sum(mk.filers[i] for i in i2)
    o1, o2 = sum(mk.ontime[i] for i in i1), sum(mk.ontime[i] for i in i2)
    fresh = two_prop(new1, t1["base"], new2, t2["base"])
    filing = two_prop(o1, f1, o2, f2)
    approx = any(mk.base[i] and mk.est[i] / mk.base[i] > 0.1 for i in i1 + i2)
    rows = [{"measure": MEASURES[k][0], "a": fmt(k, t1[k]), "b": fmt(k, t2[k])}
            for k in ("base", "addressable", "density", "growth", "age", "ontime", "accounts", "whitespace")]
    rows.insert(3, {"measure": "Registered in the last 12 months", "a": f"{fresh['rates'][0]}%" if "rates" in fresh else "-",
                    "b": f"{fresh['rates'][1]}%" if "rates" in fresh else "-"})

    def say(res: dict, what: str) -> str:
        v = res["verdict"]
        ptxt = "p < 0.001" if res.get("p", 1) < 0.001 else f"p {res.get('p')}"
        if v == "too-few":
            return f"Too few companies to tell whether {what} differs."
        a, b = res["rates"]
        if v == "no-difference":
            return f"{what.capitalize()}: {a}% against {b}%, within noise ({ptxt})."
        lead = n1 if v == "higher" else n2
        return f"{what.capitalize()}: {a}% against {b}%; {lead} is clearly higher ({ptxt})."
    bigger = n1 if t1["base"] >= t2["base"] else n2
    summary = [f"{bigger} is bigger: {'about ' if approx else ''}{max(t1['base'], t2['base']):,} {seg['noun']} against "
               f"{min(t1['base'], t2['base']):,}.",
               say(fresh, "the share registered in the last 12 months"), say(filing, "filing on time")]
    ids = [mk.geo.areas[i]["id"] for i in i1 + i2]
    c1, c2 = (mk.geo.areas[max(i1, key=lambda i: mk.base[i])]["id"], mk.geo.areas[max(i2, key=lambda i: mk.base[i])]["id"])
    arc = [{"from": c1, "to": c2, "label": {"higher": f"{n1} higher", "lower": f"{n2} higher"}.get(fresh["verdict"], "no real difference"),
            "verdict": fresh["verdict"]}]
    parts = [("compare", ca.rows_section(f"{n1} and {n2}: {seg['noun']}", [("measure", "Measure"), ("a", n1), ("b", n2)], rows,
                                         next=[{"label": f"Size the market in {n1}", "prompt": f"Size the IT Care market for {seg['noun']} in {n1}"},
                                               {"label": "Where is the whitespace?", "prompt": f"Where is the whitespace for {seg['noun']} on the map?"}])),
             ("map", scene(mk, seg, args.height or "base", args.colour or colour_for(mk, "growth"), ids, "frame-focus", [], arcs=arc)),
             ("fresh", stat_section("New registrations, last 12 months", fresh, summary[1])),
             ("filing", stat_section("Filing on time", filing, summary[2]))]
    return ca.spec_of(f"{n1} vs {n2}: {seg['noun']}", summary, parts)


def products(root: Path) -> dict[str, dict]:
    out = {}
    for f in sorted((root / "knowledge" / "products").glob("*.yaml")):
        d = mc.load_yaml(f, {}) or {}
        if d.get("id"):
            out[d["id"]] = d
    return out


def win_rate(root: Path) -> dict:
    """Our own SG record: accounts handed over (won) over accounts contacted or later. Wilson 80% interval."""
    touched = won = 0
    for page in mc.iter_pages("account", root):
        m = page.meta or {}
        if mc.norm(m.get("market")).upper() != "SG":
            continue
        st = mc.norm(m.get("stage"))
        if st in TOUCHED or st in ("nurture", "closed_lost"):
            touched += 1
            won += st in CUSTOMER
    if touched < 30:
        return {"method": "won / contacted, our SG accounts", "n": touched, "verdict": "too-few"}
    lo, hi = wilson(won, touched, Z80)
    return {"method": "won / contacted, our SG accounts; Wilson 80% interval", "n": touched, "value": round(won / touched, 4),
            "ci": [round(lo, 4), round(hi, 4)], "verdict": "ok"}


def q_size(mk: Market, seg: dict, who: str, args) -> dict:
    cat = products(mk.ctx.root)
    pids = list(cat) if args.product == "bundle" else [args.product]
    if any(p not in cat for p in pids):
        raise SystemExit(f"unknown product `{args.product}`; one of: {', '.join(cat)} or bundle")
    industry = args.segment or ""
    value, fits, skipped = 0.0, 0.0, []
    for pid in pids:
        d = cat[pid]
        v = float(((d.get("typical_value") or {}).get("SG")) or 0)
        if "SG" not in mc.as_list(d.get("available_in")) or not v:
            skipped.append(f"{d.get('name', pid)} (not sold in SG)")
            continue
        ind = mc.as_list((d.get("fits") or {}).get("industries"))
        if ind and industry not in ind:
            skipped.append(f"{d.get('name', pid)} (does not fit {seg['noun']})")
            value += v
            continue
        value += v
        fits += v
    label = "the bundle" if args.product == "bundle" else cat[pids[0]].get("name", pids[0])
    idx = list(range(len(mk.geo.areas)))
    where = "Singapore"
    if args.area:
        where, idx = resolve(mk, args.area)
    t = mk.total(None if not args.area else idx)
    tam, sam = t["base"] * value, t["addressable"] * fits
    wr = win_rate(mk.ctx.root)
    som = None if wr["verdict"] != "ok" else [round(sam * wr["ci"][0]), round(sam * wr["value"]), round(sam * wr["ci"][1])]
    extra = {a["id"]: {"tam": round(mk.int_base[i] * value), "sam": round(mk.int_addr[i] * fits)} for i, a in enumerate(mk.geo.areas)}
    regions = []
    for r in mk.geo.regions.values():
        ri = [mk.geo.index[a] for a in r["areas"]]
        regions.append({"label": r["name"], "value": round(sum(mk.int_addr[i] for i in ri) * fits)})
    regions.sort(key=lambda x: -x["value"])
    focus = [mk.geo.areas[i]["id"] for i in idx] if args.area else []
    items = [{"key": "tam", "label": "Market size (TAM)", "value": round(tam), "unit": "S$ / yr", "status": "neutral",
              "note": f"{t['base']:,} live × S${value:,.0f}"},
             {"key": "sam", "label": "Serviceable (SAM)", "value": round(sam), "unit": "S$ / yr", "status": "neutral",
              "note": f"{t['addressable']:,} addressable × S${fits:,.0f}"},
             {"key": "som", "label": "Obtainable (SOM)", "value": som[1] if som else None, "unit": "S$ / yr", "status": "neutral",
              "note": f"{money(som[0])}–{money(som[2])} at our win rate" if som else
                      f"not enough history: {wr['n']} SG accounts contacted, need 30"}]
    summary = [f"{label} for {seg['noun']} in {where}: about {money(tam)} a year in total; {money(sam)} is serviceable.",
               (f"At our win rate that is about {money(som[0])} to {money(som[2])} a year." if som else
                "Too little sales history to estimate what we could win (SOM)."),
               f"Inputs: {t['base']:,} live, {t['addressable']:,} addressable, S${value:,.0f} a year per customer "
               f"(knowledge/products)."]
    if skipped:
        summary.append("Not counted as serviceable: " + "; ".join(skipped) + ".")
    parts = [("overview", ca.section("metrics", f"{label}: market size, {where}", subtitle=f"ACRA data as of {mk.ctx.as_of}",
                                     items=items)),
             ("map", scene(mk, seg, "sam" if fits else "tam", args.colour or "density", focus, "frame-focus" if focus else "island",
                           [], extra=extra)),
             ("regions", ca.series("Serviceable market by region (S$ a year)", "category", regions, unit="S$")),
             ("win", stat_section("Our win rate", wr, summary[1]))]
    return ca.spec_of(f"Market size: {label}, {seg['noun']}, {where}", summary, parts)


def gi_star(mk: Market, vals: list[float]) -> list[float | None]:
    nb = mk.geo.geo.get("neighbours") or {}
    n = len(vals)
    xbar = sum(vals) / n
    s = math.sqrt(sum(v * v for v in vals) / n - xbar * xbar)
    out: list[float | None] = []
    for i, a in enumerate(mk.geo.areas):
        js = [i] + [mk.geo.index[b] for b in nb.get(a["id"], [])]
        w = len(js)
        if w < 2 or not s:
            out.append(None)
            continue
        num = sum(vals[j] for j in js) - xbar * w
        den = s * math.sqrt((n * w - w * w) / (n - 1))
        out.append(round(num / den, 2) if den else None)
    return out


def q_stats(mk: Market, seg: dict, who: str, args) -> dict:
    n_areas = len(mk.geo.areas)
    vals = [mk.values(i) for i in range(n_areas)]
    ids = [a["id"] for a in mk.geo.areas]
    land = [i for i in range(n_areas) if mk.geo.areas[i]["area_km2"] >= 0.05]
    test = args.test
    extra, focus, halos, colour, height = None, [], [], args.colour or "density", args.height or "base"
    if test == "outliers":
        xs = [(i, vals[i]["density"]) for i in land if vals[i]["density"] is not None and mk.int_base[i] >= MIN_AREA]
        med = statistics.median(v for _, v in xs)
        mad = statistics.median(abs(v - med) for _, v in xs) * 1.4826
        z = {i: (v - med) / mad if mad else 0.0 for i, v in xs}
        out = sorted((i for i in z if abs(z[i]) > 2.5), key=lambda i: -abs(z[i]))
        focus = [ids[i] for i in out[:6]]
        names = ", ".join(mk.geo.areas[i]["name"] for i in out[:4])
        res = {"method": "robust z-score of density (median and MAD), |z| > 2.5", "n": len(xs), "value": len(out),
               "verdict": "found" if out else "none"}
        text = (f"{len(out)} area{'s stand' if len(out) != 1 else ' stands'} out on density: {names}." if out
                else "No area stands out on density.")
        rows = [{"area": mk.geo.areas[i]["name"], "density": vals[i]["density"], "z": round(z[i], 1)} for i in out]
        table = ca.rows_section("Areas that stand out", [("area", "Area"), ("density", "Companies per km²", True), ("z", "Robust z", True)], rows)
    elif test == "concentration":
        total = sum(mk.int_base) or 1
        shares = sorted((mk.int_base[i] / total for i in range(n_areas)), reverse=True)
        top5 = sum(shares[:5])
        hhi = sum(x * x for x in shares) * 10000
        order = ranked(mk, "base")[:5]
        focus = [ids[i] for i in order]
        level = "concentrated" if hhi >= 1500 else "moderately concentrated" if hhi >= 1000 else "spread out"
        res = {"method": "top-5 share and Herfindahl index over the 55 areas", "n": total, "value": round(100 * top5, 1),
               "hhi": round(hhi), "verdict": level}
        text = f"Fairly {level}: the top five areas hold {100 * top5:.0f}% (Herfindahl {hhi:,.0f})." if level != "spread out" \
            else f"Spread out: the top five areas hold {100 * top5:.0f}% (Herfindahl {hhi:,.0f})."
        table = ca.rows_section("Top five areas", [("area", "Area"), ("base", "Live companies", True), ("share", "Share %", True)],
                                [{"area": mk.geo.areas[i]["name"], "base": mk.int_base[i], "share": round(100 * mk.int_base[i] / total, 1)} for i in order])
    elif test == "hotspots":
        dens = [float(vals[i]["density"] or 0) for i in range(n_areas)]
        g = gi_star(mk, dens)
        extra = {ids[i]: {"hotspot": g[i]} for i in range(n_areas)}
        hot = sorted((i for i in range(n_areas) if g[i] is not None and g[i] > 1.96), key=lambda i: -g[i])
        cold = sorted((i for i in range(n_areas) if g[i] is not None and g[i] < -1.96), key=lambda i: g[i])
        colour = "hotspot"
        focus = [ids[i] for i in hot[:8]]
        res = {"method": "Getis-Ord Gi* on density, queen contiguity (areas that touch), |z| > 1.96", "n": n_areas,
               "value": len(hot), "cold": len(cold), "verdict": "found" if hot else "none"}
        text = (f"Hot spot of {seg['noun']} around {', '.join(mk.geo.areas[i]['name'] for i in hot[:3])}." if hot
                else "No significant hot spot.") + (f" Cold: {', '.join(mk.geo.areas[i]['name'] for i in cold[:2])}." if cold else "")
        table = ca.rows_section("Hot and cold spots", [("area", "Area"), ("z", "Gi* z", True), ("kind", "Kind")],
                                [{"area": mk.geo.areas[i]["name"], "z": g[i], "kind": "hot"} for i in hot]
                                + [{"area": mk.geo.areas[i]["name"], "z": g[i], "kind": "cold"} for i in cold])
    elif test == "trend":
        idx = list(range(n_areas))
        where = "Singapore"
        if args.area:
            where, idx = resolve(mk, args.area)
            focus = [ids[i] for i in idx]
        last = mk.ctx.as_of.year - 1                                     # complete years only
        pts = [(y, sum(mk.years[i].get(y, 0.0) for i in idx)) for y in range(last - 9, last + 1)]
        res = theil_sen(pts)
        if res["verdict"] == "too-few":
            text = "Too few years to tell a trend."
        else:
            text = {"rising": f"Rising by about {abs(res['value']):,.0f} new {seg['noun']} a year in {where} since {pts[0][0]}.",
                    "falling": f"Falling by about {abs(res['value']):,.0f} new {seg['noun']} a year in {where} since {pts[0][0]}.",
                    "flat": f"No clear trend in new {seg['noun']} in {where} since {pts[0][0]}."}[res["verdict"]]
        res["note"] = "registrations of companies still live; older years undercount closed companies"
        table = ca.series(f"New registrations per year, {where}", "time", [{"label": str(y), "value": round(v)} for y, v in pts])
    else:   # correlate
        x, y = args.x, args.y
        pairs = [(vals[i][x], vals[i][y]) for i in land if vals[i][x] is not None and vals[i][y] is not None
                 and mk.int_base[i] >= MIN_AREA]
        res = spearman([a for a, _ in pairs], [b for _, b in pairs])
        res.update({"x": x, "y": y})
        if res["verdict"] == "too-few":
            text = "Too few areas with both values to tell."
        else:
            link = {"strong": "A strong", "moderate": "A moderate", "weak": "Only a weak"}[res["strength"]]
            direction = "" if res["value"] >= 0 else " inverse"
            text = (f"{link}{direction} link between {MEASURES[x][0].lower()} and {MEASURES[y][0].lower()} "
                    f"(rho {res['value']}), {'unlikely to be chance' if res['verdict'] == 'real' else 'and it could be chance'}. "
                    "A link is not a cause.")
        height, colour = (x if x in ("base", "addressable", "density", "whitespace", "accounts") else "base"), y
        table = ca.rows_section("Areas compared", [("area", "Area"), ("x", MEASURES[x][0], True), ("y", MEASURES[y][0], True)],
                                [{"area": mk.geo.areas[i]["name"], "x": vals[i][x], "y": vals[i][y]} for i in land
                                 if vals[i][x] is not None and vals[i][y] is not None and mk.int_base[i] >= MIN_AREA])
    title = {"outliers": "Areas that stand out", "concentration": "How concentrated is the market",
             "hotspots": "Hot spots", "trend": "Trend in new registrations", "correlate": "Do two measures move together"}[test]
    parts = [("stat", stat_section(title, res, text)),
             ("map", scene(mk, seg, height, colour, focus, "frame-focus" if focus else "island", halos, extra=extra)),
             ("detail", table)]
    return ca.spec_of(f"{title}: {seg['noun']}", [text], parts)


def q_tour(mk: Market, seg: dict, who: str, args) -> dict:
    """The Market Tour (spec §2, §6.4): five stops, each one sentence with numbers from this script."""
    ids = [a["id"] for a in mk.geo.areas]
    t = mk.total()
    vals = [mk.values(i) for i in range(len(ids))]
    colour = colour_for(mk, "growth")
    stops = []
    regions = sorted(mk.geo.regions.values(), key=lambda r: -sum(mk.int_base[mk.geo.index[a]] for a in r["areas"]))
    big = regions[0]
    big_n = sum(mk.int_base[mk.geo.index[a]] for a in big["areas"])
    stops.append({"title": "The whole island", "camera": "island", "focus": [], "height": "base", "colour": colour, "halos": [],
                  "lens": "size", "figure": {"value": t["base"], "label": seg["noun"]},
                  "text": f"Singapore has {t['base']:,} {seg['noun']}; the {big['name']} region holds the most, {big_n:,}."})
    dense = sorted((i for i in range(len(ids)) if vals[i]["density"] is not None and mk.int_base[i] >= 30),
                   key=lambda i: (-vals[i]["density"], ids[i]))[:3]
    if dense:
        nm = [mk.geo.areas[i]["name"] for i in dense]
        share = round(100 * sum(mk.int_base[i] for i in dense) / max(1, t["base"]))
        land_all = sum(x["area_km2"] or 0 for x in mk.geo.areas)
        land = 100 * sum(mk.geo.areas[i]["area_km2"] or 0 for i in dense) / max(1e-9, land_all)
        land_txt = f"{land:.0f}%" if land >= 1 else "under 1%"
        stops.append({"title": "Where they cluster", "camera": "frame-focus", "focus": [ids[i] for i in dense], "height": "base",
                      "colour": "density", "halos": [], "lens": "heat",
                      "figure": {"value": round(vals[dense[0]]["density"]), "label": f"per km² in {nm[0]}"},
                      "text": f"They cluster in {', '.join(nm[:-1])} and {nm[-1]}: {share}% of all {seg['noun']} "
                              f"on {land_txt} of the land."})
    lead = max(big["areas"], key=lambda a: mk.int_base[mk.geo.index[a]])
    stops.append({"title": f"The {big['name']} region", "camera": "frame-focus", "focus": list(big["areas"]), "height": "base",
                  "colour": colour, "halos": [], "lens": "size", "figure": {"value": big_n, "label": f"in the {big['name']} region"},
                  "text": f"The {big['name']} region: {big_n:,} {seg['noun']} across {len(big['areas'])} planning areas; "
                          f"the biggest is {mk.geo.areas[mk.geo.index[lead]]['name']} with {mk.int_base[mk.geo.index[lead]]:,}."})
    grow = [i for i in range(len(ids)) if vals[i]["growth"] is not None and mk.int_base[i] >= 30]
    if grow:
        g = max(grow, key=lambda i: (vals[i]["growth"], ids[i]))
        word = "up" if vals[g]["growth"] >= 0 else "down"
        stops.append({"title": "Fastest growing", "camera": "frame-focus", "focus": [ids[g]], "height": "base", "colour": "growth",
                      "halos": [], "lens": "momentum", "figure": {"value": vals[g]["growth"], "unit": "%", "label": f"new registrations, {mk.geo.areas[g]['name']}"},
                      "text": f"Fastest growing: {mk.geo.areas[g]['name']}, new registrations {word} "
                                           f"{abs(vals[g]['growth']):g}% on the year before, from {mk.int_base[g]:,} {seg['noun']}."})
    else:
        d = max((i for i in range(len(ids)) if vals[i]["density"] is not None), key=lambda i: (vals[i]["density"], ids[i]))
        stops.append({"title": "Densest", "camera": "frame-focus", "focus": [ids[d]], "height": "base", "colour": "density", "halos": [], "lens": "heat",
                      "figure": {"value": round(vals[d]["density"]), "label": f"per km² in {mk.geo.areas[d]['name']}"},
                      "text": f"Densest: {mk.geo.areas[d]['name']}, {vals[d]['density']:,.0f} {seg['noun']} per square kilometre."})
    ws = ranked(mk, "whitespace")
    if ws:
        w = ws[0]
        stops.append({"title": "Biggest whitespace", "camera": "frame-focus", "focus": [ids[w]], "height": "whitespace",
                      "colour": colour, "halos": [ids[i] for i in ws[:3]], "lens": "opportunity",
                      "figure": {"value": vals[w]["whitespace"], "label": f"not yet contacted in {mk.geo.areas[w]['name']}"},
                      "text": f"Biggest whitespace: {mk.geo.areas[w]['name']}, about {vals[w]['whitespace']:,} addressable "
                              f"{seg['noun']} we have not contacted."})
    def score(i: int) -> float:
        return vals[i]["whitespace"] * (1 + max(0.0, vals[i]["growth"] or 0.0) / 100)
    pick = sorted((i for i in range(len(ids)) if mk.int_base[i] >= 30 and vals[i]["whitespace"] > 0),
                  key=lambda i: (-score(i), ids[i]))[:3]
    if pick:
        names = [mk.geo.areas[i]["name"] for i in pick]
        listed = ", ".join(names[:-1]) + (" and " if len(names) > 1 else "") + names[-1]
        stops.append({"title": "Where to look next", "camera": "frame-focus", "focus": [ids[i] for i in pick], "height": "whitespace",
                      "colour": colour, "halos": [ids[i] for i in pick], "lens": "opportunity",
                      "figure": {"value": sum(vals[i]["whitespace"] for i in pick), "label": "whitespace across the three"},
                      "text": f"Where to look next: {listed}. Large addressable bases"
                              f"{', still growing' if any((vals[i]['growth'] or 0) > 0 for i in pick) else ''}, and few of our accounts.",
                      "rule": "ranked by whitespace x (1 + growth, when positive); areas with 30+ companies"})
        lead_area = mk.geo.areas[pick[0]]["name"]
        lspec = q_leads(mk, seg, who, SimpleNamespace(area=lead_area, top=25, height=None, colour=None, save=False), mk.rows)
        lf = {f["key"]: f["n"] for f in lspec["leads"]["funnel"]}
        stops.append({"title": "From map to leads", "camera": "frame-focus", "focus": [ids[pick[0]]], "height": "whitespace",
                      "colour": colour, "halos": [ids[pick[0]]], "lens": "opportunity", "leads": {"area": lead_area},
                      "figure": {"value": lf["shortlist"], "label": f"best-fit leads in {lead_area}"},
                      "text": f"Start with {lead_area}: {lf['new']:,} of its {lf['area']:,} {seg['noun']} are addressable, "
                              f"on their own premises and new to us. Here are the best {lf['shortlist']}."})
    parts = [("map", scene(mk, seg, "base", colour, [], "island", [], story=stops)),
             ("stops", ca.rows_section("Tour stops", [("stop", "Stop"), ("text", "What Sales Mama says")],
                                       [{"stop": s["title"], "text": s["text"]} for s in stops],
                                       next=[{"label": "Where is the whitespace?", "prompt": f"Where is the whitespace for {seg['noun']} on the map?"},
                                             {"label": "Size the IT Care market", "prompt": f"Size the IT Care market for {seg['noun']}"}]))]
    return ca.spec_of(f"Market tour: {seg['noun']}", [s["text"] for s in stops], parts)


# ----------------------------------------------------------------------------
# From the map to leads: narrow one area down to a shortlist (spec §2, insight -> action)
# ----------------------------------------------------------------------------
LEAD_FIELDS = ("name", "reg_id", "reg_type", "market", "industry", "city", "employees", "domain", "ssic",
               "ssic_desc", "registered", "annual_return", "officers", "rank", "why", "source")


def lead_score(ctx: ca.Ctx, r: dict, exact: bool) -> tuple[int, list[str]]:
    """0-100 from registry facts only (no vendor data): track record (25), team (20), own unit (10), filings (10),
    a recent annual return (5), audited (10), GeBIZ supplier (10), BCA contractor (5), building located (5).
    Years and officers grow on a log scale, so a 20-year firm beats a 10-year one without swamping the rest."""
    years = ca.age_years(ctx, r) or 0.0
    officers = int(r.get("officers") or 0)
    sig, pts = [f"{years:.0f} yrs", f"{officers} officer{'s' if officers != 1 else ''}"], 0.0
    pts += 25 * min(1.0, math.log1p(years) / math.log1p(25))
    pts += 20 * min(1.0, math.log1p(officers) / math.log1p(10))
    if r.get("level") or r.get("unit"):
        pts += 10; sig.append("own unit")
    if ca.files_on_time(ctx, r):
        pts += 10; sig.append("files on time")
        ar = mc.to_date(r.get("ar_date"))
        if ar and (ctx.as_of - ar).days <= 183:
            pts += 5; sig.append("annual return < 6 months")
    if r.get("auditors"):
        pts += 10; sig.append("audited")
    if r.get("name_norm") in ctx.gebiz:
        pts += 10; sig.append("GeBIZ supplier")
    if str(r.get("uen")) in ctx.bca:
        pts += 5; sig.append("BCA contractor")
    if exact:
        pts += 5; sig.append("building located")
    return round(min(100.0, pts)), sig


def q_leads(mk: Market, seg: dict, who: str, args, rows: list[dict]) -> dict:
    """Narrow one planning area or region to a ranked shortlist: in the area -> addressable -> own premises ->
    not yet ours -> the top N by a registry-only fit score. Read-only unless --save."""
    hit = mk.geo.find(args.area or "")
    if not hit:
        raise SystemExit(f"no planning area or region matches “{args.area}”")
    kind, ids = hit
    idset = {mk.geo.index[a] for a in ids}
    name = (mk.geo.regions[mk.geo.areas[next(iter(idset))]["region"]]["name"] + " region") if kind == "region" \
        else mk.geo.areas[next(iter(idset))]["name"]
    ctx, shared = mk.ctx, int(mk.ctx.f.get("shared_address_warn", 20))
    accounts = our_accounts(mk.ctx.root, "*")
    top_n = max(1, min(50, int(args.top or 25)))
    steps = {"area": 0, "addressable": 0, "premises": 0, "new": 0}
    cands = []
    for r in rows:
        weights, how = mk.geo.place(r.get("postal"))
        if not weights:
            continue
        i, w = max(weights, key=lambda iw: iw[1])
        if i not in idset or (how != "exact" and w < 0.5):
            continue
        steps["area"] += 1
        age = ca.age_years(ctx, r)
        if ca.is_home(ctx, r) or str(r.get("ssic") or "").startswith("70") or age is None or age < 1 \
                or ca.files_on_time(ctx, r) is False:
            continue
        steps["addressable"] += 1
        if r.get("postal") in mk.hub_codes or int(r.get("same_addr") or 0) >= shared:
            continue
        steps["premises"] += 1
        if str(r["uen"]).upper() in accounts:
            continue
        steps["new"] += 1
        xy = mk.geo.coord(r.get("postal")) if how == "exact" else None
        score, sig = lead_score(ctx, r, xy is not None)
        cands.append({"uen": r["uen"], "name": r["name"], "ssic": r.get("ssic") or "", "ssic_desc": (r.get("ssic_desc") or "").title(),
                      "registered": r.get("reg_date") or "", "annual_return": r.get("ar_date") or "", "officers": int(r.get("officers") or 0),
                      "postal": str(r.get("postal") or ""), "area": mk.geo.areas[i]["id"], "area_name": mk.geo.areas[i]["name"],
                      "score": score, "signals": sig, "approx": how != "exact",
                      **({"lon": round(xy[0], 6), "lat": round(xy[1], 6)} if xy else {})})
    cands.sort(key=lambda c: (-c["score"], c["name"]))
    short = cands[:top_n]
    for k, c in enumerate(short):
        c["rank"] = k + 1
    funnel = [
        {"key": "area", "label": f"{seg['noun'][:1].upper()}{seg['noun'][1:]} in {name}", "n": steps["area"],
         "note": "live, registered address in the area"},
        {"key": "addressable", "label": "Addressable", "n": steps["addressable"],
         "note": "not home-based or a holding company, 1+ year old, filing on time"},
        {"key": "premises", "label": "Own premises", "n": steps["premises"],
         "note": f"not at a registration hub ({HUB}+ companies) or a {shared}+ shared address"},
        {"key": "new", "label": "Not yet ours", "n": steps["new"], "note": "no account page for this UEN"},
        {"key": "shortlist", "label": "Shortlist", "n": len(short), "note": "best fit score first"},
    ]
    avg = round(sum(c["score"] for c in short) / len(short)) if short else 0
    summary = [f"{name}: {len(short)} best-fit leads from {steps['area']:,} {seg['noun']}"
               f" ({steps['new']:,} addressable with their own premises and not yet ours)."]
    if short:
        summary.append(f"Top: {short[0]['name'].title()} (fit {short[0]['score']}); average fit of the shortlist {avg}.")
    sc = scene(mk, seg, args.height or "whitespace", args.colour or colour_for(mk, "growth"), ids, "frame-focus", ids[:5])
    parts = [("map", sc),
             ("shortlist", ca.rows_section(f"Leads in {name}", [("rank", "#"), ("name", "Company"), ("ssic_desc", "Activity"),
                                                              ("score", "Fit", True), ("why", "Why")],
                                           [{"rank": c["rank"], "name": c["name"], "ssic_desc": c["ssic_desc"], "score": c["score"],
                                             "why": "; ".join(c["signals"])} for c in short]))]
    spec = ca.spec_of(f"Leads in {name}: {seg['noun']}", summary, parts)
    spec["leads"] = {"area": name, "area_ids": ids, "segment": seg["id"], "noun": seg["noun"], "funnel": funnel, "rows": short,
                     "score_rule": "fit 0-100 from the registry: years (25) and officers (20) on a log scale, own unit (10), "
                                   "files on time (10), annual return < 6 months (5), audited (10), GeBIZ supplier (10), "
                                   "BCA contractor (5), building located (5)"}
    if getattr(args, "save", False) and short:
        import csv
        slug = re.sub(r"[^a-z0-9]+", "-", f"{name}-{seg['id']}".lower()).strip("-")
        path = mk.ctx.root / "company-check" / "leads" / f"{mc.today().isoformat()}-{slug}-leads.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as fh:
            wr = csv.DictWriter(fh, fieldnames=list(LEAD_FIELDS))
            wr.writeheader()
            for c in short:
                wr.writerow({"name": c["name"], "reg_id": c["uen"], "reg_type": "uen", "market": "SG", "industry": seg["id"],
                             "city": "Singapore", "employees": "", "domain": "", "ssic": c["ssic"], "ssic_desc": c["ssic_desc"],
                             "registered": c["registered"], "annual_return": c["annual_return"], "officers": c["officers"],
                             "rank": c["score"], "why": "; ".join(c["signals"]) + f"; {c['area_name']}", "source": "map-leads"})
        spec["leads"]["saved"] = mc.rel_posix(path, mk.ctx.root)
        summary.append(f"Saved to {spec['leads']['saved']}: copy it to raw/lists/ and run /mama-ingest.")
    return spec


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Singapore market questions as data for the 3D Insights scene.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    o = sub.add_parser("overview", help="the whole island: regions, biggest areas, headline metrics")
    a = sub.add_parser("area", help="one planning area or region")
    a.add_argument("--area", required=True, help="planning area or region, e.g. tampines, 'jurong east', east")
    r = sub.add_parser("rank", help="planning areas ranked by a measure")
    r.add_argument("--by", choices=[k for k in MEASURES if k != "customers"], default="base")
    r.add_argument("--top", type=int, default=10)
    c = sub.add_parser("compare", help="two planning areas or regions side by side, with tests")
    c.add_argument("--areas", required=True, help="two places, e.g. 'tampines,jurong east' or 'east,west'")
    z = sub.add_parser("size", help="market size (TAM, SAM, SOM) for a product")
    z.add_argument("--product", required=True, help="it-care | cloud-phone | managed-wifi | bundle")
    z.add_argument("--area", help="limit to a planning area or region")
    t = sub.add_parser("stats", help="outliers, concentration, hot spots, trend or a correlation")
    t.add_argument("--test", required=True, choices=["outliers", "concentration", "hotspots", "trend", "correlate"])
    t.add_argument("--area", help="trend: a planning area or region")
    t.add_argument("--x", default="density", choices=["base", "addressable", "density", "growth", "age", "ontime", "hubs", "whitespace"])
    t.add_argument("--y", default="growth", choices=["base", "addressable", "density", "growth", "age", "ontime", "hubs", "whitespace"])
    tour = sub.add_parser("tour", help="the Market Tour: chapters from the island to the leads")
    ld = sub.add_parser("leads", help="narrow one planning area or region down to a ranked lead shortlist")
    ld.add_argument("--area", required=True, help="planning area or region")
    ld.add_argument("--top", type=int, default=25, help="shortlist size (max 50)")
    ld.add_argument("--save", action="store_true", help="write company-check/leads/<date>-<area>-<segment>-leads.csv")
    gq = sub.add_parser("geocode", help="building-level positions: --seed from open data, or OneMap for a segment (opt-in)")
    gq.add_argument("--seed", action="store_true", help="cache the open-data points (no network)")
    gq.add_argument("--limit", type=int, default=2000, help="OneMap look-ups in this run (resumable)")
    gq.add_argument("--dry-run", action="store_true", help="only count what would be looked up")
    gq.add_argument("--segment"); gq.add_argument("--ssic")
    for p in (o, a, r, c, z, t, tour, ld):
        p.add_argument("--segment", help="ICP industry (knowledge/icp.md), e.g. clinics")
        p.add_argument("--ssic", help="SSIC code prefix, e.g. 86")
        p.add_argument("--owner", default="me", help="me (default) | team (manager only) | <rep id>")
        p.add_argument("--height", choices=list(MEASURES), help="measure for tower height")
        p.add_argument("--colour", choices=list(MEASURES), help="measure for tower colour")
        p.add_argument("--exclude-hubs", action="store_true", help=f"leave out postal codes with {HUB}+ registrations")
        p.add_argument("--json", action="store_true", help="print JSON (the default)")
        p.add_argument("--out", help="also save the data (e.g. company-check/reports/map-<slug>.json)")
    args = ap.parse_args(argv)
    mc.setup_stdout()
    if mc.yaml is None:
        print(mc.YAML_MISSING)
        return 1
    root = mc.repo_root()
    if not (root / "company-check" / "data" / "registry.sqlite").is_file():
        print("No registry index: run `python3 scripts/registry_data.py refresh` first (company-check/README.md).")
        return 1
    ctx = ca.Ctx(root)
    if args.cmd == "geocode":
        if args.seed:
            res = gc.seed(root)
        else:
            seg, rows = segment_of(ctx, SimpleNamespace(segment=args.segment, ssic=args.ssic))
            res = gc.geocode(root, [re.sub(r"\D", "", str(r.get("postal") or "")).zfill(6) for r in rows if r.get("postal")],
                             args.limit, args.dry_run)
            res["segment"] = seg["noun"]
        print(json.dumps(res, indent=2))
        return 0
    geo = Geo(root)
    who, owner = scope(root, args.owner)
    seg, rows = segment_of(ctx, args)
    mk = Market(ctx, geo, rows, our_accounts(root, owner) if owner else {}, args.exclude_hubs)
    if args.cmd == "leads":
        spec = q_leads(mk, seg, who, args, rows)
    else:
        spec = {"overview": q_overview, "area": q_area, "rank": q_rank, "compare": q_compare, "size": q_size,
                "stats": q_stats, "tour": q_tour}[args.cmd](mk, seg, who, args)
    spec["as_of"] = ctx.as_of.isoformat()
    spec["licence"] = ctx.licence() + " " + geo.licence(geo.geo.get("data_date", ""))
    if args.out:
        p = Path(args.out)
        p = p if p.is_absolute() else root / p
        p.parent.mkdir(parents=True, exist_ok=True)
        mc.write_text(p, json.dumps(spec, indent=2, ensure_ascii=False, default=str) + "\n")
        spec["data"] = mc.rel_posix(p, root)
    print(json.dumps(spec, indent=2, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    sys.exit(main())
