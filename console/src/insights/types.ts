// Shared props for the Insights views (3D stage, Top view, table). Kept apart from Stage.tsx so the
// lazily loaded WebGL chunk is only fetched when the 3D view is shown.
import type { BBox, HexBins, MapArea, MapPin, Measure, Poly } from '../../shared/geo';

export interface StageArea extends MapArea {
  regionName: string;
  polys: Poly[];
  bbox: BBox;
  label: [number, number];
  mainland: boolean;          // false for the offshore island groups (left out of the island framing)
}

export interface StageProps {
  sceneKey: string;
  areas: StageArea[];
  height: Measure;
  colour: Measure;
  breaks: number[];
  scheme: 'mama-seq' | 'mama-div';
  theme: 'light' | 'dark';
  selected: string | null;
  onSelect: (id: string | null) => void;
  focus: string[];
  camera: 'island' | 'frame-focus' | 'top';
  halos: string[];
  pins: MapPin[];
  showPins: boolean;
  reduced: boolean;
  arcs: { from: string; to: string; label: string; verdict: string }[];
  /** Told when the orbit stops by itself (user input), so the button can follow. */
  onOrbit?: (on: boolean) => void;
  /** Mama Beam: the area the voice is talking about (spec §2, §7.3). */
  beam: string | null;
  /** Building-level hexagons; when shown the towers lie flat and pale underneath. */
  hexes: HexBins | null;
  showHexes: boolean;
  /** The real map underneath (OpenStreetMap via OpenFreeMap, 3D buildings), following the camera. */
  streets: boolean;
  onStreets?: (status: string) => void;
  /** Analytics lens: size (towers), heat (where companies cluster), opportunity (whitespace beams), momentum (growth arrows). */
  lens?: import('../../shared/geo').Lens;
  /** A lead shortlist on the map: one beacon per company, height = fit. */
  leads?: import('../../shared/geo').LeadRow[] | null;
  hoverLead?: string | null;
  onLead?: (uen: string) => void;
}

export interface StageHandle {
  home: () => void;
  frame: (ids: string[]) => void;
  rotate: (deg: number) => void;
  tilt: (deg: number) => void;
  zoom: (d: number) => void;
  /** Slow panorama orbit (spec §6.4); any pointer, wheel or key input stops it. */
  orbit: (on: boolean) => void;
  /** The story's slow turn while a chapter is read; any input stops it. */
  drift: (on: boolean) => void;
  /** Fly to one building (a lead). */
  flyTo: (lon: number, lat: number, zoom?: number) => void;
  /** The current 3D frame as a PNG data URL (for Share), or null. */
  snapshot: () => string | null;
}
