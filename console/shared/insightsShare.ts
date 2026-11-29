// "Share" on 3D Insights (spec §8, Phase 3D-7): one self-contained HTML page built in the browser and
// downloaded. It holds a PNG of the 3D view, the flat map as SVG, the table and how every number was
// computed. No script, no network, no WebGL: it opens offline anywhere. Nothing is written to the repo.
import { fmt, MEASURES, rankBy, type MapArea, type Measure } from './geo';

export interface ShareInput {
  title: string; summary: string[]; asOf?: string; licence?: string;
  height: Measure; colour: Measure; png?: string | null; svg: string;
  areas: (MapArea & { regionName?: string })[];
  method: { note: string; definitions: Record<string, string>; placement: Record<string, number> };
  legend: { label: string; swatch: string }[];
  generated: string;
}

const esc = (s: unknown) => String(s ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');

/** The page. `svg` must be markup the console rendered itself (TopView); everything else is escaped. */
export function sharePage(p: ShareInput): string {
  const cols: Measure[] = [...new Set<Measure>([p.height, p.colour, 'base', 'addressable', 'density', 'growth', 'whitespace'])];
  const rows = (rankBy(p.areas, p.height) as ShareInput["areas"]).map(a => `<tr><th scope="row">${esc(a.name)}<span>${esc(a.regionName ?? a.region)}</span></th>${cols.map(k =>
    `<td>${esc(fmt(k, a.values[k] as number | null, { approx: a.approx && (k === 'base' || k === 'addressable') }))}</td>`).join('')}</tr>`).join('');
  const svg = p.svg.replace(/<script[\s\S]*?<\/script>/gi, '').replace(/\son\w+="[^"]*"/gi, '');
  return `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="generator" content="Sales Mama console · 3D Insights">
<title>${esc(p.title)} · Sales Mama</title>
<style>
:root{--ink:#16131F;--muted:#5B5670;--line:#E6E1F5;--ground:#F6F4FF;--mama:#6D28D9;--mama-t:#EFE8FF}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 system-ui,-apple-system,'Segoe UI',sans-serif;color:var(--ink);background:var(--ground)}
main{max-width:1100px;margin:0 auto;padding:32px 24px 48px}
.eyebrow{font:600 11px/1 system-ui;letter-spacing:.08em;text-transform:uppercase;color:var(--mama)}
h1{font:700 30px/1.2 system-ui;margin:8px 0 10px}h2{font:700 18px/1.3 system-ui;margin:28px 0 10px}
.lead{font-size:17px}.muted{color:var(--muted)}
.card{background:#fff;border:1px solid var(--line);border-radius:20px;padding:16px;margin-top:16px}
.shot{width:100%;border-radius:14px;display:block}
.flat svg{width:100%;height:auto;max-height:560px}
.legend{display:flex;flex-wrap:wrap;gap:6px 14px;font-size:12px;margin-top:10px}
.legend i{display:inline-block;width:14px;height:10px;border-radius:3px;margin-right:5px;vertical-align:middle;border:1px solid var(--line)}
table{width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums}
th,td{padding:7px 9px;border-bottom:1px solid var(--line);text-align:right;white-space:nowrap}
th:first-child{text-align:left}tbody th span{margin-left:8px;color:var(--muted);font-weight:400;font-size:11px}
thead th{color:var(--muted);font-weight:600;font-size:12px}
.how li{margin:4px 0}footer{margin-top:28px;font-size:12px;color:var(--muted)}
.in-top-l text{font:600 11px system-ui;fill:var(--ink);text-anchor:middle;paint-order:stroke;stroke:#fff;stroke-width:3px}
.in-top-l text.v{font-weight:500;fill:var(--muted)}.in-top-a{stroke:#fff;stroke-width:.9}.in-top-a.on{stroke:#C8F031;stroke-width:3}
.in-top-halo{fill:none;stroke:#15803D;stroke-width:2;stroke-dasharray:4 3}
</style>
</head>
<body>
<main>
<span class="eyebrow">Sales Mama · 3D Insights · Singapore</span>
<h1>${esc(p.title)}</h1>
${p.summary.map((s, i) => `<p class="${i ? 'muted' : 'lead'}">${esc(s)}</p>`).join('\n')}
${p.png ? `<div class="card"><img class="shot" alt="3D view of ${esc(p.title)}" src="${p.png.startsWith('data:image/png;base64,') ? p.png : ''}"></div>` : ''}
<div class="card flat">
<div><b>Height</b> ${esc(MEASURES[p.height].label)} <span class="muted">(square-root scale in 3D)</span> · <b>Colour</b> ${esc(MEASURES[p.colour].label)}</div>
${svg}
<div class="legend">${p.legend.map(l => `<span><i style="background:${esc(l.swatch)}"></i>${esc(l.label)}</span>`).join('')}</div>
</div>
<h2>All 55 planning areas</h2>
<div class="card" style="overflow-x:auto"><table><thead><tr><th>Area</th>${cols.map(k => `<th>${esc(MEASURES[k].label)}</th>`).join('')}</tr></thead><tbody>${rows}</tbody></table></div>
<h2>How this was computed</h2>
<div class="card how"><p>${esc(p.method.note)}</p><ul>${Object.entries(p.method.definitions).map(([k, v]) => `<li><b>${esc(MEASURES[k as Measure]?.label ?? k)}.</b> ${esc(v)}</li>`).join('')}</ul>
<p class="muted">Placement: ${Object.entries(p.method.placement).map(([k, v]) => `${esc(k)} ${esc(Number(v).toLocaleString('en-SG'))}`).join(' · ')}.</p></div>
<footer>Data as of ${esc(p.asOf ?? '')}. ${esc(p.licence ?? '')}<br>Made with the Sales Mama console on ${esc(p.generated.slice(0, 10))}. ≈ marks counts estimated from the postal sector; registered addresses, not where companies operate.</footer>
</main>
</body>
</html>
`;
}
