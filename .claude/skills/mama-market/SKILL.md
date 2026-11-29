---
name: mama-market
description: 'Answer Singapore market questions on the 3D Insights map: where a segment is, how big the market is (TAM/SAM/SOM for a product), our penetration and whitespace by planning area, which areas grow fastest, compare two areas or regions, and statistics (outliers, concentration, hot spots, trend, correlation). Use for "how big is the clinic market", "size the market for IT Care", "where are we absent", "compare Tampines and Jurong East", "any hot spots", "show it on the map", or /mama-market.'
---
# mama-market

## When to use
- A question about the **market** rather than one company: where, how many, how big in dollars, how fast,
  our share of it, or a comparison of places. Company questions go to **company-insights**.
- Read-only: it never edits accounts, assigns leads or sends. "Where should Mike focus?" gets a map and a
  suggestion; allocation stays with **mama-allocate** and its approval.

## Before you start
- Data: `python3 scripts/registry_data.py stats`. No index → say so and offer `/company-check refresh`.
- Every number comes from `scripts/market_map.py` (docs/Sales-Mama-3D-Insights-design-spec.md §4–5). Never
  compute, convert, round differently or estimate a figure yourself, including market sizes and percentages.

## Steps
1. Pick **one** command. Segment: `--segment <icp industry>` (clinics, fnb, retail, logistics,
   professional_services, education) or nothing for all live companies. Ask one short question only when
   the place or product is truly ambiguous ("Bukit Batok or Bukit Panjang?").
   | Question | Command |
   |---|---|
   | How big / where is the market | `market_map.py overview --segment <s>` |
   | One town or region | `market_map.py area --segment <s> --area "<name or east/west/central/north/north-east>"` |
   | Biggest / fastest / whitespace / penetration | `market_map.py rank --segment <s> --by base\|growth\|whitespace\|penetration\|density --top 10` |
   | A vs B | `market_map.py compare --segment <s> --areas "<a>,<b>"` |
   | Size the market | `market_map.py size --segment <s> --product it-care\|cloud-phone\|managed-wifi\|bundle [--area <place>]` |
   | "Give me the market tour" | `market_map.py tour --segment <s>` (five stops; in the console the tour plays on the map; answer with the first stop only) |
   | Stand-outs, concentration, hot spots, trend, link | `market_map.py stats --segment <s> --test outliers\|concentration\|hotspots\|trend\|correlate [--x .. --y ..] [--area ..]` |
   Building level (hexagons, accounts at their buildings) comes from `company-check/data/geo.sqlite`:
   `market_map.py geocode --seed` (open data, no network) once, then `market_map.py geocode --segment <s>` to fill the
   rest from OneMap (postal codes only; it is switched on in `knowledge/geo/sg_geo.meta.yaml`; ask before a run over
   a few thousand codes, it takes about 10 minutes per 2,000). Re-run the map command afterwards.
   Add `--owner team` only for the manager (the script refuses it for reps), and `--exclude-hubs` when the
   question is about where companies operate rather than where they are registered.
2. Run it with `--out company-check/reports/map-<slug>-<YYYY-MM-DD>.json`.
3. Answer with the script's summary lines, in order, word for word in substance. Then at most two sentences
   of meaning, using only numbers it printed. In voice mode: the first summary line only (under 20 words).
4. Say what the data is: the **registered address**, not where a company operates; `≈` area counts are
   estimates from the postal sector; ACRA has no headcount, so "addressable" uses proxies.

## Words
- Our share is **penetration** (customers ÷ addressable) or **coverage** (our accounts ÷ addressable). Never
  call it "market share": there is no competitor data.
- Statistics: say "clearly higher" only when the script's verdict says so; "within noise", "too few to tell"
  and "could be chance" exactly when it says so. A correlation is never a cause.
- Money: "about S$40M a year", as printed. SOM is a range, or "too little sales history".

## Never
- Competitor market share, revenue of named companies, or anything about people (directors, staff). Refuse
  in one line and offer what the map can answer: "I can't see competitors' share; I can show where we have
  no accounts yet."
- A number, place ranking or dollar figure the script didn't print.
- Company names or addresses on the market layers (aggregates only); account names only for the viewer's own
  book (rule 16).

## Finish
- One line: "Clinics: 9,618 live; the Central region holds the most (6,766) (ACRA data 14 Oct 2026)."
- Log nothing (read-only). Scene files live in `company-check/reports/map-*.json`; the console's Insights
  route lists them.
- With `MAMA_CARDS=on`: one `a2ui` surface after the one-line summary, `"dataRef"` = the `--out` file:
  `Callout` (your one-sentence judgement) → `Map3D` with `"scene": {"path": "/sections/map"}` and
  `"file": "<the --out path>"` → `StatGrid` of `/sections/overview/items` when there is an overview →
  for `stat` sections a `Callout` bound to `/sections/<id>/text` → `DataTable` for `rows` sections (their
  `next` prompts in an `ActionBar`). Bind every number with `{"path": …}`. Example:
  `console/test/fixtures/a2ui/market-clinics.json`.
