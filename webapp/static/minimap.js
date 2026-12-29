/**
 * Floating minimap for the 2D VTT map.
 *
 * A draggable, hideable panel (bottom-right by default) that renders a
 * compact overview of the current map: the background image (when present),
 * walls / blocked squares, doors, and colored dots for the entities this
 * client can currently see (POV = white, allies = green, enemies = red).
 * Squares that have never been in line of sight are covered with a hatch
 * "unexplored" fog; explored-but-not-currently-visible squares get a lighter
 * veil. Clicking the minimap walks the POV character to that square (full
 * /path + MoveAction flow); Alt/Shift/right-click (or any user without a
 * controllable POV) just recenters the main viewport.
 *
 * All data is read from the tiles the server already rendered for this
 * viewer (`.tile` data attributes), so fog and entity visibility can never
 * leak more than the client is allowed to see. Explored squares persist per
 * map in localStorage. See docs/WEBAPP_BLUEPRINTS.md → "Minimap".
 */
(function () {
  'use strict';

  var UI_STORAGE_KEY = 'n20.minimap.ui.v1';
  var EXPLORED_STORAGE_PREFIX = 'n20.minimap.explored.';
  var MAX_EXPLORED_STORED = 60000;
  var MAX_CANVAS_HEIGHT = 320;
  var MIN_PANEL_WIDTH = 140;
  var MAX_PANEL_WIDTH = 560;

  var state = {
    panel: null,
    canvas: null,
    ctx: null,
    toggleBtn: null,
    visible: true,
    x: null,
    y: null,
    width: 220,
    mapName: null,
    grid: null,        // scanGrid() result
    explored: null,    // Set of "x,y" per current map
    bgImg: null,
    bgSrc: null,
    hatchPattern: null,
    inFlightMove: false,
    rebuildTimer: null,
    saveTimer: null,
    observers: [],
    drawInterval: null,
    initialized: false,
  };

  // ---------------------------------------------------------------- utils --

  function storageGet(key) {
    try {
      return window.localStorage ? window.localStorage.getItem(key) : null;
    } catch (e) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      if (window.localStorage) window.localStorage.setItem(key, value);
    } catch (e) { /* private mode / quota */ }
  }

  function attrTrue(value) {
    return value === 'True' || value === 'true' || value === '1';
  }

  function toast(message) {
    // showMapToast is a top-level engine.js function (window global).
    if (typeof window.showMapToast === 'function') {
      window.showMapToast(message, null, null, 6000);
    }
  }

  function currentMapName() {
    return String(document.body.getAttribute('data-current-map') || '');
  }

  function currentPovUid() {
    return String(document.body.getAttribute('data-pov-entity') || '');
  }

  // -------------------------------------------------------------- fog of war

  function loadExplored(mapName) {
    var set = new Set();
    if (!mapName) return set;
    var raw = storageGet(EXPLORED_STORAGE_PREFIX + mapName);
    if (raw) {
      raw.split(';').forEach(function (entry) {
        if (entry) set.add(entry);
      });
    }
    return set;
  }

  function saveExplored() {
    if (!state.mapName || !state.explored) return;
    if (state.saveTimer) clearTimeout(state.saveTimer);
    state.saveTimer = setTimeout(function () {
      state.saveTimer = null;
      var entries = [];
      state.explored.forEach(function (key) {
        if (entries.length >= MAX_EXPLORED_STORED) return;
        entries.push(key);
      });
      storageSet(EXPLORED_STORAGE_PREFIX + state.mapName, entries.join(';'));
    }, 1200);
  }

  // ------------------------------------------------------------- grid scan --

  /**
   * Build the minimap grid from the tiles currently rendered for this viewer.
   * Pure DOM read — exposed for tests (Minimap.scanGrid).
   */
  function scanGrid() {
    var tiles = document.querySelectorAll('#main-map-area .tiles-container .tile');
    var cells = {};
    var minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;

    for (var i = 0; i < tiles.length; i++) {
      var el = tiles[i];
      var x = parseInt(el.getAttribute('data-coords-x'), 10);
      var y = parseInt(el.getAttribute('data-coords-y'), 10);
      if (isNaN(x) || isNaN(y)) continue;
      var entEl = el.querySelector('.entity');
      var cell = {
        x: x,
        y: y,
        blocked: attrTrue(el.getAttribute('data-blocked')),
        door: attrTrue(el.getAttribute('data-door')),
        difficult: attrTrue(el.getAttribute('data-difficult')),
        // A tile with no .fog-of-war child is in the viewer's line of sight
        // right now (the server already applied the viewer's vision rules).
        visible: !el.querySelector('.fog-of-war'),
        entity: entEl ? {
          uid: entEl.getAttribute('data-id') || '',
          team: entEl.getAttribute('data-team') || '',
          npc: entEl.getAttribute('data-npc') === '1',
          // Server-computed relation to this viewer: 'self' | 'ally' | 'enemy'
          // (empty for viewers with no POV, e.g. the DM).
          relation: entEl.getAttribute('data-relation') || '',
        } : null,
      };
      cells[x + ',' + y] = cell;
      if (x < minX) minX = x;
      if (y < minY) minY = y;
      if (x > maxX) maxX = x;
      if (y > maxY) maxY = y;
    }

    if (maxX < minX) return null;
    return {
      minX: minX,
      minY: minY,
      cols: maxX - minX + 1,
      rows: maxY - minY + 1,
      cells: cells,
    };
  }

  /**
   * Classify an entity dot relative to the viewer's POV. Testable helper.
   * Prefers the server-computed data-relation (battle allies/opposing +
   * group enemies), then the team heuristic, then the NPC heuristic.
   * Returns 'pov' | 'ally' | 'enemy', or null when the viewer has no POV
   * (DM view) and relation/team can't decide — the caller then colors by
   * team palette.
   */
  function classifyEntity(ent, povUid, povTeam) {
    if (!ent) return null;
    if (ent.relation === 'self') return 'pov';
    if (ent.relation === 'ally' || ent.relation === 'enemy') return ent.relation;
    if (povUid && ent.uid === povUid) return 'pov';
    if (ent.team && povTeam) {
      return ent.team === povTeam ? 'ally' : 'enemy';
    }
    if (!povUid) return null;
    // No battle groups (exploration): PCs read as allies, NPCs as hostile.
    return ent.npc ? 'enemy' : 'ally';
  }

  function povTeamFor(grid, povUid) {
    if (!grid || !povUid) return '';
    var cells = grid.cells;
    for (var key in cells) {
      var ent = cells[key].entity;
      if (ent && ent.uid === povUid) return ent.team || '';
    }
    return '';
  }

  // -------------------------------------------------------------- rendering --

  function ensureCanvasSize(grid) {
    var canvas = state.canvas;
    if (!grid) {
      canvas.width = state.width;
      canvas.height = 40;
      return 1;
    }
    var cell = Math.max(
      1,
      Math.floor(Math.min(state.width / grid.cols, MAX_CANVAS_HEIGHT / grid.rows))
    );
    canvas.width = grid.cols * cell;
    canvas.height = grid.rows * cell;
    return cell;
  }

  function hatchPattern(ctx) {
    if (state.hatchPattern) return state.hatchPattern;
    var tile = document.createElement('canvas');
    tile.width = 6;
    tile.height = 6;
    var pctx = tile.getContext('2d');
    if (!pctx) return null;
    pctx.fillStyle = '#0d1017';
    pctx.fillRect(0, 0, 6, 6);
    pctx.strokeStyle = 'rgba(120, 140, 180, 0.18)';
    pctx.lineWidth = 1;
    pctx.beginPath();
    pctx.moveTo(-1, 7);
    pctx.lineTo(7, -1);
    pctx.stroke();
    state.hatchPattern = ctx.createPattern(tile, 'repeat');
    return state.hatchPattern;
  }

  function trackBackgroundImage() {
    var bg = document.querySelector('#main-map-area .image-container img.background-image');
    if (!bg || !bg.getAttribute('src')) {
      state.bgImg = null;
      state.bgSrc = null;
      return null;
    }
    var src = bg.src;
    if (src !== state.bgSrc) {
      state.bgSrc = src;
      state.bgImg = new Image();
      state.bgImg.onload = function () { draw(); };
      state.bgImg.src = src;
    }
    if (state.bgImg && state.bgImg.complete) return state.bgImg;
    return null;
  }

  /** Layout width of the tiles container: inline style first, data-width fallback. */
  function containerWidthPxPx(tilesEl) {
    return parseFloat(tilesEl.style.width) ||
      parseFloat(tilesEl.getAttribute('data-width')) || 0;
  }

  /**
   * Where the background image sits, in grid-tile units relative to the
   * scanned grid. Derived from live client rects so pan/zoom and the
   * map.html tile/image offsets (tiles sit at (x+1)*tile inside the
   * container) are all handled without re-deriving the layout.
   */
  function backgroundPlacement() {
    var tilesEl = document.querySelector('#main-map-area .tiles-container');
    var bgEl = document.querySelector('#main-map-area .image-container img.background-image');
    if (!tilesEl || !bgEl) return null;
    var containerWidthPx = containerWidthPxPx(tilesEl);
    var tileSize = parseInt(tilesEl.getAttribute('data-tile-size'), 10) || 0;
    var tilesRect = tilesEl.getBoundingClientRect();
    var bgRect = bgEl.getBoundingClientRect();
    if (!containerWidthPx || !tileSize || !tilesRect.width || !bgRect.width) return null;
    var scale = tilesRect.width / containerWidthPx;
    var tileDispPx = tileSize * scale;
    var gx = (bgRect.left - tilesRect.left) / tileDispPx - 1;
    var gy = (bgRect.top - tilesRect.top) / tileDispPx - 1;
    var gw = bgRect.width / tileDispPx;
    var gh = bgRect.height / tileDispPx;
    return { gx: gx, gy: gy, gw: gw, gh: gh };
  }

  /** Visible viewport rectangle in grid coordinates (null when unavailable). */
  function viewportRectGrid() {
    var mapArea = document.getElementById('main-map-area');
    var tilesEl = document.querySelector('#main-map-area .tiles-container');
    if (!mapArea || !tilesEl || !state.grid) return null;
    var containerWidthPx = containerWidthPxPx(tilesEl);
    var tileSize = parseInt(tilesEl.getAttribute('data-tile-size'), 10) || 0;
    var tilesRect = tilesEl.getBoundingClientRect();
    var areaRect = mapArea.getBoundingClientRect();
    if (!containerWidthPx || !tileSize || !tilesRect.width) return null;
    var scale = tilesRect.width / containerWidthPx;
    var tileDispPx = tileSize * scale;
    var left = Math.max(tilesRect.left, areaRect.left);
    var top = Math.max(tilesRect.top, areaRect.top);
    var right = Math.min(tilesRect.right, areaRect.right);
    var bottom = Math.min(tilesRect.bottom, areaRect.bottom);
    if (right <= left || bottom <= top) return null;
    // tiles-container pixel (x+1)*tile maps to grid coord x (see map.html).
    return {
      x0: (left - tilesRect.left) / tileDispPx - 1 - state.grid.minX,
      y0: (top - tilesRect.top) / tileDispPx - 1 - state.grid.minY,
      x1: (right - tilesRect.left) / tileDispPx - 1 - state.grid.minX,
      y1: (bottom - tilesRect.top) / tileDispPx - 1 - state.grid.minY,
    };
  }

  function draw() {
    var canvas = state.canvas;
    if (!canvas || !state.visible) return;
    var ctx = canvas.getContext && canvas.getContext('2d');
    if (!ctx) return; // jsdom / unsupported canvas
    state.ctx = ctx;

    var grid = state.grid;
    var cell = ensureCanvasSize(grid);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    ctx.fillStyle = '#14171f';
    ctx.fillRect(0, 0, canvas.width, canvas.height);
    if (!grid) {
      ctx.fillStyle = 'rgba(220, 226, 236, 0.55)';
      ctx.font = '11px sans-serif';
      ctx.fillText('No map data', 8, 24);
      return;
    }

    var gx0 = grid.minX;
    var gy0 = grid.minY;

    // 1. Background art (if the map has one).
    var bgImg = trackBackgroundImage();
    var placed = false;
    if (bgImg && bgImg.naturalWidth > 0) {
      var place = backgroundPlacement();
      if (place) {
        ctx.drawImage(
          bgImg,
          (place.gx - gx0) * cell,
          (place.gy - gy0) * cell,
          place.gw * cell,
          place.gh * cell
        );
        placed = true;
      }
    }
    if (!placed) {
      // Flat terrain fallback so wall/door shapes still read on art-less maps.
      ctx.fillStyle = '#39414f';
      for (var key in grid.cells) {
        var floorCell = grid.cells[key];
        if (!floorCell.blocked) {
          ctx.fillRect((floorCell.x - gx0) * cell, (floorCell.y - gy0) * cell, cell, cell);
        }
      }
    }

    // 2. Difficult terrain tint, walls and doors.
    for (var k in grid.cells) {
      var c = grid.cells[k];
      var px = (c.x - gx0) * cell;
      var py = (c.y - gy0) * cell;
      if (c.difficult && !c.blocked) {
        ctx.fillStyle = 'rgba(70, 130, 90, 0.35)';
        ctx.fillRect(px, py, cell, cell);
      }
      if (c.blocked) {
        ctx.fillStyle = placed ? 'rgba(10, 12, 18, 0.72)' : '#161a22';
        ctx.fillRect(px, py, cell, cell);
        ctx.strokeStyle = 'rgba(190, 200, 215, 0.25)';
        ctx.lineWidth = 1;
        ctx.strokeRect(px + 0.5, py + 0.5, cell - 1, cell - 1);
      }
      if (c.door) {
        ctx.fillStyle = '#c98f3b';
        ctx.fillRect(px + cell * 0.2, py + cell * 0.4, cell * 0.6, Math.max(1, cell * 0.2));
      }
    }

    // 3. Fog: unexplored = hatched, explored-but-not-visible = light veil.
    var pattern = hatchPattern(ctx);
    var explored = state.explored || new Set();
    for (var fy = 0; fy < grid.rows; fy++) {
      for (var fx = 0; fx < grid.cols; fx++) {
        var fcell = grid.cells[(fx + gx0) + ',' + (fy + gy0)];
        var rx = fx * cell;
        var ry = fy * cell;
        if (!fcell) {
          // Outside the rendered tile set: treat as unexplored void.
          ctx.fillStyle = pattern || '#0d1017';
          ctx.fillRect(rx, ry, cell, cell);
          continue;
        }
        if (!fcell.visible) {
          if (explored.has((fcell.x) + ',' + (fcell.y))) {
            ctx.fillStyle = 'rgba(12, 15, 21, 0.55)';
            ctx.fillRect(rx, ry, cell, cell);
          } else {
            ctx.fillStyle = pattern || '#0d1017';
            ctx.fillRect(rx, ry, cell, cell);
          }
        }
      }
    }

    // 4. Entity dots (only entities this viewer can currently see exist in DOM).
    var povUid = currentPovUid();
    var povTeam = povTeamFor(grid, povUid);
    var radius = Math.max(1.5, Math.min(4, cell * 0.3));
    var dots = [];
    for (var ek in grid.cells) {
      var ecell = grid.cells[ek];
      if (ecell.entity && ecell.visible) dots.push(ecell);
    }
    // Per-team palette for viewers without a POV (DM): opposing groups get
    // distinct colors so enemy PCs don't all read as "ally green".
    var PALETTE = ['#3ecf8e', '#f25555', '#4b9fea', '#f5a623', '#b57bff', '#e6e6e6'];
    var teamColors = {};
    dots.forEach(function (dc) {
      var kind = classifyEntity(dc.entity, povUid, povTeam);
      var cx = (dc.x - gx0 + 0.5) * cell;
      var cy = (dc.y - gy0 + 0.5) * cell;
      var color;
      if (kind === 'pov') color = '#ffffff';
      else if (kind === 'enemy') color = '#f25555';
      else if (kind === 'ally') color = '#3ecf8e';
      else {
        var teamKey = dc.entity.team || (dc.entity.npc ? '__npc__' : '__pc__');
        if (!teamColors[teamKey]) {
          teamColors[teamKey] = teamKey === '__npc__' ? '#f25555'
            : teamKey === '__pc__' ? '#3ecf8e'
            : PALETTE[Object.keys(teamColors).length % PALETTE.length];
        }
        color = teamColors[teamKey];
      }
      ctx.beginPath();
      ctx.arc(cx, cy, radius, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      if (kind === 'pov') {
        ctx.strokeStyle = '#ffc857';
        ctx.lineWidth = 1.5;
        ctx.stroke();
      }
    });

    // 5. Viewport indicator (what the main view currently shows).
    var view = viewportRectGrid();
    if (view) {
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.55)';
      ctx.lineWidth = 1;
      ctx.strokeRect(
        view.x0 * cell,
        view.y0 * cell,
        (view.x1 - view.x0) * cell,
        (view.y1 - view.y0) * cell
      );
    }
  }

  // ------------------------------------------------------- rebuild plumbing --

  function rebuild() {
    var mapName = currentMapName();
    if (mapName !== state.mapName) {
      state.mapName = mapName;
      state.explored = loadExplored(mapName);
      state.bgImg = null;
      state.bgSrc = null;
    }
    if (!state.explored) state.explored = loadExplored(mapName);

    state.grid = scanGrid();
    if (state.grid) {
      var dirty = false;
      var cells = state.grid.cells;
      for (var key in cells) {
        if (cells[key].visible && !state.explored.has(key)) {
          state.explored.add(key);
          dirty = true;
        }
      }
      if (dirty) saveExplored();
    }
    draw();
  }

  function scheduleRebuild(delayMs) {
    if (!state.visible) return;
    if (state.rebuildTimer) clearTimeout(state.rebuildTimer);
    state.rebuildTimer = setTimeout(function () {
      state.rebuildTimer = null;
      rebuild();
    }, delayMs == null ? 500 : delayMs);
  }

  // ----------------------------------------------------------- navigation ----

  function panViewportTo(x, y) {
    // centerViewportOnTile is a top-level engine.js function (window global).
    if (typeof window.centerViewportOnTile === 'function') {
      window.centerViewportOnTile(x, y);
    }
  }

  function povSourceCoords(povUid) {
    // getEntityTile / resolveStackPathCoords are engine.js top-level
    // declarations, reachable as bare globals from this later script.
    if (typeof window.getEntityTile === 'function') {
      var $tile = window.jQuery ? window.getEntityTile(povUid) : null;
      if ($tile && $tile.length) {
        if (typeof resolveStackPathCoords === 'function') {
          return resolveStackPathCoords($tile);
        }
        return {
          x: parseInt($tile.attr('data-coords-x'), 10),
          y: parseInt($tile.attr('data-coords-y'), 10),
        };
      }
    }
    var grid = state.grid;
    if (grid) {
      var cells = grid.cells;
      for (var key in cells) {
        var ent = cells[key].entity;
        if (ent && ent.uid === povUid) return { x: cells[key].x, y: cells[key].y };
      }
    }
    return null;
  }

  // utils.js declares `const Utils` at top level (global lexical scope, not a
  // window property), so resolve it the way engine.js does.
  function utilsRef() {
    if (typeof window.Utils !== 'undefined') return window.Utils;
    if (typeof Utils !== 'undefined') return Utils;
    return null;
  }

  /** Click-to-navigate: pathfind + commit a MoveAction for the POV entity. */
  function navigatePovTo(targetX, targetY) {
    var povUid = currentPovUid();
    var U = utilsRef();
    if (!povUid || !U) {
      panViewportTo(targetX, targetY);
      return;
    }
    if (state.inFlightMove) return;
    if (typeof moveMode !== 'undefined' && moveMode) {
      toast('Finish the movement in progress first.');
      return;
    }
    var source = povSourceCoords(povUid);
    if (!source || isNaN(source.x) || isNaN(source.y)) {
      panViewportTo(targetX, targetY);
      return;
    }

    state.inFlightMove = true;
    U.ajaxGet(
      '/path',
      { from: { x: source.x, y: source.y }, to: { x: targetX, y: targetY } },
      function (data) {
        var path = data && data.path;
        var last = path && path.length ? path[path.length - 1] : null;
        var destinationMatches = last
          && Number(last[0]) === Number(targetX)
          && Number(last[1]) === Number(targetY);
        var overBudget = data && data.cost && Number(data.cost.budget) < 0;
        if (!path || !path.length || !destinationMatches
            || data.placeable === false || data.reachable === false
            || data.can_move === false || overBudget) {
          state.inFlightMove = false;
          toast(data && (data.reachable === false || data.can_move === false || overBudget)
            ? 'Not enough movement for this path. Dash or choose a nearer square.'
            : 'No path to that spot.');
          return;
        }
        var onSuccess = function (resp) {
          state.inFlightMove = false;
          if (typeof noteMoveActionCompleted === 'function') {
            try { noteMoveActionCompleted(povUid, resp); } catch (e) { /* noop */ }
          }
          if (resp && resp.status && resp.status !== 'ok') {
            toast(resp.message || 'Could not move there.');
          }
          scheduleRebuild(250);
        };
        var onError = function (body) {
          state.inFlightMove = false;
          var msg = (body && body.message) || 'Could not move there.';
          toast(msg);
        };
        // ajaxPost is a top-level engine.js const (global lexical scope, not
        // a window property): the busy badge + duplicate-POST guards apply.
        if (typeof ajaxPost === 'function') {
          ajaxPost(
            '/action',
            { id: povUid, action: 'MoveAction', opts: {}, path: path, manual_jump: null },
            onSuccess,
            true,
            onError
          );
        } else {
          state.inFlightMove = false;
        }
      },
      function () {
        state.inFlightMove = false;
        toast('Path check failed.');
      }
    );
  }

  function onCanvasClick(e) {
    if (!state.grid || !state.canvas) return;
    var rect = state.canvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    // The canvas is CSS-stretched to the panel width: map the click through
    // the stretch ratio straight into grid cells (cols cells span rect.width).
    var fx = Math.floor((e.clientX - rect.left) * state.grid.cols / rect.width);
    var fy = Math.floor((e.clientY - rect.top) * state.grid.rows / rect.height);
    if (fx < 0 || fy < 0 || fx >= state.grid.cols || fy >= state.grid.rows) return;
    var x = state.grid.minX + fx;
    var y = state.grid.minY + fy;

    var panOnly = e.altKey || e.shiftKey || e.button === 2;
    if (panOnly || !currentPovUid()) {
      panViewportTo(x, y);
      return;
    }
    var explored = state.explored || new Set();
    if (!explored.has(x + ',' + y)) {
      toast('You have not explored that area yet.');
      return;
    }
    navigatePovTo(x, y);
  }

  // -------------------------------------------------------------- panel UI --

  function ensurePanel() {
    if (state.panel) return;

    var panel = document.createElement('div');
    panel.id = 'minimap-panel';
    panel.setAttribute('role', 'region');
    panel.setAttribute('aria-label', 'Map minimap');
    panel.innerHTML =
      '<div class="minimap-header">' +
      '<span class="minimap-title">Minimap</span>' +
      '<span class="minimap-header-buttons">' +
      '<button type="button" class="minimap-btn minimap-hide" title="Hide minimap">&times;</button>' +
      '</span>' +
      '</div>' +
      '<canvas id="minimap-canvas" title="Click to move &middot; Alt/Shift-click to pan"></canvas>' +
      '<div class="minimap-resize" title="Resize"></div>';
    document.body.appendChild(panel);
    state.panel = panel;
    state.canvas = panel.querySelector('#minimap-canvas');

    // Restore saved UI state.
    var saved = null;
    try {
      saved = JSON.parse(storageGet(UI_STORAGE_KEY) || 'null');
    } catch (e) { saved = null; }
    if (saved) {
      state.width = Math.max(MIN_PANEL_WIDTH, Math.min(MAX_PANEL_WIDTH, saved.width || 220));
      if (Number.isFinite(saved.x) && Number.isFinite(saved.y)) {
        state.x = saved.x;
        state.y = saved.y;
      }
    }
    if (state.x == null) {
      state.x = Math.max(8, window.innerWidth - state.width - 24);
      state.y = Math.max(8, window.innerHeight - 380);
    }
    panel.style.left = state.x + 'px';
    panel.style.top = state.y + 'px';
    panel.style.width = state.width + 'px';

    // Drag by the header.
    var header = panel.querySelector('.minimap-header');
    attachDragMove(panel, header);
    attachResize(panel);

    panel.querySelector('.minimap-hide').addEventListener('click', hide);
    state.canvas.addEventListener('click', onCanvasClick);
    state.canvas.addEventListener('contextmenu', function (e) {
      e.preventDefault();
      onCanvasClick(e);
    });
  }

  function attachDragMove(panel, handle) {
    var dragging = false;
    var startX = 0, startY = 0, originX = 0, originY = 0;
    handle.addEventListener('mousedown', function (e) {
      if (e.target.closest('button')) return;
      dragging = true;
      startX = e.clientX;
      startY = e.clientY;
      var rect = panel.getBoundingClientRect();
      originX = rect.left;
      originY = rect.top;
      panel.classList.add('is-dragging');
      e.preventDefault();
    });
    document.addEventListener('mousemove', function (e) {
      if (!dragging) return;
      state.x = Math.max(0, originX + (e.clientX - startX));
      state.y = Math.max(0, originY + (e.clientY - startY));
      panel.style.left = state.x + 'px';
      panel.style.top = state.y + 'px';
    });
    document.addEventListener('mouseup', function () {
      if (!dragging) return;
      dragging = false;
      panel.classList.remove('is-dragging');
      persistUI();
    });
  }

  function attachResize(panel) {
    var handle = panel.querySelector('.minimap-resize');
    var resizing = false;
    var startX = 0, startWidth = 0;
    handle.addEventListener('mousedown', function (e) {
      resizing = true;
      startX = e.clientX;
      startWidth = state.width;
      e.preventDefault();
      e.stopPropagation();
    });
    document.addEventListener('mousemove', function (e) {
      if (!resizing) return;
      state.width = Math.max(
        MIN_PANEL_WIDTH,
        Math.min(MAX_PANEL_WIDTH, startWidth + (e.clientX - startX))
      );
      panel.style.width = state.width + 'px';
      draw();
    });
    document.addEventListener('mouseup', function () {
      if (!resizing) return;
      resizing = false;
      persistUI();
    });
  }

  function persistUI() {
    storageSet(UI_STORAGE_KEY, JSON.stringify({
      x: state.x,
      y: state.y,
      width: state.width,
      visible: state.visible,
    }));
  }

  function ensureToggleButton() {
    if (state.toggleBtn) return;
    // Preferred placement: the main VTT menu's "Minimap" item (index.html,
    // shown to every role). The dock button below is only a fallback for
    // pages without that menu item.
    var menuItem = document.getElementById('minimap-toggle');
    if (menuItem) {
      menuItem.addEventListener('click', toggle);
      state.toggleBtn = menuItem;
      return;
    }
    var $ = window.jQuery;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'minimap-toggle-btn';
    btn.className = 'btn btn-default btn-sm';
    btn.title = 'Show / hide the minimap';
    btn.innerHTML = '<i class="glyphicon glyphicon-screenshot"></i> Minimap';
    btn.addEventListener('click', toggle);
    var $dock = $ && $('#map-chrome-left');
    if ($dock && $dock.length) {
      $dock.append(btn);
    } else {
      document.body.appendChild(btn);
    }
    state.toggleBtn = btn;
  }

  function show() {
    ensurePanel();
    state.visible = true;
    state.panel.style.display = '';
    if (state.toggleBtn) state.toggleBtn.classList.add('is-active');
    rebuild();
    startObservers();
    persistUI();
  }

  function hide() {
    state.visible = false;
    if (state.panel) state.panel.style.display = 'none';
    if (state.toggleBtn) state.toggleBtn.classList.remove('is-active');
    stopObservers();
    persistUI();
  }

  function toggle() {
    if (state.visible) hide();
    else show();
  }

  // ------------------------------------------------------------- observers --

  function startObservers() {
    if (state.observers.length || typeof window.MutationObserver === 'undefined') return;
    var mapArea = document.getElementById('main-map-area');
    if (!mapArea) return;

    // Tile DOM changes (refreshes, moves, map switches) → debounced rebuild.
    var tilesObserver = new MutationObserver(function () {
      scheduleRebuild(500);
    });
    tilesObserver.observe(mapArea, { childList: true, subtree: true });
    state.observers.push(tilesObserver);

    // Viewport pan/zoom (applyViewportTransform sets a style/transform on the
    // image container) → quick redraw of just the viewport rectangle.
    var imageContainer = document.querySelector('#main-map-area .image-container');
    if (imageContainer) {
      var panObserver = new MutationObserver(function () {
        if (state.visible) draw();
      });
      panObserver.observe(imageContainer, {
        attributes: true,
        attributeFilter: ['style', 'transform'],
      });
      state.observers.push(panObserver);
    }

    // Safety net: keep the viewport rectangle fresh even without transform
    // mutations (cheap full draw once per second while the panel is open).
    if (!state.drawInterval) {
      state.drawInterval = setInterval(function () {
        if (state.visible) draw();
      }, 1500);
    }

    window.addEventListener('pagehide', saveExplored);
  }

  function stopObservers() {
    state.observers.forEach(function (obs) {
      try { obs.disconnect(); } catch (e) { /* noop */ }
    });
    state.observers = [];
    if (state.drawInterval) {
      clearInterval(state.drawInterval);
      state.drawInterval = null;
    }
    saveExplored();
  }

  // ------------------------------------------------------------------ init --

  function init() {
    if (state.initialized) return;
    if (!document.getElementById('main-map-area')) return;
    state.initialized = true;

    ensureToggleButton();

    var saved = null;
    try {
      saved = JSON.parse(storageGet(UI_STORAGE_KEY) || 'null');
    } catch (e) { saved = null; }
    if (saved && saved.visible === false) {
      state.visible = false;
    } else {
      show();
    }
  }

  window.Minimap = {
    init: init,
    show: show,
    hide: hide,
    toggle: toggle,
    refresh: rebuild,
    // Test hooks:
    scanGrid: scanGrid,
    classifyEntity: classifyEntity,
    _state: state,
  };

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
