/**
 * Measure tool (static/measure_tool.js) unit tests.
 *
 * Focus: the grid math must mirror natural20/map.py — Chebyshev distance
 * (Map.distance), Chebyshev disc (squares_in_radius), atan(0.5) cone
 * (squares_in_cone), and cardinal-snapped adjacent cube
 * (squares_in_adjacent_cube).
 */
const path = require('path');

// jsdom canvas has no 2D context; the module guards for null everywhere.
HTMLCanvasElement.prototype.getContext = () => null;

const MeasureTool = require(path.join(__dirname, 'measure_tool.js'));
const math = MeasureTool._math;

describe('gapDistanceSquares (Map.distance: Chebyshev, min over squares)', () => {
  test('orthogonal span', () => {
    expect(math.gapDistanceSquares({ x: 0, y: 0 }, { x: 6, y: 0 })).toBe(6);
  });
  test('diagonal counts as one per square (SRD 5.2.1 grid rule)', () => {
    expect(math.gapDistanceSquares({ x: 11, y: 2 }, { x: 5, y: 7 })).toBe(6);
  });
  test('multi-square tokens: overlapping axes contribute no gap', () => {
    // Large (2x2) token anchored at (0,0) covers x 0..1; a Medium token at
    // (1,0) is adjacent, not 1 square away.
    expect(math.gapDistanceSquares({ x: 0, y: 0, mult: 2 }, { x: 1, y: 0 })).toBe(0);
    expect(math.gapDistanceSquares({ x: 0, y: 0, mult: 2 }, { x: 2, y: 0 })).toBe(1);
  });
});

describe('lineSquares', () => {
  test('diagonal path hits every crossed square', () => {
    expect(math.lineSquares({ x: 0, y: 0 }, { x: 2, y: 2 }))
      .toEqual([[0, 0], [1, 1], [2, 2]]);
  });
  test('same square', () => {
    expect(math.lineSquares({ x: 3, y: 3 }, { x: 3, y: 3 })).toEqual([[3, 3]]);
  });
});

describe('radiusSquares (squares_in_radius: Chebyshev disc)', () => {
  test('5 ft = one ring around the center (9 squares)', () => {
    const pts = math.radiusSquares({ x: 4, y: 4 }, 1);
    expect(pts.length).toBe(9);
    expect(pts).toEqual(expect.arrayContaining([[3, 3], [5, 5], [4, 4]]));
    expect(pts).not.toEqual(expect.arrayContaining([[2, 4]]));
  });
});

describe('coneSquares (squares_in_cone: half-apex atan(0.5))', () => {
  test('3-square east cone includes the width==distance edges', () => {
    const pts = math.coneSquares({ x: 0, y: 0 }, { x: 1, y: 0 }, 3);
    expect(pts).toEqual(expect.arrayContaining([
      [1, 0], [2, 0], [3, 0],
      [3, 1], [3, -1],
    ]));
    // (2,±1) sit exactly on the atan(0.5) edge: whether they land inside is
    // a 1-ulp float call, identical in Python and JS — don't pin them.
    const col2 = pts.filter((p) => p[0] === 2).map((p) => p[1]);
    expect(col2).toContain(0);
    expect(col2.length).toBeLessThanOrEqual(3);
    expect(pts).not.toEqual(expect.arrayContaining([[1, 1], [3, 2]])); // 45° / 33°
    expect(pts).not.toEqual(expect.arrayContaining([[0, 0]])); // vertex excluded
  });
});

describe('cubeBlock (squares_in_adjacent_cube: cardinal snap)', () => {
  test('south-facing 3x3 block sits against the origin face', () => {
    const cube = math.cubeBlock({ x: 4, y: 4 }, { x: 4, y: 5 }, 3);
    expect(cube.facing).toBe('S');
    expect(cube.squares.length).toBe(9);
    expect(cube.squares).toEqual(expect.arrayContaining([[3, 5], [4, 7], [5, 7]]));
    expect(cube.squares).not.toEqual(expect.arrayContaining([[4, 4], [4, 3]]));
  });
  test('diagonal click snaps to the dominant (eastward) cardinal', () => {
    const cube = math.cubeBlock({ x: 0, y: 0 }, { x: 1, y: 1 }, 3);
    expect(cube.facing).toBe('E');
    expect(cube.bounds).toEqual([1, 3, -1, 1]);
  });
  test('no direction -> null', () => {
    expect(math.cubeBlock({ x: 0, y: 0 }, { x: 0, y: 0 }, 3)).toBeNull();
  });
});

describe('window wiring', () => {  test('binds the main-menu Measure item and skips the dock button', () => {
    document.body.innerHTML =
      '<div id="map-chrome-left"></div>' +
      '<button id="measure-toggle" class="vtt-menu-item" type="button">Measure</button>';
    let Fresh;
    jest.isolateModules(() => {
      Fresh = require(path.join(__dirname, 'measure_tool.js'));
    });
    expect(Fresh._state.toggleBtn.id).toBe('measure-toggle');
    expect(document.getElementById('measure-toggle-btn')).toBeNull();
    expect(document.getElementById('measure-panel')).not.toBeNull();
  });

  test('falls back to a dock button on pages without the menu item', () => {
    document.body.innerHTML = '<div id="map-chrome-left"></div>';
    let Fresh;
    jest.isolateModules(() => {
      Fresh = require(path.join(__dirname, 'measure_tool.js'));
    });
    const btn = document.getElementById('measure-toggle-btn');
    expect(btn).not.toBeNull();
    expect(btn.parentNode.id).toBe('map-chrome-left');
  });
});

describe('measure mode vs engine map handlers', () => {
  // Mirror the real page: engine.js binds its object-quick-action capture
  // listener on document BEFORE measure_tool.js loads, and jQuery-delegated
  // move-chip / tile handlers on .tiles-container.
  const engineCapture = (e) => {
    const btn = e.target.closest ? e.target.closest('.object-quick-action') : null;
    if (btn) {
      e.preventDefault();
      e.stopPropagation();
      if (e.stopImmediatePropagation) e.stopImmediatePropagation();
    }
  };

  function freshToolWithEngineDom() {
    const $ = require('jquery');
    window.jQuery = $;
    window.$ = $;
    document.body.innerHTML = `
      <div id="map-chrome-left"></div>
      <button id="measure-toggle" class="vtt-menu-item" type="button">Measure</button>
      <div id="main-map-area"><div class="tiles-container" data-tile-size="40">
        <div class="tile" data-coords-x="3" data-coords-y="4">
          <div class="move-quick-action-layer">
            <button type="button" class="move-quick-action"></button>
          </div>
          <div class="entity" data-id="hero" data-token-squares="1" data-label="Hero"></div>
        </div>
        <div class="tile" data-coords-x="9" data-coords-y="4"></div>
      </div></div>`;
    const engineCalls = [];
    document.addEventListener('click', engineCapture, true);
    $('.tiles-container').off();
    $('.tiles-container').on('mousedown', '.tile', () => engineCalls.push('mousedown'));
    $('.tiles-container').on('mouseover', '.tile', () => engineCalls.push('mouseover'));
    $('.tiles-container').on('click', '.move-quick-action', () => engineCalls.push('move-chip'));
    $('.tiles-container').on('click', '.tile', () => engineCalls.push('tile'));
    let M;
    jest.isolateModules(() => {
      M = require(path.join(__dirname, 'measure_tool.js'));
    });
    return { M, engineCalls };
  }

  test('measure mode consumes tile/chip clicks before engine handlers', () => {
    const { M, engineCalls } = freshToolWithEngineDom();
    const chip = document.querySelector('.move-quick-action');
    const tile = document.querySelector('.tile');
    expect(chip).not.toBeNull();
    M.setActive(true);
    try {
      // Entering measure mode strips existing hover move chips.
      expect(document.querySelector('.move-quick-action-layer')).toBeNull();
      // A late-appearing chip (re-injected) still cannot reach the engine.
      tile.appendChild(chip.parentNode); // re-attach the removed chip layer
      chip.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true }));
      chip.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, button: 0 }));
      chip.dispatchEvent(new window.MouseEvent('mouseup', { bubbles: true, button: 0 }));
      chip.dispatchEvent(new window.MouseEvent('click', { bubbles: true, button: 0 }));
      tile.dispatchEvent(new window.MouseEvent('mouseover', { bubbles: true }));
      expect(M._state.a).toEqual({ x: 3, y: 4, mult: 1, label: 'Hero' });
      // The panel status line confirms the click registered, independent
      // of the overlay canvas.
      var status = document.querySelector('#measure-panel .measure-status');
      expect(status.textContent).toContain('Start (3,4) Hero');
      // Hover chips, drags and tile clicks never reach the engine handlers.
      expect(engineCalls).toEqual([]);
    } finally {
      M.setActive(false);
      document.removeEventListener('click', engineCapture, true);
    }
  });

  test('press-drag-release measures across squares in real time', () => {
    const { M, engineCalls } = freshToolWithEngineDom();
    M.setActive(true);
    try {
      const tiles = document.querySelectorAll('.tile');
      const start = tiles[0];
      const end = tiles[1];
      start.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true, button: 0 }));
      // Live preview tracks the drag (computeShape uses state.live).
      end.dispatchEvent(new window.MouseEvent('mousemove', { bubbles: true }));
      expect(M._state.a).toEqual({ x: 3, y: 4, mult: 1, label: 'Hero' });
      expect(M._state.b).toBeNull(); // still in flight
      expect(M._state.live).toMatchObject({ x: 9, y: 4 });
      end.dispatchEvent(new window.MouseEvent('mouseup', { bubbles: true, button: 0 }));
      expect(M._state.b).toMatchObject({ x: 9, y: 4 });
      // The synthetic click after the drag must not start a new span.
      end.dispatchEvent(new window.MouseEvent('click', { bubbles: true, button: 0 }));
      expect(M._state.a).toMatchObject({ x: 3, y: 4 });
      expect(M._state.b).toMatchObject({ x: 9, y: 4 });
      expect(engineCalls).toEqual([]);
    } finally {
      M.setActive(false);
      document.removeEventListener('click', engineCapture, true);
    }
  });

  test('out of measure mode the engine handlers still run', () => {
    const { M, engineCalls } = freshToolWithEngineDom();
    const tile = document.querySelector('.tile');
    tile.dispatchEvent(new window.MouseEvent('click', { bubbles: true, button: 0 }));
    expect(M._state.a).toBeNull();
    expect(engineCalls).toContain('tile');
    document.removeEventListener('click', engineCapture, true);
  });
});
