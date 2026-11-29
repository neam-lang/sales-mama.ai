// Join a market_map.py scene to the planning-area outlines: the areas every Insights view draws.
import { bboxOf, labelPoint, polysOf, type GeoCollection, type MapScene } from '../../shared/geo';
import type { StageArea } from './types';

/** Offshore groups and reclaimed edges, left out of the whole-island framing. */
export const OFFSHORE = new Set(['western-islands', 'southern-islands', 'north-eastern-islands', 'changi-bay', 'straits-view', 'marina-east', 'marina-south']);

export function stageAreas(scene: MapScene, geo: GeoCollection): StageArea[] {
  const byId = new Map(scene.areas.map(a => [a.id, a]));
  const regions = new Map(scene.regions.map(r => [r.id, r.name]));
  return geo.features.flatMap(f => {
    const a = byId.get(f.properties.id);
    if (!a) return [];
    const polys = polysOf(f);
    return [{ ...a, regionName: regions.get(a.region) ?? f.properties.region_name, polys, bbox: bboxOf(polys), label: labelPoint(polys), mainland: !OFFSHORE.has(a.id) }];
  });
}

let geoPromise: Promise<GeoCollection> | null = null;
/** The outlines, fetched once per page. */
export function loadGeo(): Promise<GeoCollection> {
  geoPromise ??= fetch('/api/geo').then(r => (r.ok ? r.json() : Promise.reject(new Error('map outlines missing (knowledge/geo)'))));
  geoPromise.catch(() => { geoPromise = null; });
  return geoPromise;
}

/** Open a saved scene in the Insights route (History API; the router listens to popstate). */
export function openInInsights(file: string, area?: string) {
  history.pushState(null, '', `/insights?scene=${encodeURIComponent(file)}${area ? `&area=${encodeURIComponent(area)}` : ''}`);
  dispatchEvent(new PopStateEvent('popstate'));
}
