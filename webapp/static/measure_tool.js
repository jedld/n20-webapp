/* Measure tool for the 2D VTT — available to every logged-in user.
 *
 * Client-side only (no server round-trips): click a token/object/square to
 * set the start point, then another to set the end, and the ruler draws the
 * span on a dedicated fixed canvas. Shapes:
 *   line   — square-to-square / entity-to-entity span in feet (label)
 *   sphere — radius disc (click center, then an edge square, or use the size)
 *   cone   — D&D 5e cone from the origin toward a second click
 *   cube   — Thunderwave-style directional cube (cardinal-snapped)
 *
 * The grid math deliberately mirrors the engine's authoritative helpers so
 * previews match real spell footprints:
 *   natural20/map.py :: distance (Chebyshev squares), squares_in_radius
 *   (Chebyshev disc), squares_in_cone (half-apex atan(0.5)),
 *   squares_in_adjacent_cube (cardinal-snapped block).
 *
 * UMD: `window.MeasureTool` in the browser, `require()` in jest tests.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.MeasureTool = api;
  }
})(typeof window !== 'undefined' ? window : this, function () {
  var root = typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this);
  var CONE_HALF_APERTURE = Math.atan(0.5); // ≈ 26.565°, distance == width

  // ---------------------------------------------------------------- math ---
  // All pure (DOM-free) so the jest suite can pin the rules down.

  // Chebyshev grid distance between two footprints, multi-square aware:
  // footprints that overlap on an axis contribute 0 gap on that axis
  // (mirrors Map.distance's min-over-squares Chebyshev).
  function gapDistanceSquares(a, b) {
    var am = Math.max(1, a.mult || 1);
    var bm = Math.max(1, b.mult || 1);
    var ax2 = a.x + (am - 1);
    var ay2 = a.y + (am - 1);
    var bx2 = b.x + (bm - 1);
    var by2 = b.y + (bm - 1);
    var gx = Math.max(0, Math.max(a.x - bx2, b.x - ax2));
    var gy = Math.max(0, Math.max(a.y - ay2, b.y - ay2));
    return Math.max(gx, gy);
  }

  // Straight-line squares from a to b (8-directional Bresenham).
  function lineSquares(a, b) {
    var dx = b.x - a.x;
    var dy = b.y - a.y;
    var steps = Math.max(Math.abs(dx), Math.abs(dy));
    var pts = [];
    if (steps === 0) return [[a.x, a.y]];
    for (var i = 0; i <= steps; i++) {
      pts.push([
        Math.round(a.x + (dx * i) / steps),
        Math.round(a.y + (dy * i) / steps),
      ]);
    }
    return pts;
  }

  // Map.squares_in_radius: Chebyshev disc of radius_squares around center.
  function radiusSquares(c, radiusSquares) {
    var r = Math.max(0, Math.round(radiusSquares));
    var pts = [];
    for (var x = c.x - r; x <= c.x + r; x++) {
      for (var y = c.y - r; y <= c.y + r; y++) {
        if (Math.max(Math.abs(x - c.x), Math.abs(y - c.y)) <= r) pts.push([x, y]);
      }
    }
    return pts;
  }

  // Map.squares_in_cone: half-apex atan(0.5) cone from o toward dir,
  // rangeSquares long; the vertex square itself is excluded.
  function coneSquares(o, dir, rangeSquares) {
    var dx = dir.x - o.x;
    var dy = dir.y - o.y;
    if (dx === 0 && dy === 0) return [];
    var facing = Math.atan2(dy, dx);
    var maxDist = rangeSquares + Math.sqrt(2) / 2;
    var r = Math.max(1, Math.round(rangeSquares));
    var pts = [];
    for (var x = o.x - r; x <= o.x + r; x++) {
      for (var y = o.y - r; y <= o.y + r; y++) {
        if (x === o.x && y === o.y) continue;
        var dist = Math.sqrt((x - o.x) * (x - o.x) + (y - o.y) * (y - o.y));
        if (dist > maxDist) continue;
        var delta = (Math.atan2(y - o.y, x - o.x) - facing + Math.PI) % (2 * Math.PI) - Math.PI;
        if (Math.abs(delta) > CONE_HALF_APERTURE) continue;
        pts.push([x, y]);
      }
    }
    return pts;
  }

  // Map.squares_in_adjacent_cube: size x size block whose near face is
  // adjacent to the origin, snapped to the dominant cardinal facing.
  // Returns { facing, squares } (origin excluded), or null for no direction.
  function cubeBlock(o, dir, sizeSquares) {
    var dx = dir.x - o.x;
    var dy = dir.y - o.y;
    if (dx === 0 && dy === 0) return null;
    var facing;
    if (Math.abs(dx) >= Math.abs(dy)) facing = dx > 0 ? 'E' : 'W';
    else facing = dy > 0 ? 'S' : 'N';
    var n = Math.max(1, Math.round(sizeSquares));
    var half = Math.floor(n / 2);
    var bounds;
    if (facing === 'N') bounds = [o.x - half, o.x + (n - 1 - half), o.y - n, o.y - 1];
    else if (facing === 'S') bounds = [o.x - half, o.x + (n - 1 - half), o.y + 1, o.y + n];
    else if (facing === 'E') bounds = [o.x + 1, o.x + n, o.y - half, o.y + (n - 1 - half)];
    else bounds = [o.x - n, o.x - 1, o.y - half, o.y + (n - 1 - half)];
    var pts = [];
    for (var x = bounds[0]; x <= bounds[1]; x++) {
      for (var y = bounds[2]; y <= bounds[3]; y++) {
        if (x === o.x && y === o.y) continue;
        pts.push([x, y]);
      }
    }
    return { facing: facing, squares: pts, bounds: bounds };
  }

  // ---------------------------------------------------------------- state --
  var state = {
    active: false,
    shape: 'line', // line | sphere | cone | cube
    sizeFt: 15, // cone/cube reach; sphere fallback radius
    feetPerGrid: 5,
    a: null, // { x, y, mult, label }
    b: null, // committed second point
    live: null, // hover point before b is set
    canvas: null,
    ctx: null,
    running: false,
    panel: null,
    banner: null,
    bannerHint: null,
    statusEl: null,
    drawErrorLogged: false,
    // press-drag-release measuring state
    drag: { active: false, hadStart: false, pt: null },
    suppressNextClick: false,
    livePrev: null,
  };

  var COLORS = {
    fill: 'rgba(255, 193, 7, 0.22)',
    edge: 'rgba(255, 214, 90, 0.9)',
    line: '#ffd75a',
    text: '#fff3cd',
    chip: 'rgba(24, 32, 48, 0.85)',
  };

  // utils.js declares `const Utils = {...}` at top level, which is a global
  // LEXICAL binding — it is NOT a window property (window.Utils is undefined
  // in the browser). Reference the bare identifier first; fall back to
  // window.Utils for tests/harnesses that attach it there. (Reading only
  // window.Utils silently disabled all drawing: gridOrigin() returned null.)
  function utilsApi() {
    if (typeof Utils !== 'undefined' && Utils) return Utils;
    return root.Utils || null;
  }

  function gridOrigin() {
    var U = utilsApi();
    if (U && U._getMovementGridOrigin) {
      try { return U._getMovementGridOrigin(); } catch (e) { /* not on a map */ }
    }
    return null;
  }

  function tileSizePx() {
    var g = gridOrigin();
    if (g && g.tile) return g.tile;
    var el = document.querySelector('.tiles-container');
    return el ? parseInt(el.getAttribute('data-tile-size'), 10) || 70 : 70;
  }

  // Composite/floor stack offset (same as Utils.drawMovementPath): when the
  // map shows a stack composite, tiles shift; keep marks on the right cells.
  function stackOffset() {
    var U = utilsApi();
    if (U && U.getStackCompositeOffset) {
      try {
        var s = U.getStackCompositeOffset();
        if (s && s.active) return s;
      } catch (e) { /* no stack on this map */ }
    }
    return null;
  }

  // Center pixel of a footprint (multi-square tokens center between squares).
  function centerPx(grid, p) {
    var off = stackOffset();
    var m = Math.max(1, p.mult || 1);
    var gx = p.x + (off ? off.x : 0);
    var gy = p.y + (off ? off.y : 0);
    return {
      x: grid.ox + (gx + (m - 1) / 2) * grid.tile + grid.tile / 2,
      y: grid.oy + (gy + (m - 1) / 2) * grid.tile + grid.tile / 2,
    };
  }

  function squarePx(grid, x, y) {
    var off = stackOffset();
    return {
      x: grid.ox + (x + (off ? off.x : 0)) * grid.tile,
      y: grid.oy + (y + (off ? off.y : 0)) * grid.tile,
    };
  }

  // --------------------------------------------------------------- drawing -
  function fillSquares(grid, pts, fill, edge) {
    var ctx = state.ctx;
    ctx.fillStyle = fill;
    ctx.strokeStyle = edge;
    ctx.lineWidth = 1;
    for (var i = 0; i < pts.length; i++) {
      var p = squarePx(grid, pts[i][0], pts[i][1]);
      ctx.fillRect(p.x + 1, p.y + 1, grid.tile - 2, grid.tile - 2);
      ctx.strokeRect(p.x + 1.5, p.y + 1.5, grid.tile - 3, grid.tile - 3);
    }
  }

  // Multi-line measurement box (primary + secondary readouts).
  function drawLabel(lines, x, y) {
    if (!lines || !lines.length) return;
    var ctx = state.ctx;
    ctx.font = '700 13px system-ui, sans-serif';
    var wMax = 0;
    for (var i = 0; i < lines.length; i++) {
      wMax = Math.max(wMax, ctx.measureText(lines[i]).width);
    }
    var lh = 17;
    var w = wMax + 16;
    var h = lines.length * lh + 8;
    ctx.fillStyle = COLORS.chip;
    if (ctx.roundRect) {
      ctx.beginPath();
      ctx.roundRect(x - w / 2, y - h / 2, w, h, 6);
      ctx.fill();
      ctx.strokeStyle = COLORS.edge;
      ctx.lineWidth = 1;
      ctx.stroke();
    } else {
      ctx.fillRect(x - w / 2, y - h / 2, w, h);
    }
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    for (var j = 0; j < lines.length; j++) {
      ctx.fillStyle = j === 0 ? COLORS.text : 'rgba(255, 243, 205, 0.75)';
      ctx.fillText(lines[j], x, y - h / 2 + lh * (j + 0.5) + 4);
    }
  }

  // Compass label for a direction vector (used by cone/cube readouts).
  function dirLabel(from, to) {
    var dx = to.x - from.x;
    var dy = to.y - from.y;
    if (dx === 0 && dy === 0) return '';
    var adx = Math.abs(dx);
    var ady = Math.abs(dy);
    if (adx >= 2 * ady) return dx > 0 ? 'E' : 'W';
    if (ady >= 2 * adx) return dy > 0 ? 'S' : 'N';
    return (dx > 0 ? 'E' : 'W') + (dy > 0 ? 'S' : 'N');
  }

  function feetLabel(feet) {
    return feet + ' ft';
  }

  function computeShape() {
    // Returns { squares, lines: [primary, secondary...], label, extra } for
    // the current anchors, or null. Readouts update live every frame.
    var a = state.a;
    if (!a) return null;
    var end = state.b || state.live;
    var fpg = state.feetPerGrid;
    if (state.shape === 'line') {
      if (!end) return null;
      var sq = gapDistanceSquares(a, end);
      var ft = sq * fpg;
      return {
        squares: lineSquares(a, end),
        lines: [ft + ' ft', sq + (sq === 1 ? ' square' : ' squares') + ' \u00b7 ' + dirLabel(a, end)],
        label: ft + ' ft',
        end: end,
      };
    }
    if (state.shape === 'sphere') {
      var rFt = end ? Math.max(5, gapDistanceSquares(a, end) * fpg) : state.sizeFt;
      return {
        squares: radiusSquares(a, rFt / fpg),
        lines: ['Radius ' + rFt + ' ft', 'Diameter ' + rFt * 2 + ' ft'],
        label: 'R ' + rFt + ' ft \u00b7 D ' + rFt * 2 + ' ft',
        radiusFt: rFt,
      };
    }
    if (state.shape === 'cone') {
      if (!end || (end.x === a.x && end.y === a.y)) return null;
      var rangeSq = Math.max(1, state.sizeFt / fpg);
      var coneFt = Math.round(rangeSq) * fpg;
      // 5e cone: half-apex atan(0.5), so the mouth width equals the length.
      return {
        squares: coneSquares(a, end, rangeSq),
        lines: ['Length ' + coneFt + ' ft', 'Width ' + coneFt + ' ft \u00b7 facing ' + dirLabel(a, end)],
        label: 'Cone ' + coneFt + ' ft (W ' + coneFt + ')',
        dir: end, rangeSq: rangeSq,
      };
    }
    // cube
    if (!end || (end.x === a.x && end.y === a.y)) return null;
    var n = Math.max(1, Math.round(state.sizeFt / fpg));
    var cube = cubeBlock(a, end, n);
    if (!cube) return null;
    return {
      squares: cube.squares,
      lines: [n * fpg + ' ft cube', n + '\u00d7' + n + ' squares \u00b7 facing ' + cube.facing],
      label: n * fpg + ' ft cube (' + n + '\u00d7' + n + ' ' + cube.facing + ')',
      bounds: cube.bounds,
    };
  }

  // Ghost footprint under the cursor before the first click: the sphere /
  // cone / cube preview follows the pointer live, aimed along the pointer's
  // recent direction, so the shape is visible "during the process" from the
  // very first hover.
  function ghostShape() {
    if (state.a || !state.live) return null;
    var l = state.live;
    var sizeSq = Math.max(1, Math.round(state.sizeFt / state.feetPerGrid));
    if (state.shape === 'sphere') {
      return { squares: radiusSquares(l, sizeSq) };
    }
    if (state.shape === 'line') return null; // hover outline is enough
    var prev = state.livePrev;
    if (!prev || (prev.x === l.x && prev.y === l.y)) return null;
    var aim = { x: 2 * l.x - prev.x, y: 2 * l.y - prev.y };
    if (state.shape === 'cone') {
      return { squares: coneSquares(l, aim, sizeSq) };
    }
    var cube = cubeBlock(l, aim, sizeSq);
    return cube ? { squares: cube.squares } : null;
  }

  function draw() {
    var ctx = state.ctx;
    if (!ctx || !state.canvas) return;
    if (state.canvas.width !== window.innerWidth || state.canvas.height !== window.innerHeight) {
      state.canvas.width = window.innerWidth;
      state.canvas.height = window.innerHeight;
    }
    ctx.clearRect(0, 0, state.canvas.width, state.canvas.height);
    if (!state.active) return;
    var grid = gridOrigin();
    if (!grid) return;

    // Ruler cursor feedback: outline the hovered square.
    var hover = state.b || state.live;
    if (hover) {
      var hp = squarePx(grid, hover.x, hover.y);
      ctx.strokeStyle = 'rgba(255, 255, 255, 0.55)';
      ctx.lineWidth = 2;
      ctx.strokeRect(hp.x + 1, hp.y + 1, grid.tile - 2, grid.tile - 2);
    }

    // Live ghost footprint before the first anchor exists.
    var ghost = ghostShape();
    if (ghost && ghost.squares.length) {
      fillSquares(grid, ghost.squares, 'rgba(255, 193, 7, 0.10)', 'rgba(255, 214, 90, 0.45)');
    }

    var shape = computeShape();
    // Panel readout refresh (only touch the DOM when it changes).
    var liveText = shape ? shape.label : '';
    if (state.liveEl && state.liveEl.textContent !== liveText) {
      state.liveEl.textContent = liveText;
    }
    if (state.a) {
      // Start point ring.
      var c = centerPx(grid, state.a);
      ctx.strokeStyle = COLORS.line;
      ctx.lineWidth = 3;
      ctx.beginPath();
      ctx.arc(c.x, c.y, grid.tile * 0.32, 0, Math.PI * 2);
      ctx.stroke();
      ctx.fillStyle = COLORS.line;
      ctx.beginPath();
      ctx.arc(c.x, c.y, 3.5, 0, Math.PI * 2);
      ctx.fill();
    }
    if (!shape) return;

    fillSquares(grid, shape.squares, COLORS.fill, COLORS.edge);
    var fpg = state.feetPerGrid;

    if (state.shape === 'line' && shape.end) {
      var pa = centerPx(grid, state.a);
      var pb = centerPx(grid, shape.end);
      ctx.strokeStyle = COLORS.line;
      ctx.lineWidth = 3;
      ctx.setLineDash([9, 6]);
      ctx.beginPath();
      ctx.moveTo(pa.x, pa.y);
      ctx.lineTo(pb.x, pb.y);
      ctx.stroke();
      ctx.setLineDash([]);
      drawLabel(shape.lines, (pa.x + pb.x) / 2, (pa.y + pb.y) / 2 - grid.tile * 0.45);
    } else if (state.shape === 'sphere') {
      var cc = centerPx(grid, state.a);
      var rpx = (shape.radiusFt / fpg) * grid.tile + grid.tile / 2;
      ctx.strokeStyle = COLORS.line;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 5]);
      ctx.beginPath();
      ctx.arc(cc.x, cc.y, rpx, 0, Math.PI * 2);
      ctx.stroke();
      ctx.setLineDash([]);
      // Radius spoke so the R readout reads visually.
      ctx.strokeStyle = COLORS.line;
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.moveTo(cc.x, cc.y);
      ctx.lineTo(cc.x + rpx, cc.y);
      ctx.stroke();
      drawLabel(shape.lines, cc.x, cc.y - rpx - 22);
    } else if (state.shape === 'cone' && shape.dir) {
      var oc = centerPx(grid, state.a);
      var facing = Math.atan2(shape.dir.y - state.a.y, shape.dir.x - state.a.x);
      var len = shape.rangeSq * grid.tile;
      ctx.strokeStyle = COLORS.line;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 5]);
      ctx.beginPath();
      ctx.moveTo(oc.x, oc.y);
      ctx.lineTo(oc.x + Math.cos(facing - CONE_HALF_APERTURE) * len, oc.y + Math.sin(facing - CONE_HALF_APERTURE) * len);
      ctx.moveTo(oc.x, oc.y);
      ctx.lineTo(oc.x + Math.cos(facing + CONE_HALF_APERTURE) * len, oc.y + Math.sin(facing + CONE_HALF_APERTURE) * len);
      ctx.arc(oc.x, oc.y, len, facing - CONE_HALF_APERTURE, facing + CONE_HALF_APERTURE);
      ctx.stroke();
      ctx.setLineDash([]);
      drawLabel(shape.lines, oc.x + Math.cos(facing) * len * 0.7, oc.y + Math.sin(facing) * len * 0.7 - 26);
    } else if (state.shape === 'cube' && shape.bounds) {
      var tl = squarePx(grid, shape.bounds[0], shape.bounds[2]);
      var wpx = (shape.bounds[1] - shape.bounds[0] + 1) * grid.tile;
      var hpx = (shape.bounds[3] - shape.bounds[2] + 1) * grid.tile;
      ctx.strokeStyle = COLORS.line;
      ctx.lineWidth = 2;
      ctx.setLineDash([6, 5]);
      ctx.strokeRect(tl.x, tl.y, wpx, hpx);
      ctx.setLineDash([]);
      drawLabel(shape.lines, tl.x + wpx / 2, tl.y - 20);
    }

    // Cursor-following readout: the primary number always tracks the
    // pointer while you drag / hover.
    if (hover && shape.lines && shape.lines.length) {
      var hc = centerPx(grid, hover);
      drawLabel([shape.lines[0]], hc.x + grid.tile * 0.7, hc.y - grid.tile * 0.6);
    }
  }

  function tick() {
    if (!state.running) return;
    // A throwing draw must never kill the rAF chain (the tool would go
    // silently invisible for the rest of the session).
    try {
      draw();
    } catch (e) {
      if (!state.drawErrorLogged && root.console && root.console.error) {
        root.console.error('[measure_tool] draw failed', e);
        state.drawErrorLogged = true;
      }
    }
    root.requestAnimationFrame(tick);
  }

  function startLoop() {
    if (state.running) return;
    state.running = true;
    root.requestAnimationFrame(tick);
  }

  // ------------------------------------------------------------ UI / DOM ---
  function ensureCanvas() {
    if (state.canvas) return state.canvas;
    var canvas = document.createElement('canvas');
    canvas.id = 'measure-canvas';
    canvas.style.position = 'fixed';
    canvas.style.left = '0';
    canvas.style.top = '0';
    canvas.style.zIndex = '950';
    canvas.style.pointerEvents = 'none';
    canvas.width = window.innerWidth;
    canvas.height = window.innerHeight;
    document.body.appendChild(canvas);
    state.canvas = canvas;
    state.ctx = canvas.getContext('2d');
    return canvas;
  }

  var SHAPES = [
    ['line', 'Line'],
    ['sphere', 'Sphere'],
    ['cone', 'Cone'],
    ['cube', 'Cube'],
  ];
  var SIZES = [5, 10, 15, 20, 30, 60];

  function ensurePanel() {
    if (state.panel) return state.panel;
    var panel = document.createElement('div');
    panel.id = 'measure-panel';
    panel.style.display = 'none';
    var head = document.createElement('div');
    head.className = 'measure-panel-title';
    head.textContent = 'Measure';
    panel.appendChild(head);

    var shapes = document.createElement('div');
    shapes.className = 'measure-shapes';
    SHAPES.forEach(function (s) {
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.textContent = s[1];
      btn.dataset.shape = s[0];
      btn.className = state.shape === s[0] ? 'active' : '';
      btn.addEventListener('click', function () {
        state.shape = s[0];
        shapes.querySelectorAll('button').forEach(function (b) {
          b.classList.toggle('active', b.dataset.shape === s[0]);
        });
        state.b = null;
        state.live = null;
        updateStatus();
      });
      shapes.appendChild(btn);
    });
    panel.appendChild(shapes);

    var sizeWrap = document.createElement('label');
    sizeWrap.className = 'measure-size';
    sizeWrap.append('Size ');
    var size = document.createElement('select');
    SIZES.forEach(function (ft) {
      var opt = document.createElement('option');
      opt.value = ft;
      opt.textContent = ft + ' ft';
      if (ft === state.sizeFt) opt.selected = true;
      size.appendChild(opt);
    });
    size.addEventListener('change', function () { state.sizeFt = parseInt(size.value, 10) || 15; });
    sizeWrap.appendChild(size);
    panel.appendChild(sizeWrap);

    var hint = document.createElement('div');
    hint.className = 'measure-hint';
    hint.textContent = 'Click a square, token or object to start; click again to finish. Esc clears.';
    panel.appendChild(hint);

    // Live status line: immediate visible confirmation that a click was
    // registered (independent of the overlay canvas).
    var status = document.createElement('div');
    status.className = 'measure-status';
    panel.appendChild(status);
    state.statusEl = status;

    // Per-frame measurement readout (updated by draw()).
    var live = document.createElement('div');
    live.className = 'measure-live';
    panel.appendChild(live);
    state.liveEl = live;

    var clear = document.createElement('button');
    clear.type = 'button';
    clear.className = 'measure-clear';
    clear.textContent = 'Clear';
    clear.addEventListener('click', clearPoints);
    panel.appendChild(clear);

    var dock = document.getElementById('map-chrome-left');
    (dock || document.body).appendChild(panel);
    state.panel = panel;
    return panel;
  }

  // Mode banner: an unmistakable "MEASURE MODE" chip so it is always clear
  // when clicks are being consumed by the ruler instead of the map.
  function ensureBanner() {
    if (state.banner) return state.banner;
    var banner = document.createElement('div');
    banner.id = 'measure-mode-banner';
    banner.style.display = 'none';
    banner.innerHTML =
      '<span class="measure-mode-title">Measure mode</span>' +
      '<span class="measure-mode-hint">Click a square, token or object to start &middot; Esc to exit</span>';
    document.body.appendChild(banner);
    state.banner = banner;
    state.bannerHint = banner.querySelector('.measure-mode-hint');
    return banner;
  }

  function anchorText(p) {
    var t = '(' + p.x + ',' + p.y + ')';
    return p.label ? t + ' ' + p.label : t;
  }

  // Keep the panel status line and the banner hint in sync with the
  // current anchor state — visible proof that clicks are registering.
  function updateStatus() {
    var msg = '';
    if (state.active) {
      var endWord = state.shape === 'sphere' ? 'the radius edge'
        : (state.shape === 'cone' || state.shape === 'cube') ? 'the facing direction'
        : 'the END point';
      if (!state.a) msg = 'Click a square, token or object to set the START point.';
      else if (!state.b) msg = 'Start ' + anchorText(state.a) + ' \u2014 now click ' + endWord + '.';
      else msg = anchorText(state.a) + ' \u2192 ' + anchorText(state.b) + ' \u00b7 click to start a new span.';
    }
    if (state.statusEl) state.statusEl.textContent = msg;
    if (state.bannerHint) {
      state.bannerHint.textContent = !state.a
        ? 'Click a square, token or object to start'
        : (!state.b ? 'Click to set ' + (state.shape === 'sphere' ? 'the radius'
            : (state.shape === 'cone' || state.shape === 'cube') ? 'the facing' : 'the end')
            : 'Click again to start a new span');
    }
  }

  function ensureToggleButton() {
    if (state.toggleBtn) return;
    // Preferred placement: the main VTT menu's "Measure" item (index.html,
    // shown to every role; engine.js auto-closes the menu on item clicks).
    // The dock button below is only a fallback for pages without that item.
    var menuItem = document.getElementById('measure-toggle');
    if (menuItem) {
      menuItem.addEventListener('click', function () { setActive(!state.active); });
      state.toggleBtn = menuItem;
      return;
    }
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.id = 'measure-toggle-btn';
    btn.className = 'btn btn-default btn-sm';
    btn.title = 'Measure distances and spell areas (line, sphere, cone, cube)';
    btn.innerHTML = '<i class="glyphicon glyphicon-resize-horizontal"></i> Measure';
    btn.addEventListener('click', function () { setActive(!state.active); });
    var dock = document.getElementById('map-chrome-left');
    (dock || document.body).appendChild(btn);
    state.toggleBtn = btn;
  }

  function setActive(on) {
    state.active = !!on;
    ensureCanvas();
    ensurePanel();
    ensureBanner();
    state.panel.style.display = state.active ? '' : 'none';
    state.banner.style.display = state.active ? '' : 'none';
    document.body.classList.toggle('measure-mode', state.active);
    // In combat the turn bar occupies the top center; drop the banner below it.
    document.body.classList.toggle(
      'measure-in-combat',
      state.active && !!document.querySelector('.game-turn-container .current-turn-img')
    );
    if (state.toggleBtn) state.toggleBtn.classList.toggle('active', state.active);
    if (state.active) {
      clearMapHoverUI();
      try {
        var U = utilsApi();
        if (U && U.showToast) {
          U.showToast('Measure mode: click a square, token or object to start.');
        }
      } catch (e) { /* toast helper unavailable */ }
    } else {
      clearPoints();
    }
    if (state.active) startLoop();
    else draw();
    updateStatus();
    try { root.localStorage.setItem('n20.measure.active', state.active ? '1' : '0'); } catch (e) { /* private mode */ }
  }

  function clearPoints() {
    state.a = null;
    state.b = null;
    state.live = null;
    updateStatus();
  }

  function pointFromTileEl(el) {
    var $tile = root.jQuery ? root.jQuery(el) : null;
    if (!$tile) return null;
    var x = parseInt($tile.attr('data-coords-x'), 10);
    var y = parseInt($tile.attr('data-coords-y'), 10);
    if (isNaN(x) || isNaN(y)) return null;
    var pt = { x: x, y: y, mult: 1, label: '' };
    // Snap to a token or map object on the square when present.
    var $ent = $tile.find('.entity').first();
    var $obj = $tile.find('.object-container').first();
    if ($ent.length) {
      pt.mult = parseInt($ent.attr('data-token-squares'), 10) || 1;
      pt.label = $ent.attr('data-label') || '';
    } else if ($obj.length) {
      pt.label = $obj.attr('data-label') || $obj.attr('title') || 'object';
    }
    return pt;
  }

  function handleClick(e) {
    if (!state.active) return;
    // A click that just completed a press-drag-release (or plain click)
    // gesture was already handled by mousedown/mouseup; swallow it.
    if (state.suppressNextClick) {
      state.suppressNextClick = false;
      if (inBattlefield(e)) {
        e.preventDefault();
        e.stopPropagation();
      }
      return;
    }
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return; // POV/focus/etc.
    var target = e.target && e.target.closest ? e.target.closest('.tile') : null;
    var pt = pointFromTileEl(target);
    if (!pt) {
      // Any other click on the battlefield is still consumed in measure
      // mode so map interactions (move chips, popovers, drags) can never
      // fire while measuring.
      if (target || (e.target && e.target.closest && e.target.closest('.tiles-container'))) {
        e.preventDefault();
        e.stopPropagation();
      }
      return;
    }
    // Consume the click (capture phase) so the engine never opens a popover
    // or starts a move drag while measuring.
    e.preventDefault();
    e.stopPropagation();
    if (!state.a || state.b) {
      state.a = pt;
      state.b = null;
      state.live = null;
    } else {
      state.b = pt;
      state.live = null;
    }
    updateStatus();
  }

  function handleMove(e) {
    if (!state.active || state.b) return;
    var pt = pointFromTileEl(e.target && e.target.closest ? e.target.closest('.tile') : null);
    if (!pt) return;
    // Do not treat the start square's hover as the second point before the
    // first click lands; still allow measuring to an adjacent square.
    if (state.live && (state.live.x !== pt.x || state.live.y !== pt.y)) {
      state.livePrev = state.live;
    }
    state.live = pt;
  }

  function inBattlefield(e) {
    return !!(e.target && e.target.closest
      && e.target.closest('.tiles-container, .map-stack-overlay-tiles'));
  }

  // Press / hover suppression while measuring: the hover "Move here" chip,
  // hover movement arrows, token dragging and text selection all start on
  // mousedown / pointerdown / mouseover inside the tile grid. Stopping them
  // at the capture phase (before the engine's bubble handlers on
  // .tiles-container) keeps the map inert for everything except the ruler.
  function handleMapPress(e) {
    if (!state.active || !inBattlefield(e)) return;
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    state.suppressNextClick = false;
    // Press-drag-release measuring: mousedown starts the span, the rAF
    // loop previews it live while dragging, mouseup finishes it.
    if (e.button === 0) {
      var pt = pointFromTileEl(e.target && e.target.closest ? e.target.closest('.tile') : null);
      if (pt) {
        state.drag.pt = pt;
        state.drag.hadStart = !!state.a && !state.b;
        if (!state.drag.hadStart) {
          state.a = pt;
          state.b = null;
          state.live = pt;
        }
        state.drag.active = true;
        updateStatus();
      }
    }
    e.preventDefault();
    e.stopPropagation();
  }

  function handleMapRelease(e) {
    if (!state.active || !state.drag.active) return;
    state.drag.active = false;
    var pt = pointFromTileEl(e.target && e.target.closest ? e.target.closest('.tile') : null);
    if (state.drag.hadStart) {
      // Second click / dragged end: finish the span.
      state.b = pt || state.drag.pt;
      state.live = null;
    } else if (pt && (pt.x !== state.a.x || pt.y !== state.a.y)) {
      // Pressed on the start square and dragged to a different one.
      state.b = pt;
      state.live = null;
    }
    // Plain click with no drag: b stays null so the hover preview and the
    // click-then-click flow still work.
    state.suppressNextClick = true;
    updateStatus();
    e.preventDefault();
    e.stopPropagation();
  }

  function handleMapHover(e) {
    if (!state.active || !inBattlefield(e)) return;
    e.stopPropagation();
  }

  // Drop any hover move chips already on screen when the mode turns on.
  function clearMapHoverUI() {
    try {
      var layers = document.querySelectorAll('.move-quick-action-layer, .object-quick-actions');
      for (var i = 0; i < layers.length; i++) layers[i].remove();
      if (typeof root.clearMoveQuickActionPreview === 'function') {
        root.clearMoveQuickActionPreview();
      }
    } catch (e) { /* engine not on a map */ }
  }

  function handleKey(e) {
    if (e.key !== 'Escape') return;
    if (state.a || state.b || state.live) clearPoints();
    else if (state.active) setActive(false);
  }

  function init() {
    if (state.inited) return;
    state.inited = true;
    ensureToggleButton();
    ensurePanel();
    ensureCanvas();
    ensureBanner();
    // Capture-phase listeners on the document, NOT a jQuery delegate: the
    // engine binds its own click handlers on `.tiles-container` and most of
    // them call stopPropagation() (one path stopImmediatePropagation()), so a
    // bubbled delegate on document never fires. Capture runs before every
    // target/bubble handler; while measure mode is on we consume the event
    // (no action popovers / move drags), and otherwise return without
    // touching it. Capture also survives tile container rebuilds.
    document.addEventListener('click', handleClick, true);
    document.addEventListener('mousedown', handleMapPress, true);
    document.addEventListener('mouseup', handleMapRelease, true);
    document.addEventListener('mouseover', handleMapHover, true);
    document.addEventListener('mousemove', handleMove, true);
    document.addEventListener('keydown', handleKey);
    // Build marker: if the browser ever serves a cached copy of this file,
    // the console tells you immediately (the capture-phase build logs).
    try {
      if (root.console && root.console.info) {
        root.console.info('[measure_tool] capture-phase build loaded');
      }
    } catch (e) { /* no console */ }
    root.addEventListener('resize', function () {
      if (state.canvas) {
        state.canvas.width = window.innerWidth;
        state.canvas.height = window.innerHeight;
      }
    });
    // Feet-per-grid follows the campaign if the map exposes it (the 2D
    // client hardcodes 5 ft squares today; keep one source anyway).
    var ta = document.querySelector('.tiles-container');
    if (ta && ta.getAttribute('data-feet-per-grid')) {
      state.feetPerGrid = parseInt(ta.getAttribute('data-feet-per-grid'), 10) || 5;
    }
    startLoop();
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }

  // Test hooks.
  return {
    init: init,
    setActive: setActive,
    isActive: function () { return state.active; },
    clear: clearPoints,
    _state: state,
    _math: {
      gapDistanceSquares: gapDistanceSquares,
      lineSquares: lineSquares,
      radiusSquares: radiusSquares,
      coneSquares: coneSquares,
      cubeBlock: cubeBlock,
    },
  };
});
