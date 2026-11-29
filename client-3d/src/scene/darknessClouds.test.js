// Tests for volumetric magical-darkness cloud placement (scene/darknessClouds.js).
import { describe, it, expect } from 'vitest';
import { darknessCloudLayout } from './darknessClouds.js';

const zones = [
  { x: 4, y: 2, radius_ft: 15 },
  { x: 4, y: 2, radius_ft: 15 },          // duplicate: deduped
  { x: 10, y: 10, radius_ft: 25 },        // upcast sphere
  { x: -1, y: 3, radius_ft: 15 },         // negative coords: fine
  { x: 'x', y: 2, radius_ft: 15 },        // invalid coords: skipped
  { x: 5, y: 5, radius_ft: 0 },           // zero radius: skipped
  null,                                    // junk: skipped
];

describe('darknessCloudLayout', () => {
  it('keeps valid zones, deduped, in order', () => {
    const placed = darknessCloudLayout(zones, { feetPerGrid: 5, cellSize: 1 });
    expect(placed.map((p) => [p.x, p.y, p.radiusWorld])).toEqual([
      [4, 2, 3],
      [10, 10, 5],
      [-1, 3, 3],
    ]);
  });

  it('centers on the cell center and floats above the floor', () => {
    const [p] = darknessCloudLayout([{ x: 4, y: 2, radius_ft: 15 }]);
    expect(p.worldX).toBeCloseTo(4.5);
    expect(p.worldZ).toBeCloseTo(2.5);
    expect(p.baseY).toBe(0);
    expect(p.centerWorldY).toBeGreaterThan(0);
    expect(p.radiusWorld).toBeCloseTo(3);
  });

  it('honors elevation and feetPerGrid', () => {
    const [p] = darknessCloudLayout([{ x: 1, y: 1, radius_ft: 10 }], {
      feetPerGrid: 10,
      cellSize: 2,
      elevationAt: (x, y) => (x === 1 && y === 1 ? 1.5 : 0),
    });
    expect(p.radiusWorld).toBeCloseTo(2);
    expect(p.baseY).toBe(1.5);
    expect(p.centerWorldY).toBeCloseTo(1.5 + 2 * 0.72);
  });

  it('seeds are deterministic and vary per zone', () => {
    const a = darknessCloudLayout(zones);
    const b = darknessCloudLayout(zones);
    expect(a.map((p) => p.seed)).toEqual(b.map((p) => p.seed));
    expect(new Set(a.map((p) => p.seed)).size).toBe(a.length);
  });
});
