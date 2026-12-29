import { describe, expect, it } from 'vitest';
import { isClickNotDrag } from './pointer.js';

describe('pointer click validation', () => {
  it('does not treat a pointer-up without a pointer-down as a click', () => {
    expect(isClickNotDrag(null, { x: 10, y: 10 })).toBe(false);
  });

  it('accepts a small click and rejects a drag', () => {
    expect(isClickNotDrag({ x: 10, y: 10 }, { x: 12, y: 12 })).toBe(true);
    expect(isClickNotDrag({ x: 10, y: 10 }, { x: 30, y: 30 })).toBe(false);
  });
});
