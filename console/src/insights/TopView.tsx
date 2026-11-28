// The Top view (spec §3, §6.1): the same areas, values and classes as the 3D stage, drawn flat as SVG.
// It is the accessible and printable view, and the fallback when WebGL2 is not available.
import { useMemo } from 'react';
import { colourOf, fmt, MEASURES, rankBy, unionBox, type Measure } from '../../shared/geo';
import type { StageArea } from './types';

export function TopView({ areas, height, colour, breaks, scheme, theme, selected, onSelect, halos }: {
  areas: StageArea[]; height: Measure; colour: Measure; breaks: number[]; scheme: 'mama-seq' | 'mama-div'; theme: 'light' | 'dark';
  selected: string | null; onSelect: (id: string) => void; halos: string[];
}) {
  const geo = useMemo(() => {
    const box = unionBox(areas.map(a => a.bbox));
    const k = Math.cos((((box[1] + box[3]) / 2) * Math.PI) / 180);    // equirectangular, corrected at Singapore's latitude
    const W = 1000, s = W / ((box[2] - box[0]) * k);
    const H = Math.ceil((box[3] - box[1]) * s);
    const xy = (x: number, y: number) => [((x - box[0]) * k * s).toFixed(1), ((box[3] - y) * s).toFixed(1)];
    const paths = areas.map(a => ({
      a, d: a.polys.map(poly => poly.map(r => 'M' + r.map(([x, y]) => xy(x, y).join(',')).join('L') + 'Z').join('')).join(''),
      c: xy(a.label[0], a.label[1]).map(Number),
    }));
    return { W, H, paths };
  }, [areas]);
  const top = useMemo(() => new Set(rankBy(areas, height).slice(0, 6).map(a => a.id)), [areas, height]);
  const rgb = (a: StageArea) => `rgb(${colourOf(a.values[colour] as number | null, breaks, scheme, theme).join(',')})`;

  return (
    <div className="in-top">
      <svg viewBox={`0 0 ${geo.W} ${geo.H}`} role="img" aria-label={`Singapore planning areas coloured by ${MEASURES[colour].label.toLowerCase()}`}>
        {geo.paths.map(({ a, d }) => (
          <path key={a.id} d={d} fill={rgb(a)} className={`in-top-a${a.id === selected ? ' on' : ''}`} fillRule="evenodd"
            onClick={() => onSelect(a.id)} tabIndex={-1}>
            <title>{`${a.name}: ${fmt(height, a.values[height] as number | null, { approx: a.approx, unit: true })} · ${MEASURES[colour].label} ${fmt(colour, a.values[colour] as number | null)}`}</title>
          </path>
        ))}
        {geo.paths.filter(({ a }) => halos.includes(a.id)).map(({ a, c }) => (
          <circle key={`h-${a.id}`} cx={c[0]} cy={c[1]} r={16} className="in-top-halo" />
        ))}
        {geo.paths.filter(({ a }) => top.has(a.id) || a.id === selected).map(({ a, c }) => (
          <g key={`l-${a.id}`} className="in-top-l" transform={`translate(${c[0]},${c[1]})`}>
            <text y={-4}>{a.name}</text>
            <text y={11} className="v">{fmt(height, a.values[height] as number | null, { approx: a.approx })}</text>
          </g>
        ))}
      </svg>
    </div>
  );
}
