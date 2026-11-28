/* Elevation authoring in edit mode — group paint groups + per-tile overrides.

Two separately-managed layers (docs/ELEVATION.md):

* Groups tab  — ``map.elevation_regions`` paint groups (rect / circle /
  polygon). Click-drag two corners (rect/circle) or click vertices (polygon).
* Tiles tab   — ``map.elevation_overrides`` individual squares. Paint / erase
  with click-drag; an override always prevails over a group-level value.
*/

(function (window, $) {
  'use strict';

  const VALUE_MODES = {
    elevation: 'Set to',
    raise: 'Raise by',
    lower: 'Lower by',
  };

  const state = {
    tab: 'groups',
    mode: null, // rect | circle | polygon | resize | paint | erase
    regions: [],
    overrides: [],
    size: null, // [w, h] from the server
    gridRows: [],
    selected: null, // region index
    corners: [], // two-click rect/circle draft
    points: [], // polygon vertices
    paintStart: null,
    paintEnd: null,
    painting: false,
  };

  let elevationActive = false;
  let $panel = null;

  function isEditMode() {
    return String($('body').attr('data-edit-mode') || '').toLowerCase() === 'true';
  }

  function currentMapName() {
    const meta = document.querySelector('.map-metadata');
    if (meta) {
      const stackMap = meta.getAttribute('data-stack-active-map');
      if (stackMap) {
        return stackMap;
      }
      const named = meta.getAttribute('data-map-name');
      if (named) {
        return named;
      }
    }
    return $('body').attr('data-current-map') || '';
  }

  function withMapName(payload) {
    const map = currentMapName();
    if (!map) {
      return payload;
    }
    return Object.assign({ map_name: map }, payload || {});
  }

  function tileSize() {
    return Number($('.tiles-container').data('tile-size')) || 70;
  }

  function findTile(x, y) {
    if (window.EditMode && typeof window.EditMode.findEditTile === 'function') {
      return window.EditMode.findEditTile(x, y);
    }
    return $('.tiles-container .tile').filter(
      `[data-coords-x="${x}"][data-coords-y="${y}"]`,
    );
  }

  function tileCoordsFromElement($tile) {
    if (!$tile || !$tile.length) {
      return null;
    }
    const x = $tile.data('coords-x');
    const y = $tile.data('coords-y');
    if (x === undefined || y === undefined) {
      return null;
    }
    return { x: Number(x), y: Number(y) };
  }

  function tileFromEvent(event) {
    const $target = $(event.target);
    let tile = tileCoordsFromElement($target.closest('.map-stack-tile, .tile'));
    if (tile) {
      return tile;
    }
    if (window.EditMode && typeof window.EditMode.tileAtClient === 'function') {
      return window.EditMode.tileAtClient(event.clientX, event.clientY);
    }
    const $container = $('.tiles-container');
    if (!$container.length) {
      return null;
    }
    const rect = $container[0].getBoundingClientRect();
    const size = tileSize();
    if (!size) {
      return null;
    }
    const x = Math.floor((event.clientX - rect.left - size) / size);
    const y = Math.floor((event.clientY - rect.top - size) / size);
    if (x < 0 || y < 0) {
      return null;
    }
    return { x, y };
  }

  function inBounds(tile) {
    if (!tile || !Number.isFinite(tile.x) || !Number.isFinite(tile.y)) {
      return false;
    }
    if (!state.size) {
      return true;
    }
    return (
      tile.x >= 0 && tile.y >= 0 && tile.x < state.size[0] && tile.y < state.size[1]
    );
  }

  // --- Value controls -------------------------------------------------------

  function readGroupValue() {
    const kind = $panel ? String($panel.find('.map-elevation-value-mode').val() || 'elevation') : 'elevation';
    const raw = $panel ? String($panel.find('.map-elevation-value-ft').val() || '').trim() : '';
    const value = parseFloat(raw);
    if (!Number.isFinite(value)) {
      return null;
    }
    if (kind === 'elevation') {
      return { elevation: value };
    }
    if (kind === 'raise') {
      return { raise: Math.abs(value) };
    }
    return { lower: Math.abs(value) };
  }

  function readTileValue() {
    const raw = $panel ? String($panel.find('.map-elevation-tile-ft').val() || '').trim() : '';
    const value = parseFloat(raw);
    return Number.isFinite(value) ? value : null;
  }

  function valueSummary(region) {
    if (region.elevation !== undefined && region.elevation !== null) {
      return `= ${region.elevation} ft`;
    }
    if (region.raise !== undefined && region.raise !== null) {
      return `+${region.raise} ft`;
    }
    if (region.lower !== undefined && region.lower !== null) {
      return `-${Math.abs(region.lower)} ft`;
    }
    return '';
  }

  function regionSummary(region) {
    const shape = String(region.shape || '');
    if (shape === 'rect') {
      return `Rect (${region.x}, ${region.y}) ${region.width}×${region.height}`;
    }
    if (shape === 'circle') {
      return `Circle (${region.cx}, ${region.cy}) r${region.radius}`;
    }
    const count = (region.points || []).length;
    return `Polygon ${count} pts`;
  }

  // --- Coverage cells (mirrors natural20/utils/elevation.py) ----------------

  function pointInPolygon(cx, cy, points) {
    let inside = false;
    const n = points.length;
    for (let i = 0; i < n; i += 1) {
      const x1 = points[i][0];
      const y1 = points[i][1];
      const x2 = points[(i + 1) % n][0];
      const y2 = points[(i + 1) % n][1];
      if (y1 > cy !== y2 > cy) {
        const xAt = x1 + ((cy - y1) * (x2 - x1)) / (y2 - y1);
        if (cx < xAt) {
          inside = !inside;
        }
      }
    }
    return inside;
  }

  function regionCells(spec) {
    const size = state.size || [200, 200];
    const w = size[0];
    const h = size[1];
    const cells = [];
    const shape = String(spec.shape || '').toLowerCase();
    if (shape === 'rect') {
      const x0 = spec.x;
      const y0 = spec.y;
      for (let y = Math.max(0, y0); y < Math.min(h, y0 + spec.height); y += 1) {
        for (let x = Math.max(0, x0); x < Math.min(w, x0 + spec.width); x += 1) {
          cells.push([x, y]);
        }
      }
      return cells;
    }
    if (shape === 'circle') {
      for (let y = 0; y < h; y += 1) {
        for (let x = 0; x < w; x += 1) {
          const dx = x + 0.5 - spec.cx;
          const dy = y + 0.5 - spec.cy;
          if (dx * dx + dy * dy <= spec.radius * spec.radius) {
            cells.push([x, y]);
          }
        }
      }
      return cells;
    }
    if (shape === 'polygon') {
      const points = (spec.points || []).map((p) => [Number(p[0]), Number(p[1])]);
      if (points.length < 3) {
        return cells;
      }
      let minX = Infinity;
      let maxX = -Infinity;
      let minY = Infinity;
      let maxY = -Infinity;
      points.forEach((p) => {
        minX = Math.min(minX, p[0]);
        maxX = Math.max(maxX, p[0]);
        minY = Math.min(minY, p[1]);
        maxY = Math.max(maxY, p[1]);
      });
      for (let y = Math.max(0, Math.floor(minY)); y < Math.min(h, Math.floor(maxY) + 1); y += 1) {
        for (let x = Math.max(0, Math.floor(minX)); x < Math.min(w, Math.floor(maxX) + 1); x += 1) {
          if (pointInPolygon(x + 0.5, y + 0.5, points)) {
            cells.push([x, y]);
          }
        }
      }
    }
    return cells;
  }

  // --- Markers ---------------------------------------------------------------

  function clearMarkers() {
    $('.map-elevation-override-marker, .map-elevation-vertex-marker').remove();
    $('.map-elevation-region-tile, .map-elevation-paint-preview').removeClass(
      'map-elevation-region-tile map-elevation-paint-preview',
    );
  }

  function ftLabel(value) {
    const num = Number(value);
    if (!Number.isFinite(num)) {
      return '?';
    }
    if (num > 0) {
      return `+${num}`;
    }
    return String(num);
  }

  function drawMarkers() {
    clearMarkers();
    (state.overrides || []).forEach((entry) => {
      const $tile = findTile(entry.x, entry.y);
      if (!$tile.length) {
        return;
      }
      const $badge = $('<div class="map-elevation-override-marker" aria-hidden="true"></div>');
      $badge.text(`${ftLabel(entry.elevation)}′`);
      $badge.attr('title', `Tile override: ${entry.elevation} ft (prevails over group settings)`);
      $tile.append($badge);
    });
    if (state.selected != null && state.regions[state.selected]) {
      regionCells(state.regions[state.selected]).forEach(([x, y]) => {
        findTile(x, y).addClass('map-elevation-region-tile');
      });
    }
    state.points.forEach((point, index) => {
      const $tile = findTile(point[0], point[1]);
      if ($tile.length) {
        $tile.append(
          $('<div class="map-elevation-vertex-marker" aria-hidden="true"></div>').text(String(index + 1)),
        );
      }
    });
    state.corners.forEach((corner, index) => {
      const $tile = findTile(corner.x, corner.y);
      if ($tile.length) {
        $tile.append(
          $('<div class="map-elevation-vertex-marker" aria-hidden="true"></div>').text(
            `c${index + 1}`,
          ),
        );
      }
    });
  }

  function previewPaint(cells) {
    $('.map-elevation-paint-preview').removeClass('map-elevation-paint-preview');
    cells.forEach(([x, y]) => findTile(x, y).addClass('map-elevation-paint-preview'));
  }

  // --- Panel -----------------------------------------------------------------

  function setStatus(message) {
    if ($panel && $panel.length) {
      $panel.find('.map-elevation-panel-status').text(message || '');
    }
  }

  function updateModeUi() {
    if (!$panel || !$panel.length) {
      return;
    }
    $panel.find('[data-elevation-mode]').removeClass('active');
    $panel.find('.map-elevation-finish-polygon').toggle(state.mode === 'polygon');
    if (state.mode) {
      $panel.find(`[data-elevation-mode="${state.mode}"]`).addClass('active');
    }
    $('body')
      .toggleClass('map-elevation-armed', !!state.mode)
      .toggleClass(`map-elevation-mode-${state.mode}`, !!state.mode);
    const status = {
      rect: state.corners.length
        ? 'Click the opposite corner to finish the group.'
        : 'Click the first corner of the group area.',
      circle: state.corners.length
        ? 'Click the opposite corner of the bounding box.'
        : 'Click one side of the circle’s bounding box.',
      polygon: `Click vertices on the map (${state.points.length} placed). Press Finish when done.`,
      resize: 'Click two corners to redefine the selected group’s bounds.',
      paint: 'Click or drag across tiles to set their individual elevation.',
      erase: 'Click or drag across tiles to remove their individual elevation.',
    };
    setStatus(state.mode ? status[state.mode] : defaultStatus());
  }

  function defaultStatus() {
    if (state.tab === 'tiles') {
      return `${(state.overrides || []).length} tile override(s). Overrides win over group settings.`;
    }
    return `${(state.regions || []).length} group(s) on this map. Click a group in the list to edit it.`;
  }

  function renderRegionList() {
    if (!$panel || !$panel.length) {
      return;
    }
    const $list = $panel.find('.map-elevation-region-list');
    $list.empty();
    const items = state.regions || [];
    if (!items.length) {
      $list.append('<li class="map-elevation-list-empty">No elevation groups on this map.</li>');
      return;
    }
    items.forEach((region, index) => {
      const $item = $('<li class="map-elevation-list-item"></li>');
      if (state.selected === index) {
        $item.addClass('is-selected');
      }
      const $select = $('<button type="button" class="map-elevation-list-select"></button>');
      $select.append(
        $('<span class="map-elevation-list-label"></span>').text(regionSummary(region)),
      );
      $select.append(
        $('<span class="map-elevation-list-meta"></span>').text(valueSummary(region)),
      );
      $select.data('elevation-index', index);
      const $delete = $(
        '<button type="button" class="btn btn-danger btn-xs map-elevation-list-delete" title="Delete group">&times;</button>',
      );
      $delete.data('elevation-index', index);
      $item.append($select, $delete);
      $list.append($item);
    });
    const hasSelection = state.selected != null && !!state.regions[state.selected];
    $panel.find('.map-elevation-region-actions').toggle(hasSelection);
  }

  function renderOverrideList() {
    if (!$panel || !$panel.length) {
      return;
    }
    const $list = $panel.find('.map-elevation-override-list');
    $list.empty();
    const items = state.overrides || [];
    $panel.find('.map-elevation-clear-all').prop('disabled', !items.length);
    if (!items.length) {
      $list.append('<li class="map-elevation-list-empty">No individual tile overrides.</li>');
      return;
    }
    items.forEach((entry) => {
      const $item = $('<li class="map-elevation-list-item"></li>');
      const $label = $('<span class="map-elevation-list-select map-elevation-override-entry"></span>');
      $label.append(
        $('<span class="map-elevation-list-label"></span>').text(
          `(${entry.x}, ${entry.y}) = ${entry.elevation} ft`,
        ),
      );
      const $delete = $(
        '<button type="button" class="btn btn-danger btn-xs map-elevation-override-delete" title="Remove override (back to group value)">&times;</button>',
      );
      $delete.data('x', entry.x).data('y', entry.y);
      $item.append($label, $delete);
      $list.append($item);
    });
  }

  function fillValueControlsFromRegion(region) {
    if (!$panel || !$panel.length) {
      return;
    }
    let kind = 'elevation';
    let value = region.elevation;
    if (value === undefined || value === null) {
      if (region.raise !== undefined && region.raise !== null) {
        kind = 'raise';
        value = region.raise;
      } else if (region.lower !== undefined && region.lower !== null) {
        kind = 'lower';
        value = Math.abs(region.lower);
      }
    }
    $panel.find('.map-elevation-value-mode').val(kind);
    if (value !== undefined && value !== null) {
      $panel.find('.map-elevation-value-ft').val(value);
    }
  }

  function ensurePanel() {
    if ($('#map-elevation-panel').length) {
      $panel = $('#map-elevation-panel');
      return;
    }
    $panel = $(`
      <div id="map-elevation-panel" class="map-elevation-panel" role="region" aria-label="Map elevation">
        <div class="map-elevation-panel-header">
          <strong>Elevation</strong>
          <button type="button" class="btn btn-link btn-xs map-elevation-panel-collapse" title="Collapse panel">−</button>
        </div>
        <div class="map-elevation-panel-body">
          <div class="map-elevation-tabs" role="tablist">
            <button type="button" class="btn btn-xs active" data-elevation-tab="groups">Groups</button>
            <button type="button" class="btn btn-xs" data-elevation-tab="tiles">Individual tiles</button>
          </div>

          <div class="map-elevation-tab map-elevation-tab-groups">
            <div class="map-elevation-toolbar" role="toolbar" aria-label="Group elevation tools">
              <button type="button" class="btn btn-default btn-xs" data-elevation-mode="rect" title="Two corners">+ Rect</button>
              <button type="button" class="btn btn-default btn-xs" data-elevation-mode="circle" title="Bounding box">+ Circle</button>
              <button type="button" class="btn btn-default btn-xs" data-elevation-mode="polygon" title="Click vertices, then Finish">+ Polygon</button>
              <button type="button" class="btn btn-warning btn-xs map-elevation-finish-polygon" style="display:none;">Finish polygon</button>
              <button type="button" class="btn btn-link btn-xs map-elevation-cancel">Cancel</button>
            </div>
            <div class="map-elevation-value-row">
              <select class="form-control input-sm map-elevation-value-mode">
                <option value="elevation">Set to (ft)</option>
                <option value="raise">Raise by (ft)</option>
                <option value="lower">Lower by (ft)</option>
              </select>
              <input type="number" step="5" class="form-control input-sm map-elevation-value-ft" value="5" />
            </div>
            <p class="map-elevation-panel-status text-muted"></p>
            <div class="map-elevation-region-actions" style="display:none;">
              <button type="button" class="btn btn-primary btn-xs map-elevation-region-apply">Apply value</button>
              <button type="button" class="btn btn-default btn-xs map-elevation-region-resize">Resize bounds</button>
            </div>
            <ul class="map-elevation-region-list"></ul>
          </div>

          <div class="map-elevation-tab map-elevation-tab-tiles" style="display:none;">
            <div class="map-elevation-value-row">
              <label class="map-elevation-tile-label">Elevation ft</label>
              <input type="number" step="5" class="form-control input-sm map-elevation-tile-ft" value="0" />
            </div>
            <div class="map-elevation-toolbar" role="toolbar" aria-label="Tile elevation tools">
              <button type="button" class="btn btn-default btn-xs" data-elevation-mode="paint">Paint tiles</button>
              <button type="button" class="btn btn-default btn-xs" data-elevation-mode="erase">Erase override</button>
              <button type="button" class="btn btn-link btn-xs map-elevation-cancel">Cancel</button>
            </div>
            <p class="map-elevation-tile-hint text-muted">Individual tiles override the grid and every group. Erasing restores the group value.</p>
            <p class="map-elevation-panel-status map-elevation-panel-status-tiles text-muted"></p>
            <button type="button" class="btn btn-danger btn-xs map-elevation-clear-all">Clear all overrides</button>
            <ul class="map-elevation-override-list"></ul>
          </div>
        </div>
      </div>
    `);
    const $dock = $('#map-chrome-left');
    if ($dock.length) {
      $dock.append($panel);
    } else {
      $('body').append($panel);
    }

    $panel.on('click', '[data-elevation-tab]', function () {
      state.tab = String($(this).data('elevation-tab'));
      $panel.find('[data-elevation-tab]').removeClass('active');
      $(this).addClass('active');
      $panel.find('.map-elevation-tab-groups').toggle(state.tab === 'groups');
      $panel.find('.map-elevation-tab-tiles').toggle(state.tab === 'tiles');
      cancelMode();
    });
    $panel.on('click', '[data-elevation-mode]', function () {
      startMode(String($(this).data('elevation-mode')));
    });
    $panel.on('click', '.map-elevation-cancel', cancelMode);
    $panel.on('click', '.map-elevation-finish-polygon', finishPolygon);
    $panel.on('click', '.map-elevation-region-list-select, .map-elevation-list-select', function () {
      const index = Number($(this).data('elevation-index'));
      if (!Number.isFinite(index)) {
        return;
      }
      selectRegion(index);
    });
    $panel.on('click', '.map-elevation-list-delete', function (e) {
      e.stopPropagation();
      const index = Number($(this).data('elevation-index'));
      if (Number.isFinite(index)) {
        deleteRegion(index);
      }
    });
    $panel.on('click', '.map-elevation-region-apply', applyValueToSelectedRegion);
    $panel.on('click', '.map-elevation-region-resize', function () {
      if (state.selected == null) {
        return;
      }
      const region = state.regions[state.selected];
      if (!region || region.shape === 'polygon') {
        window.alert('Only rect and circle groups can be resized. Recreate polygons instead.');
        return;
      }
      startMode('resize');
    });
    $panel.on('click', '.map-elevation-override-delete', function () {
      const x = Number($(this).data('x'));
      const y = Number($(this).data('y'));
      if (Number.isFinite(x) && Number.isFinite(y)) {
        postTiles({ op: 'clear', squares: [[x, y]] });
      }
    });
    $panel.on('click', '.map-elevation-clear-all', function () {
      if (!window.confirm('Remove all individual tile elevation overrides on this map?')) {
        return;
      }
      postTiles({ op: 'clear_all' });
    });
    $panel.on('mouseenter', '.map-elevation-list-item', function () {
      const index = Number($(this).find('.map-elevation-list-select').data('elevation-index'));
      if (Number.isFinite(index) && state.regions[index]) {
        regionCells(state.regions[index]).forEach(([x, y]) => findTile(x, y).addClass('map-elevation-region-tile'));
      }
    });
    $panel.on('mouseleave', '.map-elevation-list-item', function () {
      drawMarkers();
    });
    $panel.on('click', '.map-elevation-panel-collapse', function () {
      $panel.toggleClass('is-collapsed');
      $(this).text($panel.hasClass('is-collapsed') ? '+' : '−');
    });
  }

  function selectRegion(index) {
    state.selected = index;
    cancelMode();
    fillValueControlsFromRegion(state.regions[index] || {});
    renderRegionList();
    drawMarkers();
    setStatus(`Group ${regionSummary(state.regions[index] || {})} ${valueSummary(state.regions[index] || {})} selected.`);
  }

  // --- Modes -----------------------------------------------------------------

  function cancelMode() {
    state.mode = null;
    state.corners = [];
    state.points = [];
    state.paintStart = null;
    state.painting = false;
    previewPaint([]);
    drawMarkers();
    $('body').removeClass(
      'map-elevation-armed map-elevation-mode-rect map-elevation-mode-circle map-elevation-mode-polygon map-elevation-mode-resize map-elevation-mode-paint map-elevation-mode-erase',
    );
    updateModeUi();
  }

  function startMode(mode) {
    if (mode === 'paint' || mode === 'erase') {
      if (mode === 'paint' && readTileValue() === null) {
        window.alert('Enter the elevation in feet for the tiles (negative = pit).');
        return;
      }
    }
    cancelMode();
    state.mode = mode;
    $('body').addClass('map-elevation-armed').addClass(`map-elevation-mode-${mode}`);
    if (window.MapAnnotationsEdit && typeof window.MapAnnotationsEdit.cancelMode === 'function') {
      window.MapAnnotationsEdit.cancelMode();
    }
    updateModeUi();
  }

  function cornersToRect() {
    const [a, b] = state.corners;
    return {
      x: Math.min(a.x, b.x),
      y: Math.min(a.y, b.y),
      width: Math.abs(a.x - b.x) + 1,
      height: Math.abs(a.y - b.y) + 1,
    };
  }

  function cornersToCircle() {
    const [a, b] = state.corners;
    const x1 = Math.min(a.x, b.x);
    const y1 = Math.min(a.y, b.y);
    const x2 = Math.max(a.x, b.x);
    const y2 = Math.max(a.y, b.y);
    const width = x2 - x1 + 1;
    const height = y2 - y1 + 1;
    return {
      cx: x1 + width / 2,
      cy: y1 + height / 2,
      radius: Math.max(width, height) / 2,
    };
  }

  function handleTileClick(event) {
    if (!state.mode || state.painting) {
      return;
    }
    const tile = tileFromEvent(event);
    if (!tile || !inBounds(tile)) {
      return;
    }

    if (state.mode === 'paint' || state.mode === 'erase') {
      const ft = readTileValue();
      if (state.mode === 'paint' && ft === null) {
        return;
      }
      if (state.mode === 'paint') {
        postTiles({ op: 'set', squares: [[tile.x, tile.y]], elevation: ft });
      } else {
        postTiles({ op: 'clear', squares: [[tile.x, tile.y]] });
      }
      return;
    }

    if (state.mode === 'rect' || state.mode === 'circle' || state.mode === 'resize') {
      state.corners.push(tile);
      if (state.corners.length < 2) {
        drawMarkers();
        updateModeUi();
        return;
      }
      const rect = cornersToRect();
      if (state.mode === 'circle') {
        const circle = cornersToCircle();
        rect.cx = circle.cx;
        rect.cy = circle.cy;
        rect.radius = circle.radius;
        delete rect.width;
        delete rect.height;
        rect.shape = 'circle';
      } else {
        rect.shape = 'rect';
      }
      if (state.mode === 'resize') {
        const region = state.regions[state.selected] || {};
        const shape = region.shape === 'circle' ? 'circle' : 'rect';
        const updated = Object.assign({}, region);
        delete updated.points;
        if (shape === 'circle') {
          updated.shape = 'circle';
          updated.cx = rect.cx;
          updated.cy = rect.cy;
          updated.radius = rect.radius;
          delete updated.x;
          delete updated.y;
          delete updated.width;
          delete updated.height;
        } else {
          updated.shape = 'rect';
          updated.x = rect.x;
          updated.y = rect.y;
          updated.width = rect.width;
          updated.height = rect.height;
          delete updated.cx;
          delete updated.cy;
          delete updated.radius;
        }
        postRegion({ op: 'update', index: state.selected, region: updated });
      } else {
        const value = readGroupValue();
        if (!value) {
          window.alert('Set a valid elevation value for the group first.');
          cancelMode();
          return;
        }
        postRegion({ op: 'create', region: Object.assign({}, rect, value) });
      }
      return;
    }

    if (state.mode === 'polygon') {
      state.points.push([tile.x, tile.y]);
      drawMarkers();
      updateModeUi();
    }
  }

  function finishPolygon() {
    if (state.mode !== 'polygon' || state.points.length < 3) {
      window.alert('Add at least 3 vertices before finishing the polygon.');
      return;
    }
    const value = readGroupValue();
    if (!value) {
      window.alert('Set a valid elevation value for the group first.');
      return;
    }
    postRegion({
      op: 'create',
      region: { shape: 'polygon', points: state.points.slice() },
      value,
    }).always(function () {
      cancelMode();
    });
  }

  function applyValueToSelectedRegion() {
    if (state.selected == null || !state.regions[state.selected]) {
      return;
    }
    const value = readGroupValue();
    if (!value) {
      window.alert('Set a valid elevation value first.');
      return;
    }
    const updated = Object.assign({}, state.regions[state.selected]);
    delete updated.elevation;
    delete updated.raise;
    delete updated.lower;
    postRegion({
      op: 'update',
      index: state.selected,
      region: Object.assign(updated, value),
    });
  }

  function deleteRegion(index) {
    const region = state.regions[index];
    if (!region) {
      return;
    }
    if (!window.confirm(`Delete elevation group "${regionSummary(region)} ${valueSummary(region)}"?`)) {
      return;
    }
    postRegion({ op: 'delete', index });
  }

  // --- Persistence -------------------------------------------------------------

  function postRegion(payload) {
    const body = withMapName({
      op: payload.op,
      index: payload.index,
      region: payload.region ? Object.assign({}, payload.region, payload.value || {}) : undefined,
    });
    return $.ajax({
      url: '/edit/elevation/region',
      method: 'POST',
      contentType: 'application/json',
      data: JSON.stringify(body),
      success(resp) {
        if (resp && resp.success) {
          state.regions = resp.regions || [];
          if (state.selected != null && state.selected >= state.regions.length) {
            state.selected = null;
          }
          cancelMode();
          renderRegionList();
          drawMarkers();
          if (window.EditMode && typeof window.EditMode.reloadOverlay === 'function') {
            window.EditMode.reloadOverlay(0);
          }
        } else {
          window.alert((resp && resp.error) || 'Failed to save elevation group');
        }
      },
      error(xhr) {
        window.alert((xhr.responseJSON && xhr.responseJSON.error) || 'Failed to save elevation group');
      },
    });
  }

  function postTiles(payload) {
    const body = withMapName({ op: payload.op, squares: payload.squares, elevation: payload.elevation });
    return $.ajax({
      url: '/edit/elevation/tiles',
      method: 'POST',
      contentType: 'application/json',
      data: JSON.stringify(body),
      success(resp) {
        if (resp && resp.success) {
          state.overrides = resp.overrides || [];
          renderOverrideList();
          drawMarkers();
          updateModeUi();
          if (window.EditMode && typeof window.EditMode.reloadOverlay === 'function') {
            window.EditMode.reloadOverlay(0);
          }
        } else {
          window.alert((resp && resp.error) || 'Failed to save tile elevation');
        }
      },
      error(xhr) {
        window.alert((xhr.responseJSON && xhr.responseJSON.error) || 'Failed to save tile elevation');
      },
    });
  }

  // --- Paint / erase drag --------------------------------------------------------

  function rectangleCells(a, b) {
    const cells = [];
    const x1 = Math.min(a.x, b.x);
    const x2 = Math.max(a.x, b.x);
    const y1 = Math.min(a.y, b.y);
    const y2 = Math.max(a.y, b.y);
    for (let y = y1; y <= y2; y += 1) {
      for (let x = x1; x <= x2; x += 1) {
        cells.push([x, y]);
      }
    }
    return cells;
  }

  function onPaintMouseDown(e) {
    if (!isEditMode() || e.button !== 0 || (state.mode !== 'paint' && state.mode !== 'erase')) {
      return;
    }
    if ($(e.target).closest('.map-elevation-panel, .modal, #centerActionBar').length) {
      return;
    }
    const tile = tileFromEvent(e);
    if (!tile || !inBounds(tile)) {
      return;
    }
    if ((state.mode === 'paint' && readTileValue() === null) || state.painting) {
      return;
    }
    state.painting = true;
    state.paintStart = tile;
    previewPaint(rectangleCells(tile, tile));
    e.preventDefault();
    e.stopPropagation();
    if (typeof e.stopImmediatePropagation === 'function') {
      e.stopImmediatePropagation();
    }
  }

  function onPaintMouseMove(e) {
    if (!state.painting) {
      return;
    }
    const tile = tileFromEvent(e);
    if (!tile || !inBounds(tile)) {
      return;
    }
    previewPaint(rectangleCells(state.paintStart, tile));
    state.paintEnd = tile;
  }

  function onPaintMouseUp() {
    if (!state.painting) {
      return;
    }
    state.painting = false;
    const end = state.paintEnd || state.paintStart;
    const cells = rectangleCells(state.paintStart, end);
    state.paintStart = null;
    state.paintEnd = null;
    previewPaint([]);
    if (state.mode === 'paint') {
      postTiles({ op: 'set', squares: cells, elevation: readTileValue() });
    } else if (state.mode === 'erase') {
      postTiles({ op: 'clear', squares: cells });
    }
    // The click that follows mouseup must not open the fixture editor.
    suppressNextClick = true;
    setTimeout(function () {
      suppressNextClick = false;
    }, 0);
  }

  let suppressNextClick = false;

  function onTileClickCapture(e) {
    if (!isEditMode() || e.button !== 0) {
      return;
    }
    if (suppressNextClick) {
      suppressNextClick = false;
      e.preventDefault();
      if (typeof e.stopImmediatePropagation === 'function') {
        e.stopImmediatePropagation();
      }
      return;
    }
    if (!state.mode) {
      return;
    }
    if ($(e.target).closest('.map-elevation-panel, .modal, #centerActionBar').length) {
      return;
    }
    if (state.mode === 'paint' || state.mode === 'erase') {
      // Paint/erase commit via mousedown/mouseup; swallow the stray click.
      e.preventDefault();
      if (typeof e.stopImmediatePropagation === 'function') {
        e.stopImmediatePropagation();
      }
      return;
    }
    if (state.painting) {
      return;
    }
    const $tileish = $(e.target).closest('.map-stack-tile, .tile');
    if (!$tileish.length) {
      return;
    }
    handleTileClick(e);
    e.preventDefault();
    if (typeof e.stopImmediatePropagation === 'function') {
      e.stopImmediatePropagation();
    }
  }

  // --- Load / render -------------------------------------------------------------

  function loadState() {
    const map = currentMapName();
    const req = map
      ? $.getJSON('/edit/elevation', { map_name: map })
      : $.getJSON('/edit/elevation');
    return req
      .then(function (resp) {
        if (resp && resp.success) {
          state.regions = resp.regions || [];
          state.overrides = resp.overrides || [];
          state.gridRows = resp.grid_rows || [];
          state.size = resp.size || null;
          renderRegionList();
          renderOverrideList();
          drawMarkers();
          updateModeUi();
        }
      })
      .fail(function (xhr) {
        const msg = (xhr.responseJSON && xhr.responseJSON.error) || 'Failed to load elevation settings';
        setStatus(msg);
      });
  }

  // Called by edit_mode.js after every overlay reload (tile refresh keeps
  // markers in sync), same contract as MapAnnotationsEdit.render.
  function render(elevation) {
    if (!elevation) {
      return;
    }
    if (Array.isArray(elevation.regions)) {
      state.regions = elevation.regions;
    }
    if (Array.isArray(elevation.overrides)) {
      state.overrides = elevation.overrides;
    }
    renderRegionList();
    renderOverrideList();
    drawMarkers();
  }

  function ensureStyles() {
    if ($('#map-elevation-styles').length) {
      return;
    }
    $('head').append(`
      <style id="map-elevation-styles">
        .map-elevation-panel {
          position: fixed; left: 12px; bottom: 62px; z-index: 6190;
          width: 264px; max-height: 46vh; display: flex; flex-direction: column;
          background: rgba(24, 24, 27, 0.96); color: #fafafa; border: 1px solid #52525b;
          border-radius: 8px; box-shadow: 0 8px 24px rgba(0,0,0,0.45); pointer-events: auto;
        }
        .map-elevation-panel.is-collapsed { width: auto; min-width: 150px; }
        .map-elevation-panel.is-collapsed .map-elevation-panel-body { display: none; }
        .map-elevation-panel-header {
          display: flex; align-items: center; justify-content: space-between;
          padding: 8px 10px; border-bottom: 1px solid #3f3f46; font-size: 13px;
        }
        .map-elevation-panel-body { padding: 8px 10px 10px; overflow: hidden; display: flex; flex-direction: column; gap: 6px; }
        .map-elevation-tabs { display: flex; gap: 4px; }
        .map-elevation-tabs .active { background: #2563eb; color: #fff; border-color: #1d4ed8; }
        .map-elevation-toolbar { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
        .map-elevation-toolbar .active { background: #2563eb; color: #fff; border-color: #1d4ed8; }
        .map-elevation-value-row { display: flex; gap: 4px; align-items: center; }
        .map-elevation-value-row .map-elevation-value-mode { flex: 1 1 auto; min-width: 0; }
        .map-elevation-value-row .map-elevation-value-ft,
        .map-elevation-value-row .map-elevation-tile-ft { width: 74px; flex: 0 0 auto; }
        .map-elevation-tile-label { color: #d4d4d8; font-size: 11px; margin: 0; }
        .map-elevation-panel-status { margin: 0; font-size: 11px; line-height: 1.35; min-height: 1.35em; }
        .map-elevation-tile-hint { margin: 0; font-size: 10px; }
        .map-elevation-region-actions { display: flex; gap: 4px; }
        .map-elevation-region-list, .map-elevation-override-list {
          list-style: none; margin: 0; padding: 0 0 4px; overflow-y: auto; max-height: 20vh;
          border-top: 1px solid #3f3f46; padding-top: 4px;
        }
        .map-elevation-list-empty { padding: 6px 4px; font-size: 11px; color: #a1a1aa; }
        .map-elevation-list-item { display: flex; align-items: stretch; gap: 4px; margin-bottom: 4px; }
        .map-elevation-list-select {
          flex: 1; text-align: left; background: #27272a; border: 1px solid #3f3f46;
          color: #fafafa; border-radius: 4px; padding: 5px 8px; cursor: pointer;
        }
        .map-elevation-list-select:hover { background: #3f3f46; }
        .map-elevation-list-item.is-selected .map-elevation-list-select {
          border-color: #f59e0b; box-shadow: inset 0 0 0 1px rgba(245, 158, 11, 0.35);
        }
        .map-elevation-list-label { display: block; font-size: 12px; font-weight: 600; }
        .map-elevation-list-meta { display: block; font-size: 10px; color: #a1a1aa; margin-top: 2px; }
        .map-elevation-list-delete, .map-elevation-override-delete { flex: 0 0 auto; min-width: 26px; padding: 2px 6px; }
        .map-elevation-override-entry { cursor: default; }
        .map-elevation-override-marker {
          position: absolute; right: 1px; bottom: 1px; z-index: 7;
          background: rgba(37, 99, 235, 0.9); color: #fff; font-size: 9px; font-weight: bold;
          border-radius: 3px; padding: 0 3px; pointer-events: none; line-height: 1.4;
        }
        .map-elevation-vertex-marker {
          position: absolute; left: 2px; top: 2px; z-index: 7;
          background: rgba(241, 196, 15, 0.92); color: #111; font-size: 10px; font-weight: bold;
          border-radius: 3px; padding: 0 4px; pointer-events: none;
        }
        .map-elevation-region-tile { outline: 2px solid rgba(245, 158, 11, 0.75) !important; outline-offset: -2px; }
        .map-elevation-paint-preview { outline: 2px solid rgba(59, 130, 246, 0.9) !important; outline-offset: -2px;
          box-shadow: inset 0 0 0 1000px rgba(59, 130, 246, 0.18); }
        body.map-elevation-armed .tiles-container .tile { cursor: crosshair; }
      </style>
    `);
  }

  function bindEvents() {
    document.addEventListener('mousedown', onPaintMouseDown, true);
    $(document).on('mousemove.mapElevation', onPaintMouseMove);
    document.addEventListener('mouseup', onPaintMouseUp, true);
    document.addEventListener('click', onTileClickCapture, true);
  }

  function unbindEvents() {
    document.removeEventListener('mousedown', onPaintMouseDown, true);
    $(document).off('mousemove.mapElevation');
    document.removeEventListener('mouseup', onPaintMouseUp, true);
    document.removeEventListener('click', onTileClickCapture, true);
  }

  function init() {
    ensureStyles();
    ensurePanel();
    bindEvents();
    updateModeUi();
    loadState();
  }

  function teardown() {
    cancelMode();
    unbindEvents();
    clearMarkers();
    if ($panel && $panel.length) {
      $panel.remove();
    }
    $panel = null;
  }

  function setEnabled(on) {
    if (on) {
      if (elevationActive) {
        reload();
        return;
      }
      elevationActive = true;
      init();
      return;
    }
    if (!elevationActive) {
      return;
    }
    elevationActive = false;
    teardown();
  }

  function reload() {
    if (!isEditMode()) {
      return;
    }
    cancelMode();
    loadState();
  }

  window.MapElevationEdit = {
    init,
    reload,
    setEnabled,
    render,
    cancelMode,
    isIntercepting() {
      return !!state.mode || state.painting;
    },
  };

  $(function () {
    if (isEditMode()) {
      setEnabled(true);
    }
  });
})(window, jQuery);
