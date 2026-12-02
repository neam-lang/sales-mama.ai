// The Sales Mama avatar (3D Insights): an original, stylised 3D character built from primitives with three.js,
// lazily loaded on the Insights tab. She fronts the voice: lip-sync from the real voice output (word timings for the
// mouth shape, loudness for the opening; shared/lipsync.ts), blinks and breathes, leans in while you talk, looks up
// while Sales Mama works, and turns toward the area the Mama Beam points at. No model files, no network.
import { useEffect, useRef } from 'react';
import * as THREE from 'three';
import { approach, mouthFor, visemeAt, type Mouth } from '../../shared/lipsync';
import type { Word } from '../../shared/voice';

export type AvatarState = 'idle' | 'listening' | 'hearing' | 'thinking' | 'speaking';
export interface AvatarFeed {
  state: () => AvatarState;
  level: () => number;                       // voice output (speaking) or mic (listening), roughly 0..1
  bands: () => [number, number, number];
  clock: () => number;                       // seconds into the current speech, -1 when silent
  words: () => Word[];
}

const C = {
  skin: 0xf0c3a0, skinShade: 0xe2a985, hair: 0x4c1d95, hairHi: 0x6d28d9, top: 0x6d28d9, lime: 0xc8f031,
  lip: 0xb5325f, mouth: 0x3a1026, iris: 0x3b2a6b, white: 0xffffff, blush: 0xf28fa6,
};

function build() {
  const scene = new THREE.Scene();
  const mat = (color: number, extra: Partial<THREE.MeshStandardMaterialParameters> = {}) =>
    new THREE.MeshStandardMaterial({ color, roughness: 0.55, metalness: 0.02, ...extra });
  const mesh = (g: THREE.BufferGeometry, m: THREE.Material, x = 0, y = 0, z = 0) => { const o = new THREE.Mesh(g, m); o.position.set(x, y, z); return o; };

  scene.add(new THREE.HemisphereLight(0xffffff, 0x7c4ddb, 1.0));
  const key = new THREE.DirectionalLight(0xffffff, 1.5); key.position.set(2, 3, 4); scene.add(key);
  const rim = new THREE.DirectionalLight(0xd8ff7a, 0.7); rim.position.set(-3, 2, -3); scene.add(rim);

  const body = new THREE.Group(); scene.add(body);
  const torso = mesh(new THREE.CapsuleGeometry(0.5, 0.55, 8, 24), mat(C.top, { roughness: 0.7 }), 0, 0.2, 0);
  torso.scale.set(1.45, 1, 0.8); body.add(torso);
  const collar = mesh(new THREE.TorusGeometry(0.22, 0.045, 12, 40), mat(C.lime, { roughness: 0.4 }), 0, 0.86, 0.02);
  collar.rotation.x = Math.PI / 2; body.add(collar);
  body.add(mesh(new THREE.CylinderGeometry(0.15, 0.18, 0.34, 24), mat(C.skin), 0, 0.98, 0));

  const head = new THREE.Group(); head.position.set(0, 1.55, 0); body.add(head);
  const skull = mesh(new THREE.SphereGeometry(0.62, 48, 36), mat(C.skin)); skull.scale.set(1, 1.08, 0.95); head.add(skull);
  // hair: a cap over the top and back, a bun, and a soft side sweep
  const cap = mesh(new THREE.SphereGeometry(0.665, 48, 32, 0, Math.PI * 2, 0, 1.22), mat(C.hair, { roughness: 0.75 }), 0, 0.03, -0.02);
  cap.scale.set(1, 1.08, 0.98); cap.rotation.x = -0.32; head.add(cap);
  const back = mesh(new THREE.SphereGeometry(0.64, 40, 28), mat(C.hair, { roughness: 0.75 }), 0, -0.02, -0.14); back.scale.set(1.02, 1.05, 0.9); head.add(back);
  head.add(mesh(new THREE.SphereGeometry(0.25, 32, 24), mat(C.hairHi, { roughness: 0.6 }), 0, 0.6, -0.3));
  const sweep = mesh(new THREE.SphereGeometry(0.3, 32, 20), mat(C.hair, { roughness: 0.75 }), -0.3, 0.42, 0.32); sweep.scale.set(1.3, 0.45, 0.6); sweep.rotation.z = 0.35; head.add(sweep);
  // ears and lime earrings
  for (const s of [-1, 1]) {
    head.add(mesh(new THREE.SphereGeometry(0.09, 20, 16), mat(C.skinShade), s * 0.6, -0.02, 0));
    head.add(mesh(new THREE.SphereGeometry(0.048, 20, 16), mat(C.lime, { roughness: 0.3, metalness: 0.2 }), s * 0.61, -0.17, 0.03));
  }
  // eyes (blink by scaling the group), brows, nose, cheeks
  const eyes: { g: THREE.Group; iris: THREE.Object3D }[] = [];
  const brows: THREE.Mesh[] = [];
  for (const s of [-1, 1]) {
    const g = new THREE.Group(); g.position.set(s * 0.21, 0.08, 0.52); head.add(g);
    const white = mesh(new THREE.SphereGeometry(0.1, 32, 24), mat(C.white, { roughness: 0.3 })); white.scale.z = 0.55; g.add(white);
    const iris = new THREE.Group(); iris.position.z = 0.045; g.add(iris);
    iris.add(mesh(new THREE.SphereGeometry(0.062, 24, 18), mat(C.iris, { roughness: 0.3 })));
    iris.add(mesh(new THREE.SphereGeometry(0.032, 16, 12), mat(0x0b0710, { roughness: 0.2 }), 0, 0, 0.035));
    iris.add(mesh(new THREE.SphereGeometry(0.016, 12, 10), new THREE.MeshBasicMaterial({ color: 0xffffff }), 0.022, 0.025, 0.06));
    eyes.push({ g, iris });
    const brow = mesh(new THREE.CapsuleGeometry(0.018, 0.12, 4, 10), mat(C.hair), s * 0.21, 0.24, 0.55); brow.rotation.z = Math.PI / 2 + s * 0.12; head.add(brow); brows.push(brow);
  }
  head.add(mesh(new THREE.SphereGeometry(0.045, 20, 16), mat(C.skinShade), 0, -0.06, 0.6));
  for (const s of [-1, 1]) {
    const blush = mesh(new THREE.CircleGeometry(0.075, 24), new THREE.MeshBasicMaterial({ color: C.blush, transparent: true, opacity: 0.35 }), s * 0.33, -0.14, 0.5);
    blush.rotation.y = s * 0.55; head.add(blush);
  }
  // mouth: a dark opening inside a lip ring when talking, a smile line when at rest
  const mouth = new THREE.Group(); mouth.position.set(0, -0.25, 0.555); mouth.rotation.x = -0.15; head.add(mouth);
  const inner = mesh(new THREE.CircleGeometry(0.1, 40), new THREE.MeshBasicMaterial({ color: C.mouth })); mouth.add(inner);
  const teeth = mesh(new THREE.PlaneGeometry(0.13, 0.03), new THREE.MeshBasicMaterial({ color: 0xffffff }), 0, 0.06, 0.004); mouth.add(teeth);
  const lips = mesh(new THREE.TorusGeometry(0.1, 0.022, 12, 48), mat(C.lip, { roughness: 0.4 }), 0, 0, 0.006); mouth.add(lips);
  const smileCurve = new THREE.QuadraticBezierCurve3(new THREE.Vector3(-0.1, 0.012, 0), new THREE.Vector3(0, -0.045, 0.01), new THREE.Vector3(0.1, 0.012, 0));
  const smile = mesh(new THREE.TubeGeometry(smileCurve, 24, 0.014, 8, false), mat(C.lip, { roughness: 0.4 })); mouth.add(smile);

  return { scene, body, torso, head, eyes, brows, inner, teeth, lips, smile };
}

export default function Avatar({ feed, lookLeft, reduced, onTalk, label }: {
  feed: AvatarFeed; lookLeft: boolean; reduced: boolean; onTalk?: () => void; label: string;
}) {
  const box = useRef<HTMLDivElement>(null);
  const look = useRef(lookLeft);
  look.current = lookLeft;

  useEffect(() => {
    const el = box.current;
    if (!el) return;
    let renderer: THREE.WebGLRenderer;
    try { renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: true }); } catch { return; }
    renderer.setPixelRatio(Math.min(2, window.devicePixelRatio || 1));
    renderer.outputColorSpace = THREE.SRGBColorSpace;
    el.appendChild(renderer.domElement);
    const camera = new THREE.PerspectiveCamera(28, 1, 0.1, 50);
    camera.position.set(0, 1.42, 4.3); camera.lookAt(0, 1.28, 0);
    const a = build();
    const size = () => { const w = el.clientWidth, h = el.clientHeight; renderer.setSize(w, h, false); camera.aspect = w / Math.max(1, h); camera.updateProjectionMatrix(); };
    size();
    const ro = new ResizeObserver(size); ro.observe(el);

    let mouth: Mouth = { open: 0, wide: 0.5, round: 0.2 };
    let raf = 0, last = performance.now(), t = 0, nextBlink = 2 + Math.random() * 3, blinkAt = -1;
    const cur = { yaw: 0, pitch: 0, roll: 0, brow: 0, irisX: 0, irisY: 0 };
    const ease = (from: number, to: number, dt: number, k = 6) => from + (to - from) * (1 - Math.exp(-k * dt));
    const m = reduced ? 0 : 1;                                  // reduced motion: the mouth still speaks; no sway, nods or blinks

    const frame = (now: number) => {
      raf = requestAnimationFrame(frame);
      if (document.hidden) { last = now; return; }
      const dt = Math.min(0.05, (now - last) / 1000); last = now; t += dt;
      const st = feed.state(), lvl = Math.max(0, Math.min(1, feed.level()));
      // head and body by state
      let yaw = Math.sin(t * 0.5) * 0.08 * m, pitch = Math.sin(t * 0.7) * 0.03 * m, roll = 0, brow = 0, ix = 0, iy = 0;
      if (st === 'listening') { pitch += 0.06; roll = 0.07 * m; brow = 0.02; }
      if (st === 'hearing') { pitch += 0.07 + Math.sin(t * 7) * lvl * 0.08 * m; roll = 0.06 * m; brow = 0.03; }
      if (st === 'thinking') { pitch -= 0.08; roll = -0.07 * m; iy = 0.03; ix = 0.02 * Math.sin(t * 1.3); brow = 0.035; }
      if (st === 'speaking') { pitch += Math.sin(t * 9) * lvl * 0.05 * m; yaw += Math.sin(t * 2.3) * 0.05 * m; brow = lvl * 0.025; }
      if (look.current) { yaw -= 0.38; ix -= 0.025; }
      cur.yaw = ease(cur.yaw, yaw, dt); cur.pitch = ease(cur.pitch, pitch, dt); cur.roll = ease(cur.roll, roll, dt, 4);
      cur.brow = ease(cur.brow, brow, dt, 10); cur.irisX = ease(cur.irisX, ix, dt, 10); cur.irisY = ease(cur.irisY, iy, dt, 10);
      a.head.rotation.set(cur.pitch, cur.yaw, cur.roll);
      a.torso.scale.y = 1 + Math.sin(t * 1.6) * 0.015 * m;
      a.head.position.y = 1.55 + Math.sin(t * 1.6) * 0.008 * m;
      a.brows.forEach(b => { b.position.y = 0.24 + cur.brow; });
      a.eyes.forEach(e => { e.iris.position.x = cur.irisX; e.iris.position.y = cur.irisY; });
      // blinking
      if (!reduced && t > nextBlink) { blinkAt = t; nextBlink = t + 2.5 + Math.random() * 3.5; }
      const b = blinkAt >= 0 && t - blinkAt < 0.14 ? 1 - Math.sin(((t - blinkAt) / 0.14) * Math.PI) * 0.92 : 1;
      a.eyes.forEach(e => { e.g.scale.y = b; });
      // lip-sync
      const target = st === 'speaking' ? mouthFor(lvl, visemeAt(feed.words(), feed.clock()), feed.bands()) : { open: 0, wide: 0.5, round: 0.2 };
      mouth = approach(mouth, target, dt);
      const talking = mouth.open > 0.06;
      const sx = 0.85 + mouth.wide * 0.55 - mouth.round * 0.4, sy = 0.18 + mouth.open * 1.25 + mouth.round * 0.25;
      a.inner.scale.set(sx, sy, 1); a.lips.scale.set(sx * 1.04, Math.max(0.3, sy) * 1.04, 1);
      a.inner.visible = a.lips.visible = talking; a.smile.visible = !talking;
      a.teeth.visible = talking && mouth.open > 0.3 && mouth.round < 0.6;
      a.teeth.position.y = 0.1 * sy * 0.62;
      renderer.render(a.scene, camera);
    };
    raf = requestAnimationFrame(frame);
    return () => {
      cancelAnimationFrame(raf); ro.disconnect();
      a.scene.traverse(o => { const x = o as THREE.Mesh; x.geometry?.dispose?.(); (x.material as THREE.Material | undefined)?.dispose?.(); });
      renderer.dispose(); renderer.domElement.remove();
    };
  }, [feed, reduced]);

  return (
    <button type="button" className="in-avatar" onClick={onTalk} aria-label={`Sales Mama. ${label}. ${onTalk ? 'Tap to talk.' : ''}`}>
      <div className="in-avatar-gl" ref={box} aria-hidden="true" />
      <span className="in-avatar-tag"><b>Sales Mama</b><span>{label}</span></span>
    </button>
  );
}
