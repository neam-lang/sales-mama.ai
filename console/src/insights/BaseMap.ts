// A real Singapore under the market data (3D Insights): OpenStreetMap vector tiles from OpenFreeMap (free, no key),
// drawn by MapLibre GL, with 3D buildings when you fly in. The deck.gl stage stays in charge of the camera; this map
// follows it frame by frame. Loaded lazily, only when "Streets" is on. If the tiles can't load (offline), the
// abstract island underneath still works. © OpenFreeMap © OpenMapTiles © OpenStreetMap contributors.
import maplibregl from 'maplibre-gl';
import 'maplibre-gl/dist/maplibre-gl.css';

const STYLES = { light: 'https://tiles.openfreemap.org/styles/liberty', dark: 'https://tiles.openfreemap.org/styles/dark' };   // liberty: real colours, 3D buildings
export const ATTRIBUTION = '© OpenFreeMap © OpenMapTiles © OpenStreetMap contributors';

export interface BaseMap { sync: (v: { longitude: number; latitude: number; zoom: number; pitch: number; bearing: number }) => void;
  setTheme: (t: 'light' | 'dark') => void; canvas: () => HTMLCanvasElement; destroy: () => void }

function addBuildings(map: maplibregl.Map, theme: 'light' | 'dark') {
  if (map.getLayer('mama-3d-buildings')) map.removeLayer('mama-3d-buildings');
  if (map.getStyle().layers.some(l => l.type === 'fill-extrusion')) return;   // the style brings its own 3D buildings
  const source = Object.keys(map.getStyle().sources).find(k => k === 'openmaptiles') ?? Object.keys(map.getStyle().sources)[0];
  map.addLayer({
    id: 'mama-3d-buildings', type: 'fill-extrusion', source, 'source-layer': 'building', minzoom: 13,
    paint: {
      'fill-extrusion-color': theme === 'dark' ? '#3a3352' : '#dcd6ec',
      'fill-extrusion-height': ['interpolate', ['linear'], ['zoom'], 13, 0, 14.5, ['coalesce', ['get', 'render_height'], 8]],
      'fill-extrusion-base': ['coalesce', ['get', 'render_min_height'], 0],
      'fill-extrusion-opacity': 0.9,
    },
  });
}

export function createBaseMap(container: HTMLElement, theme: 'light' | 'dark', onError: (e: string) => void): BaseMap {
  let current = theme;
  const map = new maplibregl.Map({
    container, style: STYLES[theme], interactive: false, attributionControl: false, maxPitch: 85,
    center: [103.82, 1.35], zoom: 10, canvasContextAttributes: { preserveDrawingBuffer: true, antialias: true },
    fadeDuration: 0,
  });
  // A sky and a soft haze at the horizon: what you see when the camera tilts up, instead of a hard edge.
  const sky = (t: 'light' | 'dark') => (t === 'dark'
    ? { 'sky-color': '#1b1730', 'horizon-color': '#3a3352', 'fog-color': '#15121f', 'sky-horizon-blend': 0.6, 'horizon-fog-blend': 0.7, 'fog-ground-blend': 0.55, 'atmosphere-blend': 0.6 }
    : { 'sky-color': '#bcd7f5', 'horizon-color': '#f2eefc', 'fog-color': '#f7f5fb', 'sky-horizon-blend': 0.6, 'horizon-fog-blend': 0.7, 'fog-ground-blend': 0.55, 'atmosphere-blend': 0.6 });
  map.on('style.load', () => {
    try { addBuildings(map, current); } catch (e) { onError(String(e)); }
    try { map.setSky(sky(current) as any); } catch { /* older styles: no sky */ }
  });
  map.on('error', e => onError(String((e as { error?: Error }).error?.message ?? 'tiles unavailable')));
  return {
    sync: v => map.jumpTo({ center: [v.longitude, v.latitude], zoom: v.zoom, pitch: Math.min(85, v.pitch), bearing: v.bearing }),
    setTheme: t => { if (t !== current) { current = t; map.setStyle(STYLES[t]); } },
    canvas: () => map.getCanvas(),
    destroy: () => map.remove(),
  };
}
