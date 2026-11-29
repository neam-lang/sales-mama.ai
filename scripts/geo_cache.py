"""Building-level geocodes for 3D Insights (docs/Sales-Mama-3D-Insights-design-spec.md §4.1, Phase 3D-6).

    python3 scripts/market_map.py geocode --seed                      # from the open-data points (no network)
    python3 scripts/market_map.py geocode --segment clinics [--limit 500] [--dry-run]   # OneMap for the rest

A git-ignored cache, company-check/data/geo.sqlite: postal -> lon, lat, planning area, source. The open-data
points (HDB buildings, CHAS clinics, hawker centres; build_geo.py) seed it with no network. OneMap fills the
rest, opt-in (knowledge/geo/sg_geo.meta.yaml `onemap.enabled`), rate-limited (under 200 a minute), resumable,
and it sends postal codes only, never a company name. Codes OneMap does not know are cached as misses.

OneMap credentials: ~/.config/sales-mama/onemap.json {"token": "..."} or {"email": "...", "password": "..."}
(a token lasts about 3 days; with email and password a fresh one is fetched and saved). Stdlib only.
"""
from __future__ import annotations

import datetime as dt
import json
import math
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import build_geo as bg  # noqa: E402
import mama_common as mc  # noqa: E402

DB = Path("company-check/data/geo.sqlite")
CREDS = Path(os.path.expanduser("~/.config/sales-mama/onemap.json"))
SEARCH = "https://www.onemap.gov.sg/api/common/elastic/search"
TOKEN_URL = "https://www.onemap.gov.sg/api/auth/post/getToken"
UA = "SalesMama/1.0 (3D insights geocoding; postal codes only)"
PER_MINUTE = 180


def connect(root: Path) -> sqlite3.Connection:
    p = root / DB
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(p)
    con.execute("CREATE TABLE IF NOT EXISTS geo (postal TEXT PRIMARY KEY, lon REAL, lat REAL, area TEXT, source TEXT, at TEXT)")
    return con


def load(root: Path) -> dict[str, tuple[float, float, str]]:
    """postal -> (lon, lat, area id) for every cached hit; {} when there is no cache yet."""
    p = root / DB
    if not p.is_file():
        return {}
    con = sqlite3.connect(p)
    try:
        return {r[0]: (r[1], r[2], r[3]) for r in con.execute("SELECT postal, lon, lat, area FROM geo WHERE area IS NOT NULL")}
    except sqlite3.Error:
        return {}
    finally:
        con.close()


class Areas:
    """Point-in-polygon over the 55 planning areas (knowledge/geo outlines)."""
    def __init__(self, root: Path):
        fc = json.loads((root / "knowledge" / "geo" / "sg_planning_areas.geojson").read_text())
        self.items = []
        for f in fc["features"]:
            polys = bg.polygons(f["geometry"])
            self.items.append((f["properties"]["id"], polys, bg.bbox(polys)))

    def find(self, lon: float, lat: float) -> str | None:
        for aid, polys, (x1, y1, x2, y2) in self.items:
            if x1 <= lon <= x2 and y1 <= lat <= y2 and bg.inside(lon, lat, polys):
                return aid
        return None


def seed(root: Path, src: Path | None = None) -> dict:
    """Cache the open-data points (no network). Areas come from the full-resolution index when known."""
    src = src or root / bg.RAW
    pts = bg.load_points(src)
    if not pts:
        raise SystemExit(f"no open-data points in {src}: run `python3 scripts/build_geo.py fetch` first")
    exact = json.loads((root / "knowledge" / "geo" / "sg_postal_geo.json").read_text())
    ids, known = exact["areas"], exact["exact"]
    areas = Areas(root)
    con = connect(root)
    now = mc.now_stamp()
    rows = [(code, round(x, 6), round(y, 6), ids[known[code]] if code in known else areas.find(x, y), "open", now) for code, (x, y) in pts.items()]
    con.executemany("INSERT INTO geo VALUES (?,?,?,?,?,?) ON CONFLICT(postal) DO UPDATE SET lon=excluded.lon, lat=excluded.lat, "
                    "area=excluded.area, source=excluded.source, at=excluded.at WHERE geo.source != 'onemap'", rows)
    con.commit()
    n = con.execute("SELECT COUNT(*) FROM geo").fetchone()[0]
    con.close()
    return {"seeded": len(rows), "cache": n}


# ----------------------------------------------------------------------------
# OneMap (opt-in)
# ----------------------------------------------------------------------------
def enabled(root: Path) -> bool:
    meta = mc.load_yaml(root / "knowledge" / "geo" / "sg_geo.meta.yaml", {}) or {}
    return bool((meta.get("onemap") or {}).get("enabled"))


def _jwt_exp(tok: str) -> float:
    try:
        import base64
        part = tok.split(".")[1]
        return float(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4))).get("exp", 0))
    except Exception:  # noqa: BLE001
        return 0.0


def token() -> str:
    """A valid OneMap token: the saved one while it has an hour left, else a fresh one from email and password."""
    if not CREDS.is_file():
        raise SystemExit(f"OneMap is not set up: put {{\"email\": ..., \"password\": ...}} (or a fresh token) in {CREDS}")
    d = json.loads(CREDS.read_text())
    tok = d.get("token") or ""
    if tok and _jwt_exp(tok) > time.time() + 3600:
        return tok
    if not (d.get("email") and d.get("password")):
        when = dt.datetime.fromtimestamp(_jwt_exp(tok)).isoformat(" ", "minutes") if tok else "never"
        raise SystemExit(f"The OneMap token in {CREDS} has expired ({when}). Add your OneMap email and password there "
                         "so a fresh token is fetched automatically, or paste a new token.")
    req = urllib.request.Request(TOKEN_URL, data=json.dumps({"email": d["email"], "password": d["password"]}).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        res = json.load(r)
    tok = res.get("access_token") or ""
    if not tok:
        raise SystemExit("OneMap did not return a token: check the email and password in " + str(CREDS))
    d["token"] = tok
    CREDS.write_text(json.dumps(d))
    os.chmod(CREDS, 0o600)
    return tok


def onemap_lookup(code: str, tok: str, opener=urllib.request.urlopen) -> tuple[float, float] | None:
    """(lon, lat) of a postal code from OneMap search, or None when OneMap has no match for it."""
    q = urllib.parse.urlencode({"searchVal": code, "returnGeom": "Y", "getAddrDetails": "Y", "pageNum": 1})
    req = urllib.request.Request(f"{SEARCH}?{q}", headers={"Authorization": tok, "User-Agent": UA})
    with opener(req, timeout=30) as r:
        res = json.load(r)
    for hit in res.get("results") or []:
        if str(hit.get("POSTAL", "")).zfill(6) == code and hit.get("LONGITUDE") and hit.get("LATITUDE"):
            return float(hit["LONGITUDE"]), float(hit["LATITUDE"])
    return None


def geocode(root: Path, codes: list[str], limit: int, dry_run: bool = False, lookup=None, sleep=time.sleep) -> dict:
    """Look up codes not yet cached (hits and misses both cached), at most `limit`, under PER_MINUTE a minute."""
    con = connect(root)
    have = {r[0] for r in con.execute("SELECT postal FROM geo")}
    todo = sorted({c for c in codes if re.fullmatch(r"\d{6}", c) and c not in have})
    res = {"wanted": len(set(codes)), "cached": len(set(codes) & have), "todo": len(todo), "looked_up": 0, "found": 0, "missing": 0}
    if dry_run or not todo:
        con.close()
        return res
    if lookup is None:
        if not enabled(root):
            con.close()
            raise SystemExit("OneMap geocoding is switched off: set `onemap: {enabled: true}` in knowledge/geo/sg_geo.meta.yaml "
                             "(manager decision D2) to send postal codes to OneMap.")
        tok = token()
        lookup = lambda c: onemap_lookup(c, tok)  # noqa: E731
    areas = Areas(root)
    gap = 60.0 / PER_MINUTE
    for code in todo[:limit]:
        t = time.monotonic()
        try:
            hit = lookup(code)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                sleep(30)
                continue
            if e.code in (401, 403):
                con.close()
                raise SystemExit("OneMap refused the token (expired or wrong); see " + str(CREDS))
            raise
        now = mc.now_stamp()
        if hit:
            con.execute("INSERT OR REPLACE INTO geo VALUES (?,?,?,?,?,?)", (code, round(hit[0], 6), round(hit[1], 6), areas.find(*hit), "onemap", now))
            res["found"] += 1
        else:
            con.execute("INSERT OR REPLACE INTO geo VALUES (?,?,?,?,?,?)", (code, None, None, None, "miss", now))
            res["missing"] += 1
        res["looked_up"] += 1
        if res["looked_up"] % 50 == 0:
            con.commit()
            print(f"  {res['looked_up']:,}/{min(limit, len(todo)):,} looked up", file=sys.stderr)
        wait = gap - (time.monotonic() - t)
        if wait > 0:
            sleep(wait)
    con.commit()
    con.close()
    res["left"] = max(0, len(todo) - res["looked_up"])
    return res


# ----------------------------------------------------------------------------
# Hexagon bins (spec §6.2): ~300 m cells, at least 5 companies each
# ----------------------------------------------------------------------------
LON0, LAT0 = 103.82, 1.35
KX, KY = 111320 * math.cos(math.radians(LAT0)), 110574.0


def hexbin(points: list[tuple[float, float]], radius_m: float = 175.0, min_n: int = 5) -> list[list]:
    """[[lon, lat, n], …] for pointy-top hexagons of the given radius; cells under min_n are dropped."""
    cells: dict[tuple[int, int], int] = {}
    for lon, lat in points:
        x, y = (lon - LON0) * KX, (lat - LAT0) * KY
        q, r = (math.sqrt(3) / 3 * x - y / 3) / radius_m, (2 / 3 * y) / radius_m
        cx, cz = q, r
        cy = -cx - cz
        rx, ry, rz = round(cx), round(cy), round(cz)
        dx, dy, dz = abs(rx - cx), abs(ry - cy), abs(rz - cz)
        if dx > dy and dx > dz:
            rx = -ry - rz
        elif dy <= dz:
            rz = -rx - ry
        cells[(rx, rz)] = cells.get((rx, rz), 0) + 1
    out = []
    for (q, r), n in sorted(cells.items()):
        if n < min_n:
            continue
        x = radius_m * (math.sqrt(3) * q + math.sqrt(3) / 2 * r)
        y = radius_m * 1.5 * r
        out.append([round(LON0 + x / KX, 5), round(LAT0 + y / KY, 5), n])
    return out
