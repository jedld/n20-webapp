/*
 * Shared combat-log entry renderer (main VTT + standalone /combat-log page).
 *
 * Consumes the `console` SocketIO payload produced by SocketIOOutputLogger:
 *   { type:'console', message, html?, timestamp?, rich?, line_class? }
 *
 * `html` is produced server-side by natural20/utils/log_markup.to_html and is
 * fully HTML-escaped except for the `log-ent` / `log-roll` / `log-spell` spans,
 * so it is safe to inject. This module adds, on top of that HTML:
 *
 *  - a timestamp chip (HH:MM:SS) from the entry timestamp,
 *  - a stable per-entity color on `.log-ent[data-uid]` name spans,
 *  - compact dice totals on `.log-roll` (full composition on hover),
 *  - hover tooltips for `.log-roll` (dice composition) and `.log-spell`
 *    (spell description),
 *  - a `data-log-path` attribute; hovering the line asks the engine
 *    (window.N20LogHighlight) to highlight those squares on the map.
 *
 * See docs/COMBAT_LOG_MARKUP.md.
 */
(function (root, factory) {
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = factory();
  } else {
    root.N20LogRender = factory();
  }
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';

  // Readable hues on the dark log background; a stable per-uid pick.
  var PALETTE = [
    '#e8c56a', '#7fd1b9', '#8ab4f8', '#f2a3a3', '#c5a3f0', '#9ccc65',
    '#ffb74d', '#4dd0e1', '#f48fb1', '#fff176', '#a8c8f0', '#80cbc4'
  ];

  var colorCache = {};
  var listenersInstalled = false;
  var $tip = null;

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }

  function hashString(text) {
    var h = 0;
    for (var i = 0; i < text.length; i++) {
      h = (Math.imul ? Math.imul(h, 31) : h * 31) + text.charCodeAt(i);
      h = h >>> 0;
    }
    return h;
  }

  function entityColor(uid) {
    if (colorCache[uid]) return colorCache[uid];
    var color = PALETTE[hashString(String(uid)) % PALETTE.length];
    colorCache[uid] = color;
    return color;
  }

  function timeChip(timestamp) {
    var text = String(timestamp == null ? '' : timestamp);
    if (!text) return '';
    // Timestamps look like "2026:05:01.14:03:05" — show just the time part.
    var dot = text.indexOf('.');
    var time = dot >= 0 ? text.slice(dot + 1) : text;
    return '<span class="log-time">' + esc(time) + '</span>';
  }

  function pathSquares(data) {
    var rich = (data && data.rich) || {};
    var path = rich.path;
    if (!path || !Array.isArray(path.squares) || !path.squares.length) return null;
    return path.squares;
  }

  function entryHtml(data) {
    data = data || {};
    var body = data.html != null ? String(data.html) : esc(data.message || '');
    var chip = timeChip(data.timestamp);
    return (chip ? chip + ' ' : '') + '<span class="log-body">' + body + '</span>';
  }

  function lineClasses(data) {
    data = data || {};
    var classes = ['log-line'];
    if (data.line_class) classes.push(String(data.line_class));
    if (pathSquares(data)) classes.push('log-has-path');
    return classes.join(' ');
  }

  function colorizeEntities($p) {
    $p.find('.log-ent[data-uid]').each(function () {
      var uid = this.getAttribute('data-uid');
      if (uid) this.style.color = entityColor(uid);
    });
  }

  // ---------------------------------------------------------------- tooltips

  function ensureTip() {
    if (typeof document === 'undefined') return null;
    if (!$tip || !$tip.length || !document.contains($tip[0])) {
      $tip = $('#log-tooltip');
      if (!$tip.length || !document.contains($tip[0])) {
        $tip = $('<div id="log-tooltip" style="display:none"></div>').appendTo(document.body);
      }
    }
    return $tip;
  }

  function positionTip(clientX, clientY) {
    var tip = ensureTip();
    if (!tip || !tip.is(':visible')) return;
    var margin = 12;
    var w = tip.outerWidth() || 240;
    var h = tip.outerHeight() || 80;
    var left = clientX + margin;
    var top = clientY + margin;
    if (left + w > (window.innerWidth || 1024) - 8) left = clientX - w - margin;
    if (top + h > (window.innerHeight || 768) - 8) top = clientY - h - margin;
    tip.css({ left: Math.max(4, left), top: Math.max(4, top) });
  }

  function parseJsonAttr(el, name) {
    try {
      return JSON.parse(el.getAttribute(name));
    } catch (e) {
      return null;
    }
  }

  function rollTotalText(d) {
    if (!d || d.total == null || d.total === '') return null;
    return String(d.total);
  }

  function rollFormula(d) {
    if (!d) return '';
    var expr = d.expr ? String(d.expr) : '';
    var total = rollTotalText(d);
    if (expr && total) {
      if (new RegExp('=\\s*' + escapeRegExp(total) + '\\s*$').test(expr)) return expr;
      return expr + ' = ' + total;
    }
    return expr || total || '';
  }

  function escapeRegExp(text) {
    return String(text).replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  }

  function collapseRedundantTotalAfter(el, total) {
    var next = el.nextSibling;
    if (!next || next.nodeType !== 3) return;
    var text = next.nodeValue || '';
    var re = new RegExp('^\\s*=\\s*' + escapeRegExp(total) + '(?!\\d)');
    var match = text.match(re);
    if (match) next.nodeValue = text.slice(match[0].length);
  }

  // Server HTML and older persisted rows may still carry the full formula
  // inside the span. Show the total in the line; the tooltip keeps the roll.
  function compactRolls($root) {
    if (!$root || !$root.find) return;
    $root.find('.log-roll').each(function () {
      var d = parseJsonAttr(this, 'data-roll');
      var total = rollTotalText(d);
      if (total == null) return;
      if (this.textContent !== total) this.textContent = total;
      collapseRedundantTotalAfter(this, total);
    });
  }

  function outcomeLabel(outcome) {
    return {
      hit: 'hit',
      miss: 'missed',
      pass: 'succeeded',
      fail: 'failed'
    }[outcome] || outcome;
  }

  function rollTipHtml(d) {
    var rows = [];
    var formula = rollFormula(d);
    if (formula) rows.push('<div class="lt-expr">' + esc(formula) + '</div>');
    else if (d.total != null) rows.push('<div class="lt-total">' + esc(d.total) + '</div>');
    if (d.dc != null) {
      rows.push('<div class="lt-dc">vs DC ' + esc(d.dc) +
        (d.outcome ? ' — <span class="lt-' + esc(d.outcome) + '">' + esc(outcomeLabel(d.outcome)) + '</span>' : '') +
        '</div>');
    } else if (d.outcome) {
      rows.push('<div class="lt-' + esc(d.outcome) + '">' + esc(outcomeLabel(d.outcome)) + '</div>');
    }
    if (d.crit) rows.push('<div class="lt-crit">Critical!</div>');
    else if (d.nat === 1) rows.push('<div class="lt-fumble">Natural 1</div>');
    return rows.join('');
  }

  function showTipFor(target) {
    var tip = ensureTip();
    if (!tip) return;
    var html = '';
    if (target.classList.contains('log-roll')) {
      var d = parseJsonAttr(target, 'data-roll');
      if (d) html = rollTipHtml(d);
    } else if (target.classList.contains('log-spell')) {
      var desc = target.getAttribute('data-desc');
      html = '<div class="lt-spell">' + esc(target.textContent) + '</div>' +
        (desc ? '<div class="lt-desc">' + esc(desc) + '</div>'
              : '<div class="lt-desc lt-desc-missing">No description available.</div>');
    }
    if (!html) {
      tip.hide();
      return;
    }
    tip.html(html).show();
  }

  function installListeners($) {
    if (listenersInstalled || typeof document === 'undefined' || !$) return;
    listenersInstalled = true;

    $(document).on('mouseover', '.log-roll, .log-spell', function (e) {
      showTipFor(this);
      positionTip(e.clientX, e.clientY);
    });
    $(document).on('mousemove', '.log-roll, .log-spell', function (e) {
      positionTip(e.clientX, e.clientY);
    });
    $(document).on('mouseout', '.log-roll, .log-spell', function () {
      if ($tip) $tip.hide();
    });

    // Movement-path hover: highlight the squares on the map (engine hook).
    // Read `window` directly (not the UMD root alias) so the handlers always
    // resolve the hook on the live page/iframe global.
    $(document).on('mouseenter', '[data-log-path]', function () {
      var squares = parseJsonAttr(this, 'data-log-path');
      var hook = (typeof window !== 'undefined') ? window.N20LogHighlight : null;
      if (squares && hook) {
        try { hook.highlight(squares); } catch (e) { /* map not shown */ }
      }
    });
    $(document).on('mouseleave', '[data-log-path]', function () {
      var hook = (typeof window !== 'undefined') ? window.N20LogHighlight : null;
      if (hook) {
        try { hook.clear(); } catch (e) { /* ignore */ }
      }
    });
  }

  // ----------------------------------------------------------------- append

  /*
   * Append one console entry.
   *   containerSel — selector of the scrolling log list (e.g. '#console')
   *   data         — the SocketIO `console` payload (or an /api/combat-log row)
   *   scrollSel    — optional selector of the element to auto-scroll
   */
  function appendEntry(containerSel, data, scrollSel) {
    if (typeof $ === 'undefined') return null;
    var $container = $(containerSel);
    if (!$container.length) return null;
    installListeners($);

    var $p = $('<p></p>')
      .addClass(lineClasses(data || {}))
      .html(entryHtml(data || {}));
    var squares = pathSquares(data);
    if (squares) {
      try { $p.attr('data-log-path', JSON.stringify(squares)); } catch (e) { /* ignore */ }
    }
    colorizeEntities($p);
    compactRolls($p);
    $container.append($p);

    var $scroll = $(scrollSel || containerSel);
    if ($scroll.length) {
      $scroll.scrollTop($scroll[0].scrollHeight);
    }
    return $p;
  }

  /* Render a whole log (array of entries) into a container. */
  function renderList(containerSel, entries, scrollSel) {
    if (typeof $ === 'undefined') return;
    var $container = $(containerSel);
    if (!$container.length) return;
    installListeners($);
    $container.empty();
    (entries || []).forEach(function (entry) {
      appendEntry(containerSel, entry, scrollSel);
    });
  }

  /* Post-process server-rendered history (index.html / combat-log.html):
   * color entity names, compact dice totals, and keep hover listeners live. */
  function enhance(containerSel) {
    if (typeof $ === 'undefined') return;
    installListeners($);
    var $root = $(containerSel);
    colorizeEntities($root);
    compactRolls($root);
  }

  return {
    appendEntry: appendEntry,
    renderList: renderList,
    enhance: enhance,
    entryHtml: entryHtml,
    lineClasses: lineClasses,
    entityColor: entityColor,
    compactRolls: compactRolls,
    // Test hooks
    _resetColorCache: function () { colorCache = {}; },
    _resetListeners: function () { listenersInstalled = false; }
  };
});
