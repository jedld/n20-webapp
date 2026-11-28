// Tests for the animated 3D lava layer (scene/lava.js).
import { describe, it, expect } from 'vitest';
import {
  lavaCellsFromObjects,
  lavaSurfaceGeometry,
  createLavaMaterial,
} from './lava.js';
import { feetToWorld } from '../geometry.js';

const objects = [
  { kind: 'lava', x: 15, y: 10 },
  { kind: 'lava', x: 16, y: 10 },
  { kind: 'lava', x: 16, y: 10 },          // duplicate: deduped
  { kind: 'LAVA', x: 15, y: 11 },          // case-insensitive
  { kind: 'barrel', x: 3, y: 3 },
  { kind: 'lava' },                          // missing coords: skipped
];

describe('lavaCellsFromObjects', () => {
  it('keeps only valid lava cells, deduped', () => {
    const cells = lavaCellsFromObjects(objects);
    expect(cells).toEqual([
      { x: 15, y: 10 },
      { x: 16, y: 10 },
      { x: 15, y: 11 },
    ]);
  });

  it('returns [] for missing input', () => {
    expect(lavaCellsFromObjects(null)).toEqual([]);
  });
});

describe('lavaSurfaceGeometry', () => {
  it('merges one subdivided quad per cell, centered on the grid', () => {
    const cells = [{ x: 1, y: 2 }, { x: 2, y: 2 }];
    const geo = lavaSurfaceGeometry(cells, { cellSize: 1 });
    const pos = geo.attributes.position;
    const xs = [];
    for (let i = 0; i < pos.count; i += 1) xs.push(pos.getX(i));
    // Cell (1,2) spans x in [1,2], cell (2,2) spans x in [2,3].
    expect(Math.min(...xs)).toBeCloseTo(1, 5);
    expect(Math.max(...xs)).toBeCloseTo(3, 5);
    // Shared edge at x=2 exists for BOTH tiles => seamless contact.
    const shared = xs.filter((x) => Math.abs(x - 2) < 1e-6).length;
    expect(shared).toBeGreaterThanOrEqual(2 * 7); // 7 edge vertices per tile row
    expect(geo.index.count).toBeGreaterThan(0);
  });

  it('lifts each cell to its terrain elevation', () => {
    const cells = [{ x: 0, y: 0 }, { x: 1, y: 0 }];
    const elevationAt = (x) => (x === 0 ? 0 : feetToWorld(-16.4, 5, 1)); // -5 m pit
    const geo = lavaSurfaceGeometry(cells, { cellSize: 1, elevationAt });
    const pos = geo.attributes.position;
    const groundYs = [];
    const pitYs = [];
    for (let i = 0; i < pos.count; i += 1) {
      const x = pos.getX(i);
      // Skip the shared edge (x == 1) which belongs to both cells.
      if (x < 1 - 1e-9) groundYs.push(pos.getY(i));
      else if (x > 1 + 1e-9) pitYs.push(pos.getY(i));
    }
    // A -5 m (16.4 ft) pit sits 3.28 squares deep: verified against the
    // feet->world conversion the terrain uses (feet / feetPerGrid * cell).
    expect(feetToWorld(-16.4, 5, 1)).toBeCloseTo(-3.28, 2);
    expect(Math.max(...groundYs)).toBeCloseTo(0.018, 3);      // baseline + lift
    expect(Math.min(...pitYs)).toBeCloseTo(-3.28 + 0.018, 2); // pit floor lava
  });
});

describe('createLavaMaterial', () => {
  it('exposes an animatable time uniform', () => {
    const mat = createLavaMaterial();
    expect(mat.uniforms.uTime.value).toBe(0);
    mat.uniforms.uTime.value = 1.5;
    expect(mat.uniforms.uTime.value).toBe(1.5);
  });
});
