/* On-board measuring tool for the 3D VTT (all users; docs/VTT_3D.md).
 *
 * Click a token/object/board square, then another: a gold rule is drawn on
 * the tabletop with a distance chip; shape modes preview spell areas:
 * line | sphere | cone | cube. The grid math mirrors natural20/map.py
 * (Chebyshev Map.distance, squares_in_radius/cone/adjacent_cube) so the
 * previews match the engine's real AoE footprints — same as the 2D client's
 * static/measure_tool.js.
 *
 * The math exports are pure (no THREE) so Vitest can pin them headlessly;
 * createMeasureOverlay is the Three/DOM shell (untested, like the other
 * scene builders).
 */
import * as THREE from 'three';
import { cellCenter, feetToWorld } from '../geometry.js';

function disposeObject(obj) {
  obj.traverse?.((child) => {
    child.geometry?.dispose?.();
    const mats = Array.isArray(child.material) ? child.material : child.material ? [child.material] : [];
    for (const m of mats) m?.dispose?.();
  });
}

const CONE_HALF_APERTURE = Math.atan(0.5);
export const MEASURE_COLOR = 0xffd75a;

// ------------------------------------------------------------- pure math ---

export function gapDistanceSquares(a, b) {
  const am = Math.max(1, a.mult || 1);
  const bm = Math.max(1, b.mult || 1);
  const ax2 = a.x + (am - 1);
  const ay2 = a.y + (am - 1);
  const bx2 = b.x + (bm - 1);
  const by2 = b.y + (bm - 1);
  const gx = Math.max(0, Math.max(a.x - bx2, b.x - ax2));
  const gy = Math.max(0, Math.max(a.y - ay2, b.y - ay2));
  return Math.max(gx, gy);
}

export function measureFeet(a, b, feetPerGrid = 5) {
  return gapDistanceSquares(a, b) * feetPerGrid;
}

export function lineSquares(a, b) {
  const dx = b.x - a.x;
  const dy = b.y - a.y;
  const steps = Math.max(Math.abs(dx), Math.abs(dy));
  if (steps === 0) return [[a.x, a.y]];
  const pts = [];
  for (let i = 0; i <= steps; i++) {
    pts.push([Math.round(a.x + (dx * i) / steps), Math.round(a.y + (dy * i) / steps)]);
  }
  return pts;
}

export function radiusSquares(c, radiusSquares) {
  const r = Math.max(0, Math.round(radiusSquares));
  const pts = [];
  for (let x = c.x - r; x <= c.x + r; x++) {
    for (let y = c.y - r; y <= c.y + r; y++) {
      if (Math.max(Math.abs(x - c.x), Math.abs(y - c.y)) <= r) pts.push([x, y]);
    }
  }
  return pts;
}

export function coneSquares(o, dir, rangeSquares) {
  const dx = dir.x - o.x;
  const dy = dir.y - o.y;
  if (dx === 0 && dy === 0) return [];
  const facing = Math.atan2(dy, dx);
  const maxDist = rangeSquares + Math.sqrt(2) / 2;
  const r = Math.max(1, Math.round(rangeSquares));
  const pts = [];
  for (let x = o.x - r; x <= o.x + r; x++) {
    for (let y = o.y - r; y <= o.y + r; y++) {
      if (x === o.x && y === o.y) continue;
      const dist = Math.hypot(x - o.x, y - o.y);
      if (dist > maxDist) continue;
      const delta = (Math.atan2(y - o.y, x - o.x) - facing + Math.PI) % (2 * Math.PI) - Math.PI;
      if (Math.abs(delta) > CONE_HALF_APERTURE) continue;
      pts.push([x, y]);
    }
  }
  return pts;
}

export function cubeBlock(o, dir, sizeSquares) {
  const dx = dir.x - o.x;
  const dy = dir.y - o.y;
  if (dx === 0 && dy === 0) return null;
  let facing;
  if (Math.abs(dx) >= Math.abs(dy)) facing = dx > 0 ? 'E' : 'W';
  else facing = dy > 0 ? 'S' : 'N';
  const n = Math.max(1, Math.round(sizeSquares));
  const half = Math.floor(n / 2);
  let bounds;
  if (facing === 'N') bounds = [o.x - half, o.x + (n - 1 - half), o.y - n, o.y - 1];
  else if (facing === 'S') bounds = [o.x - half, o.x + (n - 1 - half), o.y + 1, o.y + n];
  else if (facing === 'E') bounds = [o.x + 1, o.x + n, o.y - half, o.y + (n - 1 - half)];
  else bounds = [o.x - n, o.x - 1, o.y - half, o.y + (n - 1 - half)];
  const squares = [];
  for (let x = bounds[0]; x <= bounds[1]; x++) {
    for (let y = bounds[2]; y <= bounds[3]; y++) {
      if (x === o.x && y === o.y) continue;
      squares.push([x, y]);
    }
  }
  return { facing, squares, bounds };
}

// ------------------------------------------------------------- 3D shell ---

export function createMeasureOverlay(mapScene) {
  const scene = mapScene.scene;
  const cellSize = mapScene.cellSize;
  const hudLayer = mapScene.hudLayer;
  let group = new THREE.Group();
  group.name = 'measure';
  scene.add(group);
  let chip = null;
  let lastLabel = null; // { text, world: Vector3 } for the hudHooks projector

  const state = {
    active: false,
    shape: 'line',
    sizeFt: 15,
    a: null,
    b: null,
    live: null,
    livePrev: null,
  };

  function fpg() {
    return Number(mapScene.state?.map?.feet_per_grid) || 5;
  }

  function seatY(x, y) {
    const elev = Number(mapScene._elevationY?.(x, y)) || 0;
    return elev + 0.07;
  }

  function clearGroup() {
    disposeObject(group);
    group.clear();
  }

  function cellPlane(x, y, color, opacity = 0.3) {
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(cellSize * 0.92, cellSize * 0.92),
      new THREE.MeshBasicMaterial({ color, transparent: true, opacity, depthWrite: false, side: THREE.DoubleSide }),
    );
    mesh.rotation.x = -Math.PI / 2;
    const c = cellCenter(x, y, cellSize);
    mesh.position.set(c.x, seatY(x, y), c.z);
    return mesh;
  }

  function addCells(pts, color = MEASURE_COLOR, opacity = 0.3) {
    for (const [x, y] of pts) group.add(cellPlane(x, y, color, opacity));
  }

  // Ghost footprint under the cursor before the first anchor: the sphere /
  // cone / cube preview follows the pointer live, aimed along the pointer's
  // recent direction (matches the 2D ruler).
  function ghostShape() {
    const l = state.live;
    const step = fpg();
    const sizeSq = Math.max(1, Math.round(state.sizeFt / step));
    const GHOST = 0xffd65a;
    if (state.shape === 'sphere') {
      addCells(radiusSquares(l, sizeSq), GHOST, 0.14);
      return;
    }
    if (state.shape === 'line') return; // hover cell outline is enough
    const prev = state.livePrev;
    if (!prev || (prev.x === l.x && prev.y === l.y)) return;
    const aim = { x: 2 * l.x - prev.x, y: 2 * l.y - prev.y };
    if (state.shape === 'cone') {
      addCells(coneSquares(l, aim, sizeSq), GHOST, 0.14);
      return;
    }
    const cube = cubeBlock(l, aim, sizeSq);
    if (cube) addCells(cube.squares, GHOST, 0.14);
  }

  // Compass label for a direction vector (matches the 2D ruler readouts).
  function dirLabel(from, to) {
    const dx = to.x - from.x;
    const dy = to.y - from.y;
    if (dx === 0 && dy === 0) return '';
    const adx = Math.abs(dx);
    const ady = Math.abs(dy);
    if (adx >= 2 * ady) return dx > 0 ? 'E' : 'W';
    if (ady >= 2 * adx) return dy > 0 ? 'S' : 'N';
    return (dx > 0 ? 'E' : 'W') + (dy > 0 ? 'S' : 'N');
  }

  function computeShape() {
    const a = state.a;
    if (!a) return null;
    const end = state.b || state.live;
    const step = fpg();
    if (state.shape === 'line') {
      if (!end) return null;
      const sq = gapDistanceSquares(a, end);
      return { kind: 'line', end, squares: lineSquares(a, end), feet: sq * step, squaresCount: sq, dir: dirLabel(a, end) };
    }
    if (state.shape === 'sphere') {
      const rFt = end ? Math.max(5, gapDistanceSquares(a, end) * step) : state.sizeFt;
      return { kind: 'sphere', radiusFt: rFt, squares: radiusSquares(a, rFt / step) };
    }
    if (state.shape === 'cone') {
      if (!end || (end.x === a.x && end.y === a.y)) return null;
      const rangeSq = Math.max(1, state.sizeFt / step);
      return { kind: 'cone', dir: end, rangeSq, squares: coneSquares(a, end, rangeSq), feet: Math.round(rangeSq) * step };
    }
    if (!end || (end.x === a.x && end.y === a.y)) return null;
    const cube = cubeBlock(a, end, Math.max(1, state.sizeFt / step));
    if (!cube) return null;
    return { kind: 'cube', cube };
  }

  function draw() {
    clearGroup();
    lastLabel = null;
    // Ghost footprint before the first anchor (sphere / cone / cube follows
    // the pointer, aimed along the recent movement direction) — matches the
    // 2D ruler.
    if (!state.a) {
      if (state.live) ghostShape();
      return;
    }
    const shape = computeShape();
    const aC = cellCenter(state.a.x, state.a.y, cellSize);
    const aSize = Math.max(1, state.a.mult || 1);
    aC.x += ((aSize - 1) * cellSize) / 2;
    aC.z += ((aSize - 1) * cellSize) / 2;

    // Start marker: a gold band under the anchor (like the POV ring).
    const band = new THREE.Mesh(
      new THREE.RingGeometry(cellSize * 0.42 * aSize, cellSize * 0.46 * aSize, 48),
      new THREE.MeshBasicMaterial({ color: MEASURE_COLOR, transparent: true, opacity: 0.9, depthWrite: false, side: THREE.DoubleSide }),
    );
    band.rotation.x = -Math.PI / 2;
    band.position.set(aC.x, seatY(state.a.x, state.a.y), aC.z);
    group.add(band);
    if (!shape) return;

    if (shape.kind === 'line') {
      addCells(shape.squares);
      const end = shape.end;
      const eSize = Math.max(1, end.mult || 1);
      const eC = cellCenter(end.x, end.y, cellSize);
      eC.x += ((eSize - 1) * cellSize) / 2;
      eC.z += ((eSize - 1) * cellSize) / 2;
      const pts = [];
      for (const [x, y] of lineSquares(state.a, end)) {
        const c = cellCenter(x, y, cellSize);
        pts.push(new THREE.Vector3(c.x, seatY(x, y), c.z));
      }
      const line = new THREE.Line(
        new THREE.BufferGeometry().setFromPoints(pts),
        new THREE.LineBasicMaterial({ color: MEASURE_COLOR, transparent: true, opacity: 0.95 }),
      );
      group.add(line);
      const mid = new THREE.Vector3((aC.x + eC.x) / 2, 0.35, (aC.z + eC.z) / 2);
      lastLabel = {
        text: `${shape.feet} ft\n${shape.squaresCount} ${shape.squaresCount === 1 ? 'square' : 'squares'} · ${shape.dir}`,
        world: mid,
      };
    } else if (shape.kind === 'sphere') {
      addCells(shape.squares);
      const rWorld = feetToWorld(shape.radiusFt, fpg(), cellSize);
      const baseY = seatY(state.a.x, state.a.y);
      const volume = new THREE.Mesh(
        new THREE.SphereGeometry(rWorld, 32, 24),
        new THREE.MeshBasicMaterial({ color: MEASURE_COLOR, transparent: true, opacity: 0.14, depthWrite: false }),
      );
      volume.position.set(aC.x, baseY + rWorld, aC.z);
      group.add(volume);
      const ring = new THREE.Mesh(
        new THREE.RingGeometry(rWorld - cellSize * 0.04, rWorld, 64),
        new THREE.MeshBasicMaterial({ color: MEASURE_COLOR, transparent: true, opacity: 0.7, depthWrite: false, side: THREE.DoubleSide }),
      );
      ring.rotation.x = -Math.PI / 2;
      ring.position.set(aC.x, baseY, aC.z);
      group.add(ring);
      lastLabel = {
        text: `Radius ${shape.radiusFt} ft\nDiameter ${shape.radiusFt * 2} ft`,
        world: new THREE.Vector3(aC.x, baseY + rWorld * 2 + 0.3, aC.z),
      };
    } else if (shape.kind === 'cone') {
      addCells(shape.squares);
      const lenWorld = shape.rangeSq * cellSize;
      const dir = new THREE.Vector3(shape.dir.x - state.a.x, 0, shape.dir.y - state.a.y).normalize();
      const cone = new THREE.Mesh(
        new THREE.ConeGeometry(lenWorld * 0.5, lenWorld, 32, 1, true),
        new THREE.MeshBasicMaterial({ color: MEASURE_COLOR, transparent: true, opacity: 0.18, depthWrite: false, side: THREE.DoubleSide }),
      );
      cone.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), dir);
      const baseY = seatY(state.a.x, state.a.y);
      cone.position.set(aC.x - dir.x * lenWorld * 0.5, baseY + lenWorld * 0.5, aC.z - dir.z * lenWorld * 0.5);
      group.add(cone);
      lastLabel = {
        text: `Length ${shape.feet} ft\nWidth ${shape.feet} ft · facing ${dirLabel(state.a, shape.dir)}`,
        world: new THREE.Vector3(aC.x + dir.x * lenWorld * 0.7, baseY + 0.5, aC.z + dir.z * lenWorld * 0.7),
      };
    } else if (shape.kind === 'cube') {
      addCells(shape.cube.squares);
      const n = Math.max(1, Math.round(state.sizeFt / fpg()));
      const side = n * cellSize;
      const box = new THREE.Mesh(
        new THREE.BoxGeometry(side, side * 0.6, side),
        new THREE.MeshBasicMaterial({ color: MEASURE_COLOR, transparent: true, opacity: 0.16, depthWrite: false }),
      );
      const offs = { E: [1, 0], W: [-1, 0], S: [0, 1], N: [0, -1] }[shape.cube.facing];
      const centerOff = ((n + 1) / 2) * cellSize;
      const baseY = seatY(state.a.x, state.a.y);
      box.position.set(aC.x + offs[0] * centerOff, baseY + side * 0.3, aC.z + offs[1] * centerOff);
      group.add(box);
      lastLabel = {
        text: `${n * fpg()} ft cube\n${n}×${n} squares · facing ${shape.cube.facing}`,
        world: new THREE.Vector3(box.position.x, baseY + side * 0.7, box.position.z),
      };
    }
  }

  // Distance / shape chip: DOM in the token HUD layer, projected each frame
  // (same mechanism as the 3D target range chip — survives camera moves).
  function project() {
    if (!chip) {
      chip = document.createElement('div');
      chip.className = 'token-hp-chip measure-chip';
      hudLayer?.appendChild(chip);
    }
    if (!lastLabel || !state.active) {
      chip.style.display = 'none';
      return;
    }
    const p = mapScene.projectWorld?.(lastLabel.world, 0);
    if (!p || p.behind) {
      chip.style.display = 'none';
      return;
    }
    chip.textContent = lastLabel.text;
    chip.style.display = '';
    chip.style.left = `${p.x}px`;
    chip.style.top = `${p.y}px`;
  }

  function refresh() {
    if (state.active) draw();
  }

  return {
    state,
    project,
    setActive(on) {
      state.active = !!on;
      if (!state.active) {
        this.clear();
        clearGroup();
        lastLabel = null;
      }
    },
    setShape(shape) {
      state.shape = shape;
      state.b = null;
      state.live = null;
      refresh();
    },
    setSizeFt(ft) {
      state.sizeFt = ft;
      refresh();
    },
    click(pt) {
      if (!state.a || state.b) {
        state.a = pt;
        state.b = null;
        state.live = null;
      } else {
        state.b = pt;
        state.live = null;
      }
      draw();
    },
    hover(pt) {
      if (state.b) return;
      if (state.live && (state.live.x !== pt.x || state.live.y !== pt.y)) {
        state.livePrev = state.live;
      }
      state.live = pt;
      draw();
    },
    clear() {
      state.a = null;
      state.b = null;
      state.live = null;
      clearGroup();
      lastLabel = null;
    },
    refresh,
    dispose() {
      if (chip) chip.remove();
      disposeObject(group);
      scene.remove(group);
    },
  };
}
