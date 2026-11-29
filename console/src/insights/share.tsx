// Build and download the shared page (shared/insightsShare.ts). Loaded only when someone presses Share.
import { renderToStaticMarkup } from 'react-dom/server';
import { classLabels, colourOf, type MapScene, type MarketSpec, type Measure } from '../../shared/geo';
import { sharePage } from '../../shared/insightsShare';
import { TopView } from './TopView';
import type { StageArea } from './types';

export function downloadShare(o: { spec: MarketSpec; scene: MapScene; areas: StageArea[]; height: Measure; colour: Measure; breaks: number[];
  scheme: 'mama-seq' | 'mama-div'; png: string | null; file: string | null }) {
  const svg = renderToStaticMarkup(<TopView areas={o.areas} height={o.height} colour={o.colour} breaks={o.breaks} scheme={o.scheme} theme="light"
    selected={null} onSelect={() => {}} halos={o.scene.halos} />).replace(/^<div class="in-top">|<\/div>$/g, '');
  const labels = classLabels(o.colour, o.breaks);
  const legend = labels.map((label, i) => ({ label, swatch: `rgb(${colourOf(i === 0 ? (o.breaks[0] ?? 0) - 1 : o.breaks[i - 1], o.breaks, o.scheme, 'light').join(',')})` }));
  const html = sharePage({ title: o.spec.title, summary: o.spec.summary, asOf: o.spec.as_of, licence: o.spec.licence, height: o.height, colour: o.colour,
    png: o.png, svg, areas: o.areas, method: o.scene.method, legend, generated: new Date().toISOString() });
  const url = URL.createObjectURL(new Blob([html], { type: 'text/html' }));
  const a = document.createElement('a');
  a.href = url;
  a.download = `${(o.file?.split('/').pop() ?? 'market-map.json').replace(/\.json$/, '')}.html`;
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 5000);
}
