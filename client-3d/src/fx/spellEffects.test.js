import { describe, it, expect, vi, afterEach } from 'vitest';
import { playSpellEffect } from './SpellEffects.js';

function mockFx() {
  const calls = [];
  const world = { clone: () => ({ x: 0, y: 0, z: 0 }) };
  const fx = {
    resolveWorld: (v) => (v ? world : null),
    projectile: (o) => calls.push(['projectile', o]),
    beam: (o) => calls.push(['beam', o]),
    burst: (o) => calls.push(['burst', o]),
    cellGlow: (s) => calls.push(['cellGlow', s]),
    lingeringFire: (o) => calls.push(['lingeringFire', o]),
  };
  return { fx, calls };
}

describe('fireball VFX (spell and necklace both key on "fireball")', () => {
  afterEach(() => vi.useRealTimers());

  it('plays projectile + burst and lingers fire on the footprint', async () => {
    vi.useFakeTimers();
    const { fx, calls } = mockFx();
    const payload = {
      spell: 'fireball',
      special_effect: 'fireball',
      source: 'caster-uid',
      target: [5, 5],
      target_pos: [5, 5],
      target_squares: [[5, 5], [5, 6], [6, 5]],
      lingering: { kind: 'fire', seconds: 6 },
    };
    const done = playSpellEffect({ fx }, 'fireball', payload);
    await vi.advanceTimersByTimeAsync(2500);
    await done;
    const kinds = calls.map((c) => c[0]);
    expect(kinds).toContain('projectile');
    expect(kinds).toContain('burst');
    // useSquares: the exact footprint glows on the floor.
    const glow = calls.find((c) => c[0] === 'cellGlow');
    expect(glow).toBeTruthy();
    expect(glow[1]).toHaveLength(3);
    const linger = calls.find((c) => c[0] === 'lingeringFire');
    expect(linger).toBeTruthy();
    expect(linger[1].seconds).toBe(6);
    expect(linger[1].cells).toHaveLength(3);
  });

  it('skips the lingering aftermath when the payload does not ask for it', async () => {
    vi.useFakeTimers();
    const { fx, calls } = mockFx();
    const done = playSpellEffect({ fx }, 'thunderwave', {
      spell: 'thunderwave',
      target_pos: [2, 2],
      target_squares: [[2, 2]],
    });
    await vi.advanceTimersByTimeAsync(1500);
    await done;
    expect(calls.some((c) => c[0] === 'lingeringFire')).toBe(false);
  });
});

describe('chain lightning VFX (caster -> primary -> bolt squares)', () => {
  afterEach(() => vi.useRealTimers());

  it('beams the primary then staggers a beam+burst per bolt square', async () => {
    vi.useFakeTimers();
    const { fx, calls } = mockFx();
    const payload = {
      spell: 'chain_lightning',
      special_effect: 'chain_lightning',
      source: 'caster-uid',
      source_pos: [0, 0],
      target: 'primary-uid',
      target_pos: [8, 6],
      bolts: [[7, 6], [8, 4], [6, 5]],
    };
    const done = playSpellEffect({ fx }, 'chain_lightning', payload);
    // Primary arc fires immediately.
    expect(calls.filter((c) => c[0] === 'beam')).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(2000);
    await done;
    // One beam per bolt square as well (3 leaps + the initial strike).
    expect(calls.filter((c) => c[0] === 'beam')).toHaveLength(4);
    // Every bolt square gets an impact burst.
    expect(calls.filter((c) => c[0] === 'burst')).toHaveLength(4);
  });

  it('still strikes the primary when there is nobody to leap to', async () => {
    vi.useFakeTimers();
    const { fx, calls } = mockFx();
    const done = playSpellEffect({ fx }, 'chain_lightning', {
      spell: 'chain_lightning',
      source: 'caster-uid',
      source_pos: [0, 0],
      target: 'primary-uid',
      target_pos: [8, 6],
      bolts: [],
    });
    await vi.advanceTimersByTimeAsync(1500);
    await done;
    expect(calls.filter((c) => c[0] === 'beam')).toHaveLength(1);
  });
});
