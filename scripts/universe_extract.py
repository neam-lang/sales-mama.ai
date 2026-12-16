"""Extract company detail for a list of UENs from an acra_analysis_universe checkout (read-only).

    <universe>/.venv/bin/python -I scripts/universe_extract.py --universe <dir> --file uens.csv \
        --out raw/company-data/<date>-acra-universe-<n>.csv

Needs duckdb (the universe repo's own venv has it; Sales Mama's scripts don't). Writes:
- the CSV: one row per input UEN found, core ACRA columns prefixed `acra_`, plus MyCareersFuture (`mcf_`)
  and web-presence (`web_`) values. Blank = not in the source. No officer names, no full addresses (rule 8).
- `<out stem>.sources.json` and `.source.md`: source files, sha256, snapshot dates, licence (rule 3).
Feed it to `company_check.py batch --file uens.csv --extra <out>`.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

ACRA_COLS = (
    "entity_type_description", "business_constitution_description", "registration_incorporation_date",
    "entity_age_years", "primary_ssic_code", "primary_ssic_description", "secondary_ssic_code",
    "secondary_ssic_description", "no_of_officers", "former_entity_name_count", "audit_firm_count",
    "annual_return_date", "account_due_date", "postal_sector", "registered_unit_entity_count", "smb_segment",
    "f1_pass", "f2_not_sole_proprietor", "f3_more_than_3_officers", "passes_all_filters", "gebiz_award_count",
    "gebiz_total_awarded_amt", "gebiz_last_award_date", "bca_crs_workhead_grades", "acra_snapshot_date",
)
DATA_COLS = ("mcf_snapshot_date", "mcf_employee_count_declared", "mcf_jobs", "mcf_vacancies", "mcf_jobs_new_30d",
             "web_domain", "web_reachable", "web_uen_verified")
UNIVERSE = "data/processed/acra_live_universe.parquet"
EXTERNAL = "data/processed/external/uen_external_features.parquet"


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def read_uens(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8-sig").splitlines()
    rows = list(csv.DictReader(text)) if text and "uen" in text[0].lower() else [{"uen": t} for t in text]
    out, seen = [], set()
    for r in rows:
        u = (r.get("uen") or r.get("UEN") or "").strip().upper()
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--universe", required=True, help="acra_analysis_universe checkout")
    ap.add_argument("--file", required=True, help="CSV with a uen column, or one UEN per line")
    ap.add_argument("--out", required=True, help="output CSV (add-only under raw/)")
    a = ap.parse_args(argv)
    try:
        import duckdb
    except ImportError:
        print("duckdb is missing: run with the universe repo's venv (<universe>/.venv/bin/python -I ...)")
        return 1
    uni = Path(a.universe).expanduser().resolve()
    out = Path(a.out)
    if out.exists():
        print(f"{out} exists: raw/ is add-only, pick a new name")
        return 1
    files = {"universe": uni / UNIVERSE, "external": uni / EXTERNAL}
    for k, p in files.items():
        if not p.is_file():
            print(f"missing {k} file: {p}")
            return 1
    uens = read_uens(Path(a.file))
    con = duckdb.connect()
    con.execute("CREATE TABLE q (uen VARCHAR)")
    con.executemany("INSERT INTO q VALUES (?)", [(u,) for u in uens])
    sel = ", ".join([f"a.{c} AS acra_{c}" for c in ACRA_COLS] + [f"e.{c}" for c in DATA_COLS])
    res = con.execute(f"SELECT q.uen, {sel} FROM q JOIN read_parquet(?) a USING (uen) "
                      f"LEFT JOIN read_parquet(?) e USING (uen) ORDER BY q.uen",
                      [str(files["universe"]), str(files["external"])])
    cols = [d[0] for d in res.description]
    rows = res.fetchall()
    snaps = con.execute("SELECT max(acra_snapshot_date), (SELECT max(mcf_snapshot_date) FROM read_parquet(?)) "
                        "FROM read_parquet(?)", [str(files["external"]), str(files["universe"])]).fetchone()
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if v is None else (round(v, 2) if isinstance(v, float) else v) for v in r])
    sources = [
        {"source": "acra_analysis_universe: ACRA live universe (ACRA, BCA, GeBIZ via data.gov.sg)",
         "as_of": str(snaps[0]), "path": f"{files['universe']} sha256:{sha256(files['universe'])[:16]}",
         "licence": "Singapore Open Data Licence v1.0"},
        {"source": "acra_analysis_universe: MyCareersFuture public job postings + web presence (DNS, homepage)",
         "as_of": str(snaps[1]), "path": f"{files['external']} sha256:{sha256(files['external'])[:16]}",
         "licence": "public MyCareersFuture listings; robots-checked homepage fetch"},
        {"source": "Extract used for this report", "as_of": dt.date.today().isoformat(), "path": str(out),
         "licence": "derived"},
    ]
    out.with_name(out.stem + ".sources.json").write_text(json.dumps(sources, indent=2) + "\n", encoding="utf-8")
    out.with_name(out.stem + ".source.md").write_text(
        f"# {out.name}\n\n- Extracted: {dt.date.today().isoformat()} by scripts/universe_extract.py\n"
        f"- Input UENs: {len(uens)}; found: {len(rows)}\n"
        + "".join(f"- {s['source']}: as of {s['as_of']}, {s['path']} ({s['licence']})\n" for s in sources[:2])
        + "- Columns: acra_* (ACRA/BCA/GeBIZ core set, officer count only), mcf_* (MyCareersFuture), web_*.\n"
          "- No officer names, no full addresses. Blank = not in the source.\n", encoding="utf-8")
    print(f"{len(rows)} of {len(uens)} UENs -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
