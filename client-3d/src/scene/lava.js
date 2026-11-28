// Animated lava layer for the 3D tabletop.
//
// Instead of one static fixture per square, all lava cells become ONE merged
// surface (like the water system): the vertex bubbling and the crust/crack
// pattern are functions of WORLD xz position, so adjacent lava squares share
// the same wave and color field at their common edge — pools read as a single
// connected, living mass regardless of the underlying grid. Cells also honor
// per-square terrain elevation (a lava pit floor sits at its depression).
//
// Life: a slow molten swell (low-frequency noise displacement), drifting
// dark crust over glowing cracks, and per-cell bubbles that grow, rise and
// pop on seeded loops (stable across state refreshes, varied per square).

import * as THREE from 'three';
import { CELL_SIZE, feetToWorld } from '../geometry.js';

const LAVA_VERT = /* glsl */ `
uniform float uTime;
varying vec3 vWorld;
varying vec3 vNrm;

// Cheap smooth 2D value noise + fbm (world-space, seamless across cells).
float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}
float vnoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x),
    u.y);
}
float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  for (int i = 0; i < 4; i += 1) {
    v += a * vnoise(p);
    p = p * 2.03 + vec2(13.7, 7.3);
    a *= 0.5;
  }
  return v;
}

void main() {
  vec3 pos = position;
  // Molten swell: gentle rolling bumps + a slow breathing lift. The bump
  // field is world-xz based so neighbouring cells match at the shared edge.
  float t = uTime * 0.35;
  float swell = fbm(pos.xz * 1.4 + vec2(t * 0.6, -t * 0.4)) - 0.5;
  pos.y += swell * 0.05;
  pos.y += 0.012 * sin(uTime * 0.9 + pos.x * 1.7 + pos.z * 1.3);
  vec4 world = modelMatrix * vec4(pos, 1.0);
  vWorld = world.xyz;
  vNrm = normalize(mat3(modelMatrix) * normal);
  gl_Position = projectionMatrix * viewMatrix * world;
}
`;

const LAVA_FRAG = /* glsl */ `
uniform float uTime;
uniform vec3 uMoltenHot;
uniform vec3 uMoltenMid;
uniform vec3 uCrust;
varying vec3 vWorld;
varying vec3 vNrm;

float hash(vec2 p) {
  return fract(sin(dot(p, vec2(127.1, 311.7))) * 43758.5453);
}
float vnoise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  vec2 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(hash(i), hash(i + vec2(1.0, 0.0)), u.x),
    mix(hash(i + vec2(0.0, 1.0)), hash(i + vec2(1.0, 1.0)), u.x),
    u.y);
}
float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  for (int i = 0; i < 4; i += 1) {
    v += a * vnoise(p);
    p = p * 2.03 + vec2(13.7, 7.3);
    a *= 0.5;
  }
  return v;
}

void main() {
  // Slowly drifting crust field over a hotter flow underneath.
  vec2 drift = vec2(uTime * 0.05, -uTime * 0.035);
  vec2 p = vWorld.xz * 1.2 + drift;
  float warp = fbm(p * 0.8 + uTime * 0.02);
  float crustField = fbm(p + warp * 1.6);
  float veins = 1.0 - abs(crustField * 2.0 - 1.0);   // ridged -> glowing cracks
  veins = pow(smoothstep(0.55, 1.0, veins), 1.4);

  // Dark cooling crust plates with hot rims.
  float crustMask = smoothstep(0.42, 0.66, crustField);
  vec3 hot = mix(uMoltenMid, uMoltenHot, veins);
  vec3 col = mix(hot, uCrust, crustMask * 0.75);

  // Emission flicker keeps it visibly alive even without vertex motion.
  float flicker = 0.9 + 0.1 * sin(uTime * 2.3 + vWorld.x * 2.1)
                      + 0.06 * sin(uTime * 5.1 + vWorld.z * 3.7);
  float glow = (1.0 - crustMask * 0.55) * flicker;

  // Cheap top-light shading so the swell reads in the scene lighting.
  vec3 n = normalize(vNrm);
  float lambert = clamp(dot(n, normalize(vec3(0.35, 0.85, 0.4))), 0.0, 1.0);
  col *= (0.75 + 0.35 * lambert);

  gl_FragColor = vec4(col * (0.85 + glow * 0.65), 1.0);
}
`;

export function createLavaMaterial() {
  return new THREE.ShaderMaterial({
    uniforms: {
      uTime: { value: 0 },
      uMoltenHot: { value: new THREE.Color(0xffb347) },
      uMoltenMid: { value: new THREE.Color(0xff6a1a) },
      uCrust: { value: new THREE.Color(0x3a1206) },
    },
    vertexShader: LAVA_VERT,
    fragmentShader: LAVA_FRAG,
    side: THREE.DoubleSide,
  });
}

function seededRandom(seed) {
  let s = seed >>> 0;
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0;
    return s / 4294967296;
  };
}

export function lavaCellsFromObjects(objects) {
  const seen = new Set();
  const cells = [];
  for (const obj of objects || []) {
    const kind = String(obj?.kind || '').toLowerCase();
    if (kind !== 'lava') continue;
    const x = Number(obj.x);
    const y = Number(obj.y);
    if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
    const key = `${x}|${y}`;
    if (seen.has(key)) continue;
    seen.add(key);
    cells.push({ x, y });
  }
  return cells;
}

/**
 * Merged lava surface over every lava cell, lifted to each cell's terrain
 * elevation. Tiles are subdivided so the world-space swell bends smoothly;
 * adjacent cells displace identically at their shared edge (seamless).
 */
export function lavaSurfaceGeometry(cells, { cellSize = CELL_SIZE, elevationAt = null, feetPerGrid = 5 } = {}) {
  const SUBDIV = 6;
  const tile = new THREE.PlaneGeometry(cellSize, cellSize, SUBDIV, SUBDIV);
  tile.rotateX(-Math.PI / 2);
  const src = tile.attributes.position;
  const srcIndex = tile.index;
  const verts = src.count;
  const positions = new Float32Array(verts * cells.length * 3);
  const indices = [];
  cells.forEach((cell, p) => {
    // World center of the cell (matches MapScene's grid: x*cellSize + half).
    const cx = (cell.x + 0.5) * cellSize;
    const cz = (cell.y + 0.5) * cellSize;
    const baseY = (elevationAt ? elevationAt(cell.x, cell.y) : 0) + 0.018;
    for (let i = 0; i < verts; i += 1) {
      const o = (p * verts + i) * 3;
      positions[o] = src.getX(i) + cx;
      positions[o + 1] = src.getY(i) + baseY;
      positions[o + 2] = src.getZ(i) + cz;
    }
    if (srcIndex) {
      for (let i = 0; i < srcIndex.count; i += 1) {
        indices.push(srcIndex.getX(i) + p * verts);
      }
    }
  });
  tile.dispose();
  const geo = new THREE.BufferGeometry();
  geo.setAttribute('position', new THREE.BufferAttribute(positions, 3));
  geo.setIndex(indices);
  geo.computeVertexNormals();
  return geo;
}

/**
 * Seeded bubble loops per cell: each bubble grows, rises, pops and restarts.
 * Seeding from the cell keeps the choreography stable across state refreshes.
 */
function buildBubbles(cells, { cellSize, elevationAt, feetPerGrid }) {
  const count = Math.min(cells.length * 3, 120);
  if (!count) return null;
  const geo = new THREE.SphereGeometry(0.09, 10, 8);
  const mat = new THREE.MeshStandardMaterial({
    color: 0xff7a1e,
    emissive: 0xffb347,
    emissiveIntensity: 1.2,
    roughness: 0.4,
    transparent: true,
    opacity: 0.9,
  });
  const mesh = new THREE.InstancedMesh(geo, mat, count);
  const seeds = [];
  const dummy = new THREE.Object3D();
  for (let i = 0; i < count; i += 1) {
    const cell = cells[i % cells.length];
    const rand = seededRandom((cell.x * 73856093) ^ (cell.y * 19349663) ^ (i * 83492791));
    seeds.push({
      cell,
      ox: (rand() - 0.5) * 0.62 * cellSize,
      oz: (rand() - 0.5) * 0.62 * cellSize,
      phase: rand(),
      speed: 0.25 + rand() * 0.35,
      size: 0.55 + rand() * 0.9,
    });
    dummy.scale.setScalar(0.001);
    dummy.position.set(0, -10, 0);
    dummy.updateMatrix();
    mesh.setMatrixAt(i, dummy.matrix);
  }
  mesh.instanceMatrix.needsUpdate = true;
  mesh.frustumCulled = false;
  return {
    mesh,
    tick(time) {
      for (let i = 0; i < seeds.length; i += 1) {
        const s = seeds[i];
        const t = (s.phase + time * s.speed) % 1;
        const grow = Math.sin(t * Math.PI);
        const scale = Math.max(0.001, Math.pow(grow, 0.7) * s.size);
        const cx = (s.cell.x + 0.5) * cellSize + s.ox;
        const cz = (s.cell.y + 0.5) * cellSize + s.oz;
        const baseY = (elevationAt ? elevationAt(s.cell.x, s.cell.y) : 0) + 0.012;
        dummy.position.set(cx, baseY + grow * 0.035, cz);
        dummy.scale.set(scale, 0.5 * scale + 0.12 * grow, scale);
        dummy.updateMatrix();
        mesh.setMatrixAt(i, dummy.matrix);
      }
      mesh.instanceMatrix.needsUpdate = true;
    },
  };
}

/**
 * Build the lava layer. Returns { group, tick(dt), dispose() } like the
 * water system so MapScene can drive it from the render loop.
 */
export function addLavaTerrain(root, state, opts = {}) {
  const cellSize = opts.cellSize || CELL_SIZE;
  const feetPerGrid = Number(state?.map?.feet_per_grid) > 0 ? Number(state.map.feet_per_grid) : 5;
  const elevationAt = opts.elevationAt || null;
  const cells = lavaCellsFromObjects(state?.objects);
  if (!cells.length) return null;

  const group = new THREE.Group();
  const material = createLavaMaterial();
  const surface = new THREE.Mesh(lavaSurfaceGeometry(cells, { cellSize, elevationAt, feetPerGrid }), material);
  surface.renderOrder = 2;
  group.add(surface);

  const bubbles = buildBubbles(cells, { cellSize, elevationAt, feetPerGrid });
  if (bubbles) group.add(bubbles.mesh);

  root.add(group);
  let time = 0;
  return {
    group,
    material,
    tick(dt = 0.016) {
      time += dt;
      material.uniforms.uTime.value = time;
      bubbles?.tick(time);
    },
    dispose() {
      root.remove(group);
      surface.geometry.dispose();
      material.dispose();
      if (bubbles) {
        bubbles.mesh.geometry.dispose();
        bubbles.mesh.material.dispose();
      }
    },
  };
}
