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

  // Same 8-neighbour order as path_compute.js DIR_OFFSETS.
  const GRID_DIRS = [
    [-1, -1], [-1, 0], [-1, 1],
    [0, -1], [0, 1],
    [1, -1], [1, 0], [1, 1],
  ];

  function gridSnapshot(w, h, blockedKeys) {
    const blocked = new Set(blockedKeys);
    const pass = [];
    const blockedArr = [];
    const empty = [];
    for (let y = 0; y < h; y++) {
      for (let x = 0; x < w; x++) {
        const here = blocked.has(`${x},${y}`);
        blockedArr.push(here);
        empty.push(false);
        let bits = 0;
        if (!here) {
          GRID_DIRS.forEach((off, di) => {
            const nx = x + off[0];
            const ny = y + off[1];
            if (nx < 0 || ny < 0 || nx >= w || ny >= h) return;
            if (blocked.has(`${nx},${ny}`)) return;
            bits |= 1 << di;
          });
        }
        pass.push(bits);
      }
    }
    return {
      width: w,
      height: h,
      feet_per_grid: 5,
      entity: {},
      difficult: empty,
      hazard: empty.slice(),
      door: empty.slice(),
      blocked: blockedArr,
      pass_normal: pass,
      pass_squeeze: pass.slice(),
    };
  }

  test('a diagonal step costs one square, so 30 feet reaches six diagonals', () => {
    const pc = new PathCompute(PathfindingCostMap.fromSnapshot(gridSnapshot(8, 8, [])));
    expect(pc._baseMoveCost(1, 1, [0, 0])).toBe(1);
    const path = pc.computePath(0, 0, 6, 6, { available_movement_cost: 30 });
    expect(path[path.length - 1]).toEqual([6, 6]);
    expect(path.length - 1).toBe(6);
  });

  test('a diagonal cannot cut the corner of one wall', () => {
    const pc = new PathCompute(PathfindingCostMap.fromSnapshot(gridSnapshot(5, 5, ['2,2'])));
    const path = pc.computePath(1, 2, 2, 1);
    expect(path[0]).toEqual([1, 2]);
    expect(path[1]).not.toEqual([2, 1]);
    expect(path[path.length - 1]).toEqual([2, 1]);
  });
});

describe('Diagonal edges in server snapshots', () => {
  // At (0, 0), east is occupied. Southeast is open and both shoulders
  // are clear of terrain. The east edge itself must remain blocked.
  function pathfinder(checked, southeast = true) {
    return new PathCompute(PathfindingCostMap.fromSnapshot({
      width: 2, height: 2, feet_per_grid: 5, entity: {},
      diagonal_edges_checked: checked,
      pass_normal: [(1 << 4) | (southeast ? 1 << 7 : 0), 0, (1 << 3) | (1 << 6), 1 << 1],
      pass_squeeze: [0, 0, 0, 0],
      blocked: [false, true, false, false],
    }));
  }

  test('a server-approved diagonal past a creature remains one step', () => {
    const pc = pathfinder(true);
    expect(pc.computePath(0, 0, 1, 1)).toEqual([[0, 0], [1, 1]]);
    expect(pc.computePath(0, 0, 1, 0)).toBeFalsy();
  });

  test('a wall still requires a detour', () => {
    expect(pathfinder(true, false).computePath(0, 0, 1, 1)).toEqual([[0, 0], [0, 1], [1, 1]]);
  });

  test('legacy snapshots still check both side squares', () => {
    expect(pathfinder(undefined).computePath(0, 0, 1, 1)).toEqual([[0, 0], [0, 1], [1, 1]]);
  });
});
