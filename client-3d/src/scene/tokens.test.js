import { describe, expect, it } from 'vitest';
import {
  FLY_HEIGHT,
  isFlyingPose,
  isPronePose,
  tokenBaseY,
  tokenCenterOffset,
  mountedNameplateOffset,
  tokenBillboardHeight,
} from './tokens.js';

describe('token poses', () => {
  it('lays prone and dead tokens on the floor', () => {
    expect(isPronePose({ prone: true })).toBe(true);
    expect(isPronePose({ dead: true })).toBe(true);
    expect(isPronePose({ unconscious: true })).toBe(true);
    expect(isPronePose({})).toBe(false);
    expect(tokenBillboardHeight({ prone: true }, 1)).toBeLessThan(0.1);
  });

  it('lifts flying tokens and ignores fly when prone', () => {
    expect(isFlyingPose({ flying: true })).toBe(true);
    expect(tokenBaseY({ flying: true })).toBe(FLY_HEIGHT);
    expect(isFlyingPose({ flying: true, prone: true })).toBe(false);
    expect(tokenBaseY({ flying: true, prone: true })).toBe(0);
    expect(tokenBaseY({}, { stairY: 0.8 })).toBeCloseTo(0.8);
    expect(tokenBaseY({ flying: true }, { stairY: 0.8 })).toBeCloseTo(FLY_HEIGHT + 0.8);
  });

  it('hovers flying tokens at their altitude_ft above the floor', () => {
    // 10 ft / (5 ft per grid cell) = 2 world cells of hover.
    expect(tokenBaseY({ flying: true, altitude_ft: 10 }, { cellSize: 1, feetPerGrid: 5 }))
      .toBeCloseTo(2);
    // Altitude stacks on top of the cell's terrain elevation.
    expect(tokenBaseY({ flying: true, altitude_ft: 15 }, { stairY: 1.2, cellSize: 1, feetPerGrid: 5 }))
      .toBeCloseTo(3 + 1.2);
    // A flyer just above the ground still gets the minimum hover clearance.
    expect(tokenBaseY({ flying: true, altitude_ft: 1 }, { cellSize: 1, feetPerGrid: 5 }))
      .toBe(FLY_HEIGHT);
    // Walkers never float, even with a stale altitude.
    expect(tokenBaseY({ altitude_ft: 30 }, { cellSize: 1, feetPerGrid: 5 })).toBe(0);
  });

  it('centers riders above their mounts, including flying mounts', () => {
    const rider = { mount_uid: 'horse', mount_size: 2 };
    expect(tokenCenterOffset(rider)).toBe(0.5);
    expect(tokenBaseY(rider, { cellSize: 1, stairY: 0.2 })).toBeCloseTo(1.5);
    expect(tokenBaseY({ ...rider, mount_flying: true, mount_altitude_ft: 10 },
      { cellSize: 1, feetPerGrid: 5 })).toBeCloseTo(3.3);
    expect(mountedNameplateOffset(rider)).toBe(72);
    expect(mountedNameplateOffset({}, true)).toBe(-72);
  });
});
