const path = require('path');
const fs = require('fs');
const { PathCompute, PathfindingCostMap } = require('./path_compute.js');

// The path_compute fixture lives in the engine (natural20) repo's tests/fixtures/,
// while this test lives in the n20-webapp submodule/subdirectory. Resolve it
// robustly for both the monorepo/submodule layout (CI, GitHub) and a standalone
// n20-webapp checkout (where the fixture is copied alongside the tests).
function _resolvePathVectors() {
  const candidates = [
    // n20-webapp as a subdirectory/submodule of the engine repo (CI, GitHub)
    path.resolve(__dirname, '../../../tests/fixtures/path_compute_vectors.json'),
    // n20-webapp standalone: fixture copied into n20-webapp/tests/fixtures/
    path.resolve(__dirname, '../../tests/fixtures/path_compute_vectors.json'),
  ];
  for (const candidate of candidates) {
    if (fs.existsSync(candidate)) {
      return require(candidate);
    }
  }
  throw new Error(
    `path_compute_vectors.json not found. Tried:\n  - ${candidates[0]}\n  - ${candidates[1]}`
  );
}

const vectors = _resolvePathVectors();

function pathKey(p) {
  if (!p) return 'null';
  return p.map((pt) => `${pt[0]},${pt[1]}`).join('>');
}

function pathMoveCost(costMap, path) {
  if (!path || path.length < 2) {
    return 0;
  }
  const pc = new PathCompute(costMap);
  let total = 0;
  for (let i = 1; i < path.length; i++) {
    total += pc._baseMoveCost(path[i][0], path[i][1], path[i - 1]);
  }
  return total;
}

function pathsEquivalent(costMap, actual, expected) {
  if (pathKey(actual) === pathKey(expected)) {
    return true;
  }
  if (!actual || !expected) {
    return false;
  }
  const a0 = actual[0];
  const e0 = expected[0];
  const aN = actual[actual.length - 1];
  const eN = expected[expected.length - 1];
  if (a0[0] !== e0[0] || a0[1] !== e0[1] || aN[0] !== eN[0] || aN[1] !== eN[1]) {
    return false;
  }
  return pathMoveCost(costMap, actual) === pathMoveCost(costMap, expected);
}

describe('PathCompute (client)', () => {
  vectors.cases.forEach((tc) => {
    if (tc.name === 'multi_destinations') {
      test('multi destination paths match golden vectors', () => {
        const pc = new PathCompute(PathfindingCostMap.fromSnapshot(tc.snapshot));
        Object.entries(tc.paths).forEach(([destKey, expected]) => {
          const [dx, dy] = destKey.split(',').map(Number);
          const actual = pc.computePath(tc.source[0], tc.source[1], dx, dy);
          const costMap = PathfindingCostMap.fromSnapshot(tc.snapshot);
          expect(pathsEquivalent(costMap, actual, expected)).toBe(true);
        });
      });
      return;
    }

    test(`computePath matches Python: ${tc.name}`, () => {
      const pc = new PathCompute(PathfindingCostMap.fromSnapshot(tc.snapshot));
      const opts = {};
      if (tc.door_navigation) {
        opts.door_navigation = true;
      }
      if (tc.available_movement_cost != null) {
        opts.available_movement_cost = tc.available_movement_cost;
      }
      if (tc.accumulated_path) {
        opts.accumulated_path = tc.accumulated_path;
      }
      const actual = pc.computePath(
        tc.source[0],
        tc.source[1],
        tc.destination[0],
        tc.destination[1],
        opts
      );
      const costMap = PathfindingCostMap.fromSnapshot(tc.snapshot);
      expect(pathsEquivalent(costMap, actual, tc.expected_path)).toBe(true);
    });
  });

  test('PathfindingCostMap.fromTiles builds grid from DOM tiles', () => {
    const { JSDOM } = require('jsdom');
    const dom = new JSDOM(`
      <motion.div class="tile" data-coords-x="0" data-coords-y="0" data-difficult="False" data-blocked="False"></motion.div>
      <motion.div class="tile" data-coords-x="1" data-coords-y="0" data-difficult="False" data-blocked="False"></motion.div>
      <motion.div class="tile" data-coords-x="0" data-coords-y="1" data-difficult="True" data-blocked="False"></motion.div>
      <motion.div class="tile" data-coords-x="1" data-coords-y="1" data-difficult="False" data-blocked="True"></motion.div>
    `);
    const costMap = PathfindingCostMap.fromTiles(dom.window.document.querySelectorAll('.tile'));
    expect(costMap).not.toBeNull();
    expect(costMap.width).toBe(2);
    expect(costMap.height).toBe(2);
    expect(costMap.difficult[0]).toBe(false);
    expect(costMap.difficult[2]).toBe(true);
    expect(costMap.blocked[3]).toBe(true);
  });
});

describe('PathCompute elevation costs (mirror of SnapshotPathCompute)', () => {
  // 3x1 strip: (0,0) baseline, (1,0)/(2,0) raised by 2 m (6.56168 ft).
  // Step threshold 0.5 m (1.64042 ft), feet_per_grid 5, no climb speed:
  // climbing 6.56168 ft costs 6.56168 / 5 = 1.312336 extra grids.
  const TWO_M_FT = 2 * 3.28084;

  function elevationSnapshot(overrides) {
    const opts = Object.assign({ ramp: [false, false, false], climbSpeed: 0, flying: false }, overrides || {});
    return {
      version: 1,
      width: 3,
      height: 1,
      feet_per_grid: 5,
      entity: { prone: false, flying: opts.flying, climb_speed: opts.climbSpeed },
      difficult: [false, false, false],
      hazard: [false, false, false],
      door: [false, false, false],
      blocked: [false, false, false],
      pass_normal: [1 << 6, (1 << 1) | (1 << 6), 1 << 1],
      pass_squeeze: [1 << 6, (1 << 1) | (1 << 6), 1 << 1],
      elevation: [0, TWO_M_FT, TWO_M_FT],
      ramp: opts.ramp,
      elevation_step_ft: 0.5 * 3.28084,
    };
  }

  test('climbing a step+ edge adds elevation cost', () => {
    const pc = new PathCompute(PathfindingCostMap.fromSnapshot(elevationSnapshot()));
    expect(pc._baseMoveCost(1, 0, [0, 0])).toBeCloseTo(1 + TWO_M_FT / 5, 5);
    // Flat edge between equal heights: plain cost.
    expect(pc._baseMoveCost(2, 0, [1, 0])).toBeCloseTo(1, 5);
    // Stepping down is free (no climb cost).
    expect(pc._baseMoveCost(0, 0, [1, 0])).toBeCloseTo(1, 5);
  });

  test('ramp/stairs edges have no climb cost', () => {
    const pc = new PathCompute(
      PathfindingCostMap.fromSnapshot(elevationSnapshot({ ramp: [false, true, false] }))
    );
    expect(pc._baseMoveCost(1, 0, [0, 0])).toBeCloseTo(1, 5);
  });

  test('flying ignores elevation', () => {
    const pc = new PathCompute(
      PathfindingCostMap.fromSnapshot(elevationSnapshot({ flying: true }))
    );
    expect(pc._baseMoveCost(1, 0, [0, 0])).toBeCloseTo(1, 5);
  });

  test('climb speed replaces the feet-per-foot cost', () => {
    const pc = new PathCompute(
      PathfindingCostMap.fromSnapshot(elevationSnapshot({ climbSpeed: 2 }))
    );
    expect(pc._baseMoveCost(1, 0, [0, 0])).toBeCloseTo(1 + TWO_M_FT / 2, 5);
  });

  test('climb cost trims the path under a movement budget', () => {
    const pc = new PathCompute(PathfindingCostMap.fromSnapshot(elevationSnapshot()));
    // Full budget: reach (2,0).
    expect(pc.computePath(0, 0, 2, 0, { available_movement_cost: 30 })).toEqual([[0, 0], [1, 0], [2, 0]]);
    // 15 ft: the climb edge costs (1 + 1.312336) * 5 = 11.56 ft, but the
    // second edge brings the total to 16.56 ft > 15, so the path stops at (1,0).
    expect(pc.computePath(0, 0, 2, 0, { available_movement_cost: 15 })).toEqual([[0, 0], [1, 0]]);
  });

  test('fromTiles reads data-elevation/data-ramp and blocks sheer cliffs', () => {
    const { JSDOM } = require('jsdom');
    const dom = new JSDOM(`
      <div class="tile" data-coords-x="0" data-coords-y="0" data-difficult="False" data-blocked="False" data-elevation="0"></div>
      <div class="tile" data-coords-x="1" data-coords-y="0" data-difficult="False" data-blocked="False" data-elevation="20"></div>
    `);
    const costMap = PathfindingCostMap.fromTiles(dom.window.document.querySelectorAll('.tile'));
    expect(costMap.elevation).toEqual([0, 20]);
    // 20 ft delta > default max climb (15 ft): edge not passable on foot.
    const pc = new PathCompute(costMap);
    expect(pc.computePath(0, 0, 1, 0)).toBeNull();

    const rampDom = new JSDOM(`
      <div class="tile" data-coords-x="0" data-coords-y="0" data-difficult="False" data-blocked="False" data-elevation="0"></div>
      <div class="tile" data-coords-x="1" data-coords-y="0" data-difficult="False" data-blocked="False" data-elevation="20" data-ramp="True"></div>
    `);
    const rampMap = PathfindingCostMap.fromTiles(rampDom.window.document.querySelectorAll('.tile'));
    expect(rampMap.ramp).toEqual([false, true]);
    // Ramp keeps the edge walkable, with no vertical climb cost.
    const rampPc = new PathCompute(rampMap);
    expect(rampPc.computePath(0, 0, 1, 0)).toEqual([[0, 0], [1, 0]]);
    expect(rampPc._baseMoveCost(1, 0, [0, 0])).toBeCloseTo(1, 5);
  });
});
