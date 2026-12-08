import { describe, expect, test } from 'vitest';
import {
  gapDistanceSquares,
  measureFeet,
  lineSquares,
  radiusSquares,
  coneSquares,
  cubeBlock,
} from './measure.js';

describe('gapDistanceSquares / measureFeet', () => {
  test('Chebyshev grid distance (SRD 5.2.1: diagonals cost the same)', () => {
    expect(gapDistanceSquares({ x: 11, y: 2 }, { x: 5, y: 7 })).toBe(6);
    expect(measureFeet({ x: 0, y: 0 }, { x: 6, y: 0 }, 5)).toBe(30);
  });
  test('multi-square tokens measure footprint-to-footprint', () => {
    expect(gapDistanceSquares({ x: 0, y: 0, mult: 2 }, { x: 1, y: 0 })).toBe(0);
    expect(gapDistanceSquares({ x: 0, y: 0, mult: 2 }, { x: 2, y: 0 })).toBe(1);
  });
});

describe('shape squares (mirror natural20/map.py)', () => {
  test('line squares', () => {
    expect(lineSquares({ x: 0, y: 0 }, { x: 2, y: 2 })).toEqual([[0, 0], [1, 1], [2, 2]]);
  });
  test('5 ft sphere = 3x3 Chebyshev disc', () => {
    expect(radiusSquares({ x: 2, y: 2 }, 1).length).toBe(9);
  });
  test('cone excludes the vertex and 45-degree flanks', () => {
    const pts = coneSquares({ x: 0, y: 0 }, { x: 1, y: 0 }, 3);
    expect(pts).toContainEqual([3, 0]);
    expect(pts).not.toContainEqual([0, 0]);
    expect(pts).not.toContainEqual([1, 1]);
  });
  test('cube snaps to the dominant cardinal and sits adjacent', () => {
    const cube = cubeBlock({ x: 4, y: 4 }, { x: 4, y: 5 }, 3);
    expect(cube.facing).toBe('S');
    expect(cube.squares.length).toBe(9);
    expect(cube.squares).not.toContainEqual([4, 4]);
    expect(cubeBlock({ x: 0, y: 0 }, { x: 0, y: 0 }, 3)).toBeNull();
  });
});
