import { describe, expect, it } from 'vitest';
import {
  joinPathSegment,
  movementPathColorInfo,
  movementPathReachable,
  movementTerrainStyles,
  pathReaches,
} from './movement.js';

describe('3D movement path joining', () => {
  it('removes only the shared pivot between accumulated and new segments', () => {
    expect(joinPathSegment(
      [[0, 0], [1, 0], [2, 0]],
      [[2, 0], [3, 0]],
    )).toEqual([[0, 0], [1, 0], [2, 0], [3, 0]]);
  });

  it('preserves legitimate repeated squares in a loop', () => {
    const joined = joinPathSegment(
      [[0, 0], [1, 0], [0, 0]],
      [[0, 0], [1, 0]],
    );
    expect(joined).toEqual([[0, 0], [1, 0], [0, 0], [1, 0]]);
    expect(pathReaches(joined, 1, 0)).toBe(true);
  });

  it('handles an empty accumulated route', () => {
    expect(joinPathSegment([], [[0, 0], [1, 0]])).toEqual([[0, 0], [1, 0]]);
  });

  it('keeps direction-specific terrain styling when a route revisits a square', () => {
    const route = [[0, 0], [1, 0], [0, 0], [0, 1], [0, 0]];
    const terrain = [
      { x: 0, y: 0, difficult: false },
      { x: 1, y: 0, difficult: false },
      { x: 0, y: 0, difficult: true },
      { x: 0, y: 1, difficult: false },
      { x: 0, y: 0, difficult: false },
    ];
    expect(movementTerrainStyles(route, terrain)).toEqual([false, true, false, false]);
  });

  it('does not treat an explicit non-difficult fallback entry as difficult', () => {
    expect(movementTerrainStyles(
      [[0, 0], [1, 0]],
      [{ x: 1, y: 0, difficult: false }],
    )).toEqual([false]);
  });
});

describe('3D movement preview metadata guards', () => {
  const route = [[0, 0], [1, 0], [2, 0]];

  it('accepts an exact all-normal route only when reachable is explicit', () => {
    const data = {
      reachable: true,
      path_colors: ['normal', 'normal'],
    };
    expect(movementPathReachable(data, route)).toBe(true);
    expect(movementPathReachable({ ...data, reachable: undefined }, route)).toBe(false);
  });

  it('blocks Dash and unreachable segments even if reachability is missing', () => {
    expect(movementPathReachable({
      path_colors: ['normal', 'dash'],
    }, route)).toBe(false);
    expect(movementPathReachable({
      reachable: true,
      path_colors: ['normal', 'unreachable'],
    }, route)).toBe(false);
  });

  it('fails closed when color metadata has the wrong length', () => {
    const info = movementPathColorInfo(route, ['normal']);
    expect(info.valid).toBe(false);
    expect(info.colors).toEqual(['unreachable', 'unreachable']);
    expect(movementPathReachable({
      reachable: true,
      path_colors: ['normal'],
    }, route)).toBe(false);
  });

  it('retains legacy behavior only when colors are absent', () => {
    expect(movementPathReachable({ reachable: undefined }, route)).toBe(true);
    expect(movementPathColorInfo(route, null)).toEqual({ colors: null, valid: true });
  });
});
