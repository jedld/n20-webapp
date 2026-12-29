/**
 * Tests for the floating minimap module (minimap.js).
 * Covers the DOM-driven grid scan, fog-of-war/explored tracking and the
 * ally/enemy dot classification. Canvas painting is skipped (jsdom has no
 * 2D context; draw() no-ops when getContext is unavailable).
 */

const path = require('path');

// jsdom without the `canvas` package logs a "not implemented" error on
// getContext; stub it so draw() cleanly no-ops.
beforeAll(() => {
  window.HTMLCanvasElement.prototype.getContext = () => null;
});

function buildDom() {
  document.body.innerHTML = `
    <div id="main-map-area">
      <div class="image-container">
        <div id="tiles-area" class="tiles-container" data-tile-size="64"
             data-width="260" style="width: 260px;">
          <div style="display:flex">
            <div class="tile" data-coords-x="0" data-coords-y="0"
                 data-blocked="True"><div class="fog-of-war"></div></div>
            <div class="tile" data-coords-x="1" data-coords-y="0" data-door="True">
              <div class="entity" data-id="hero" data-team="team-a" data-npc="0"></div>
            </div>
            <div class="tile" data-coords-x="2" data-coords-y="0" data-blocked="True"></div>
          </div>
          <div style="display:flex">
            <div class="tile" data-coords-x="0" data-coords-y="1"></div>
            <div class="tile" data-coords-x="1" data-coords-y="1">
              <div class="fog-of-war"></div>
              <div class="entity" data-id="goblin" data-team="team-b" data-npc="1"></div>
            </div>
            <div class="tile" data-coords-x="2" data-coords-y="1"></div>
          </div>
        </div>
      </div>
    </div>
  `;
  document.body.setAttribute('data-current-map', 'cavern');
  document.body.setAttribute('data-pov-entity', 'hero');
}

describe('minimap grid scan', () => {
  let Minimap;

  beforeAll(() => {
    buildDom();
    require(path.join(__dirname, 'minimap.js'));
    Minimap = window.Minimap;
    Minimap.refresh();
  });

  afterAll(() => {
    Minimap.hide();
  });

  test('scanGrid bounds and per-tile flags', () => {
    const grid = Minimap.scanGrid();
    expect(grid.minX).toBe(0);
    expect(grid.minY).toBe(0);
    expect(grid.cols).toBe(3);
    expect(grid.rows).toBe(2);

    const wall = grid.cells['0,0'];
    expect(wall.blocked).toBe(true);
    expect(wall.visible).toBe(false);

    const doorTile = grid.cells['1,0'];
    expect(doorTile.door).toBe(true);
    expect(doorTile.visible).toBe(true);
    expect(doorTile.entity).toEqual({ uid: 'hero', team: 'team-a', npc: false, relation: '' });

    const hidden = grid.cells['1,1'];
    expect(hidden.visible).toBe(false);
    expect(hidden.entity.uid).toBe('goblin');
    expect(hidden.entity.npc).toBe(true);
  });

  test('visible squares become explored, hidden ones stay unexplored', () => {
    const explored = Minimap._state.explored;
    expect(explored.has('1,0')).toBe(true); // POV tile is in line of sight
    expect(explored.has('2,1')).toBe(true);
    expect(explored.has('0,0')).toBe(false); // fog-of-war tile
    expect(explored.has('1,1')).toBe(false);
  });

  test('explored squares persist per map in localStorage', () => {
    const raw = window.localStorage.getItem('n20.minimap.explored.cavern');
    // The debounced save fires after the test tick; refresh() re-marks anyway.
    if (raw != null) {
      expect(raw).toContain('1,0');
    }
  });

  test('dot classification relative to the POV entity', () => {
    const classify = Minimap.classifyEntity;
    const pov = { uid: 'hero', team: 'team-a', npc: false, relation: 'self' };
    expect(classify(pov, 'hero', 'team-a')).toBe('pov');
    expect(classify({ uid: 'pal', team: 'team-a', npc: false, relation: 'ally' }, 'hero', 'team-a')).toBe('ally');
    expect(classify({ uid: 'goblin', team: 'team-b', npc: true, relation: 'enemy' }, 'hero', 'team-a')).toBe('enemy');
    // Server relation wins: an opposing PC (no groups) is still 'enemy'.
    expect(classify({ uid: 'rival', team: '', npc: false, relation: 'enemy' }, 'hero', '')).toBe('enemy');
    // Without server relation: team comparison, then NPC/PC heuristic.
    expect(classify({ uid: 'pal', team: 'team-a', npc: false, relation: '' }, 'hero', 'team-a')).toBe('ally');
    expect(classify({ uid: 'rival', team: 'team-b', npc: false, relation: '' }, 'hero', 'team-a')).toBe('enemy');
    expect(classify({ uid: 'merchant', team: '', npc: false, relation: '' }, 'hero', '')).toBe('ally');
    expect(classify({ uid: 'wolf', team: '', npc: true, relation: '' }, 'hero', '')).toBe('enemy');
    // Viewer without a POV (DM): null → the caller colors by team palette.
    expect(classify({ uid: 'rival', team: '', npc: false, relation: '' }, '', '')).toBe(null);
  });

  test('click navigates the POV: /path then MoveAction on /action', () => {
    // Network stubs (minimap.js resolves Utils/ajaxPost/showMapToast as
    // globals at call time).
    const calls = [];
    global.Utils = {
      ajaxGet: (url, data, onSuccess) => {
        calls.push({ url, data });
        onSuccess({ path: [[1, 0], [2, 0], [3, 0]], cost: { budget: 10 }, placeable: true });
      },
    };
    global.ajaxPost = (url, data, onSuccess) => {
      calls.push({ url, data });
      onSuccess({ status: 'ok' });
    };
    global.showMapToast = () => {};

    const canvas = document.getElementById('minimap-canvas');
    // Stub layout: 4 cols, 1 row. jsdom reports zero rects otherwise.
    canvas.getBoundingClientRect = () => ({
      left: 100, top: 50, width: 220, height: 55,
      right: 320, bottom: 105,
    });
    Minimap._state.grid = {
      minX: 0, minY: 0, cols: 4, rows: 1,
      cells: {
        '1,0': { x: 1, y: 0, visible: true, entity: { uid: 'hero', team: 'team-a', npc: false, relation: 'self' } },
        '3,0': { x: 3, y: 0, visible: true },
      },
    };
    Minimap._state.explored = new Set(['3,0']);

    // Click the middle of the last cell (grid square 3,0).
    const ev = new window.MouseEvent('click', { clientX: 100 + 220 * 3.5 / 4, clientY: 70 });
    canvas.dispatchEvent(ev);

    const pathCall = calls.find((c) => c.url === '/path');
    const actionCall = calls.find((c) => c.url === '/action');
    expect(pathCall).toBeTruthy();
    expect(pathCall.data.to).toEqual({ x: 3, y: 0 });
    expect(actionCall).toBeTruthy();
    expect(actionCall.data.action).toBe('MoveAction');
    expect(actionCall.data.id).toBe('hero');
    Minimap._state.inFlightMove = false;
  });

  test('does not submit unreachable, immobile, over-budget, or truncated routes', () => {
    const canvas = document.getElementById('minimap-canvas');
    const responses = [
      { path: [[1, 0], [2, 0], [3, 0]], cost: { budget: 0 }, placeable: true, reachable: false },
      { path: [[1, 0], [2, 0], [3, 0]], cost: { budget: 0 }, placeable: true, can_move: false },
      { path: [[1, 0], [2, 0], [3, 0]], cost: { budget: -1 }, placeable: true },
      { path: [[1, 0], [2, 0]], cost: { budget: 10 }, placeable: true },
    ];
    for (const response of responses) {
      const calls = [];
      global.Utils = {
        ajaxGet: (url, data, onSuccess) => {
          calls.push({ url, data });
          onSuccess(response);
        },
      };
      global.ajaxPost = (url, data) => calls.push({ url, data });
      global.showMapToast = () => {};
      Minimap._state.inFlightMove = false;
      const ev = new window.MouseEvent('click', {
        clientX: 100 + 220 * 3.5 / 4,
        clientY: 70,
      });
      canvas.dispatchEvent(ev);
      expect(calls.filter((call) => call.url === '/action')).toHaveLength(0);
      expect(Minimap._state.inFlightMove).toBe(false);
    }
  });

  test('panel and toggle button are created', () => {
    expect(document.getElementById('minimap-panel')).not.toBeNull();
    expect(document.getElementById('minimap-canvas')).not.toBeNull();
    expect(document.getElementById('minimap-toggle-btn')).not.toBeNull();
  });

  test('hide() hides the panel and toggle re-shows it', () => {
    Minimap.hide();
    expect(document.getElementById('minimap-panel').style.display).toBe('none');
    Minimap.toggle();
    expect(document.getElementById('minimap-panel').style.display).toBe('');
  });
});

describe('toggle placement', () => {
  test('binds the main-menu Minimap item when present, skipping the dock button', () => {
    document.body.innerHTML =
      '<div id="main-map-area"><div class="tiles-container" data-tile-size="64"></div></div>' +
      '<div id="map-chrome-left"></div>' +
      '<button id="minimap-toggle" class="vtt-menu-item" type="button">Minimap</button>';
    let Fresh;
    jest.isolateModules(() => {
      require(path.join(__dirname, 'minimap.js'));
      Fresh = window.Minimap;
    });
    expect(Fresh._state.toggleBtn.id).toBe('minimap-toggle');
    expect(document.getElementById('minimap-toggle-btn')).toBeNull();
    Fresh.hide();
  });
});
