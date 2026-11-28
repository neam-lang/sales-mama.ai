// The Table view (spec §3, §10): every planning area and measure in the scene, sortable. Same numbers as
// the 3D and Top views; the screen-reader path to the map.
import { useMemo, useState } from 'react';
import { fmt, MEASURES, rankBy, type Measure } from '../../shared/geo';
import type { StageArea } from './types';
type Row = StageArea;

const COLS: Measure[] = ['base', 'addressable', 'density', 'growth', 'age', 'ontime', 'hubs', 'accounts', 'whitespace', 'penetration'];

export function TableView({ areas, height, colour, selected, onSelect }: {
  areas: StageArea[]; height: Measure; colour: Measure; selected: string | null; onSelect: (id: string) => void;
}) {
  const [by, setBy] = useState<Measure | 'name'>(height);
  const [asc, setAsc] = useState(false);
  const cols = useMemo(() => [...new Set<Measure>([height, colour, ...COLS])], [height, colour]);
  const rows = useMemo(() => {
    const r = (by === 'name' ? [...areas].sort((a, b) => a.name.localeCompare(b.name)) : rankBy(areas, by)) as Row[];
    return asc ? r.reverse() : r;
  }, [areas, by, asc]);
  const sort = (k: Measure | 'name') => { if (k === by) setAsc(v => !v); else { setBy(k); setAsc(k === 'name'); } };
  const aria = (k: Measure | 'name') => (k === by ? (asc ? 'ascending' : 'descending') : 'none');

  return (
    <div className="in-table">
      <table>
        <caption className="sr-only">Planning areas and their measures. ≈ marks counts estimated from the postal sector.</caption>
        <thead>
          <tr>
            <th aria-sort={aria('name')}><button type="button" onClick={() => sort('name')}>Area</button></th>
            {cols.map(k => (
              <th key={k} className="num" aria-sort={aria(k)}><button type="button" onClick={() => sort(k)}>{MEASURES[k].label}</button></th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.map(a => (
            <tr key={a.id} className={a.id === selected ? 'on' : ''} onClick={() => onSelect(a.id)}>
              <th scope="row"><button type="button" onClick={() => onSelect(a.id)}>{a.name}</button><span className="rg">{a.regionName}</span></th>
              {cols.map(k => <td key={k} className="num">{fmt(k, a.values[k] as number | null, { approx: a.approx && (k === 'base' || k === 'addressable') })}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
