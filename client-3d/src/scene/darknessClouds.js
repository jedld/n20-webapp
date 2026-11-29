// Volumetric magical darkness for the 3D tabletop.
//
// Each magical-darkness zone (from the /map_state `darkness` array:
// {x, y, radius_ft, spell_level}) becomes a looming cloud of thick smoke:
// a bounding sphere is ray-marched in the fragment shader against scrolling
// 3D fbm, so the mass reads as dense, churning, volumetric smoke rather
// than a flat decal. The volume is world-space based, animated entirely
// from uTime (no per-frame JS work beyond the uniform update), and a soft
// ground disc anchors it to the board.

import * as THREE from 'three';
import { cellCenter, feetToWorld } from '../geometry.js';

/**
 * Turn raw /map_state darkness zones into validated placements. Pure.
 *
 * @param zones  [{x, y, radius_ft, spell_level}] in grid squares / feet
 * @param opts   {feetPerGrid, cellSize, elevationAt(x, y) -> worldY}
 * @returns      [{x, y, worldX, worldZ, baseY, radiusWorld, centerWorldY, seed}]
 */
export function darknessCloudLayout(zones, opts = {}) {
  const feetPerGrid = Number(opts.feetPerGrid) > 0 ? Number(opts.feetPerGrid) : 5;
  const cellSize = Number(opts.cellSize) > 0 ? Number(opts.cellSize) : 1;
  const elevationAt = typeof opts.elevationAt === 'function' ? opts.elevationAt : () => 0;
  const out = [];
  const seen = new Set();
  for (const zone of zones || []) {
    const x = Number(zone?.x);
    const y = Number(zone?.y);
    const radiusFt = Number(zone?.radius_ft);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(radiusFt) || radiusFt <= 0) {
      continue;
    }
    const key = `${x}|${y}|${radiusFt}`;
    if (seen.has(key)) continue;
    seen.add(key);
    const c = cellCenter(x, y, cellSize);
    const baseY = Number(elevationAt(x, y)) || 0;
    const radiusWorld = feetToWorld(radiusFt, feetPerGrid, cellSize);
    out.push({
      x,
      y,
      worldX: c.x,
      worldZ: c.z,
      baseY,
      radiusWorld,
      // Cloud center floats slightly above the floor so it looms.
      centerWorldY: baseY + radiusWorld * 0.72,
      // Deterministic per-zone variation (stable across state refreshes).
      seed: (Math.abs(x) * 131 + Math.abs(y) * 977 + Math.round(radiusFt)) % 997,
    });
  }
  return out;
}

const NOISE_GLSL = /* glsl */ `
float hash3(vec3 p) {
  return fract(sin(dot(p, vec3(127.1, 311.7, 74.7))) * 43758.5453);
}
float vnoise3(vec3 p) {
  vec3 i = floor(p);
  vec3 f = fract(p);
  vec3 u = f * f * (3.0 - 2.0 * f);
  return mix(
    mix(mix(hash3(i), hash3(i + vec3(1.0, 0.0, 0.0)), u.x),
        mix(hash3(i + vec3(0.0, 1.0, 0.0)), hash3(i + vec3(1.0, 1.0, 0.0)), u.x), u.y),
    mix(mix(hash3(i + vec3(0.0, 0.0, 1.0)), hash3(i + vec3(1.0, 0.0, 1.0)), u.x),
        mix(hash3(i + vec3(0.0, 1.0, 1.0)), hash3(i + vec3(1.0, 1.0, 1.0)), u.x), u.y),
    u.z);
}
float fbm3(vec3 p) {
  float v = 0.0;
  float a = 0.5;
  for (int i = 0; i < 4; i += 1) {
    v += a * vnoise3(p);
    p = p * 2.11 + vec3(9.2, 5.7, 13.3);
    a *= 0.5;
  }
  return v;
}
`;

const VERT = /* glsl */ `
varying vec3 vWorld;
void main() {
  vec4 world = modelMatrix * vec4(position, 1.0);
  vWorld = world.xyz;
  gl_Position = projectionMatrix * viewMatrix * world;
}
`;

const FRAG = /* glsl */ `
uniform float uTime;
uniform vec3 uCenter;
uniform float uRadius;
uniform float uSeed;
uniform float uDensity;
varying vec3 vWorld;

${NOISE_GLSL}

// Smoke density in [0,1] at world point p (0 outside the sphere).
float smokeDensity(vec3 p) {
  vec3 q = (p - uCenter) / uRadius;
  float r = length(q);
  if (r > 1.0) return 0.0;
  // Lumpy, ever-changing billows: two octaves of 3D fbm drifting upward
  // through the volume plus a slower internal churn.
  float t = uTime;
  float d = fbm3(q * 2.4 + vec3(0.0, -t * 0.16, 0.0) + uSeed);
  d += 0.55 * fbm3(q * 5.1 - vec3(t * 0.09, t * 0.05, 0.0) + uSeed * 1.7);
  d /= 1.55;
  float shape = smoothstep(1.0, 0.5, r) * (0.8 + 0.2 * sin(uTime * 0.5 + uSeed));
  return max(0.0, smoothstep(0.30, 0.78, d) * shape) * uDensity;
}

void main() {
  vec3 ro = cameraPosition;
  vec3 rd = normalize(vWorld - cameraPosition);
  // Ray/sphere interval (BackSide render: fragments sit behind the volume).
  vec3 oc = ro - uCenter;
  float b = dot(oc, rd);
  float c = dot(oc, oc) - uRadius * uRadius;
  float disc = b * b - c;
  if (disc <= 0.0) discard;
  float sq = sqrt(disc);
  float t0 = max(0.0, -b - sq);
  float t1 = -b + sq;
  if (t1 <= t0) discard;
  // Start from just inside the entry point so the near shell stays thick.
  if (t0 < 0.0) t0 = 0.0;

  const int STEPS = 26;
  float stepLen = (t1 - t0) / float(STEPS);
  // Keep the mass thick near the camera shell (looming over the board).
  float shellBoost = 1.0 + 0.6 * smoothstep(2.0 * uRadius, 0.0, length(ro - uCenter));

  float transmittance = 1.0;
  vec3 accum = vec3(0.0);
  vec3 smokeColor = vec3(0.025, 0.025, 0.045);
  vec3 rimColor = vec3(0.10, 0.11, 0.17);
  for (int i = 0; i < STEPS; i += 1) {
    float t = t0 + (float(i) + 0.5) * stepLen;
    vec3 p = ro + rd * t;
    float d = smokeDensity(p) * shellBoost;
    if (d <= 0.0) continue;
    float seg = d * stepLen * 1.6;
    // Faint cold scattering toward the outer edge of each puff.
    float scatter = smoothstep(0.75, 0.15, length((p - uCenter) / uRadius));
    accum += (smokeColor + rimColor * scatter * 0.35) * seg * transmittance;
    transmittance *= max(0.0, 1.0 - seg);
    if (transmittance < 0.02) break;
  }
  float alpha = 1.0 - transmittance;
  if (alpha <= 0.004) discard;
  gl_FragColor = vec4(accum / max(alpha, 1e-4), alpha);
}
`;

let sharedGeometry = null;
function boundingSphereGeometry() {
  if (!sharedGeometry) sharedGeometry = new THREE.IcosahedronGeometry(1, 3);
  return sharedGeometry;
}

/** Shader material for one cloud (uniforms animate from uTime). */
export function createDarknessCloudMaterial(placement) {
  return new THREE.ShaderMaterial({
    vertexShader: VERT,
    fragmentShader: FRAG,
    transparent: true,
    depthWrite: false,
    // BackSide fragments start the ray behind the volume; see FRAG.
    side: THREE.BackSide,
    uniforms: {
      uTime: { value: 0 },
      uCenter: {
        value: new THREE.Vector3(placement.worldX, placement.centerWorldY, placement.worldZ),
      },
      uRadius: { value: placement.radiusWorld },
      uSeed: { value: placement.seed },
      uDensity: { value: 1.25 },
    },
  });
}

/** Soft dark pool that grounds the cloud on the tabletop. Sized to the
 *  sphere's own radius so the decal never implies a bigger area than the
 *  spell actually covers. */
function groundDisc(placement) {
  const mesh = new THREE.Mesh(
    new THREE.CircleGeometry(placement.radiusWorld, 48),
    new THREE.MeshBasicMaterial({
      color: 0x05050a,
      transparent: true,
      opacity: 0.6,
      depthWrite: false,
    }),
  );
  mesh.rotation.x = -Math.PI / 2;
  mesh.position.set(placement.worldX, placement.baseY + 0.02, placement.worldZ);
  mesh.renderOrder = 4;
  return mesh;
}

/**
 * Build the darkness clouds for one map state. Returns a group plus
 * { tick(t) } sims to run from the render loop.
 */
export function addDarknessClouds(root, zones, opts = {}) {
  const placements = darknessCloudLayout(zones, opts);
  if (!placements.length) return null;
  const group = new THREE.Group();
  group.name = 'darknessClouds';
  const sims = [];
  for (const placement of placements) {
    const geo = boundingSphereGeometry();
    const material = createDarknessCloudMaterial(placement);
    const cloud = new THREE.Mesh(geo, material);
    // Unit sphere scaled to the volume; the shader works in world space.
    cloud.position.set(placement.worldX, placement.centerWorldY, placement.worldZ);
    cloud.scale.setScalar(placement.radiusWorld);
    cloud.renderOrder = 6;
    group.add(cloud);
    group.add(groundDisc(placement));
    // Subtle looming bob of the whole volume (cheap, JS-side).
    const phase = (placement.seed % 7) * 0.9;
    sims.push({
      tick(t) {
        material.uniforms.uTime.value = t;
        cloud.position.y = placement.centerWorldY + Math.sin(t * 0.45 + phase) * placement.radiusWorld * 0.05;
      },
    });
  }
  root.add(group);
  return { group, sims };
}
