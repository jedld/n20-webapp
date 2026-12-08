/* Minimize / expand the battle turn-order window (all roles).
 *
 * #battle-turn-order is a fixed floating window over the battlefield; during
 * long fights it covers a big slice of the map. Clicking the header's
 * #turn-order-minimize button collapses the window to just its header bar
 * (the DM controls bar and the initiative list hide via
 * `#battle-turn-order.minimized` styles in styles.css), and the choice
 * persists in localStorage. engine.js re-renders only the #turn-order
 * fragment, never the window chrome, so a single delegated document click
 * listener is enough.
 *
 * UMD: `window.TurnOrderMinimize` in the browser, `require()` in jest tests.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.TurnOrderMinimize = api;
  }
})(typeof window !== 'undefined' ? window : this, function () {
  'use strict';
  var root = typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this);
  var KEY = 'n20.turnOrder.minimized';

  function isMinimized() {
    var win = document.getElementById('battle-turn-order');
    return !!(win && win.classList.contains('minimized'));
  }

  function apply(on) {
    var win = document.getElementById('battle-turn-order');
    if (!win) return;
    win.classList.toggle('minimized', !!on);
    var btn = document.getElementById('turn-order-minimize');
    if (btn) {
      btn.setAttribute('aria-expanded', on ? 'false' : 'true');
      btn.setAttribute('title', on ? 'Expand turn order' : 'Minimize turn order');
      btn.textContent = on ? '+' : '\u2212';
    }
    try { root.localStorage.setItem(KEY, on ? '1' : '0'); } catch (e) { /* private mode */ }
  }

  function restore() {
    var saved = null;
    try { saved = root.localStorage.getItem(KEY); } catch (e) { /* private mode */ }
    if (saved === '1') apply(true);
  }

  var clicksBound = false;
  function bindClicks() {
    if (clicksBound) return;
    // Also honor a global marker: a second copy of this script on the page
    // (or a fresh module instance in tests) must not stack duplicate
    // listeners — two toggles per click would cancel out.
    if (root.__n20TurnOrderMinBound) { clicksBound = true; return; }
    clicksBound = true;
    root.__n20TurnOrderMinBound = true;
    // One delegated capture listener on document: delegation survives any
    // rebuild of the window/header and needs no element to exist yet.
    document.addEventListener('click', function (e) {
      var btn = e.target && e.target.closest ? e.target.closest('#turn-order-minimize') : null;
      if (!btn) return;
      e.preventDefault();
      e.stopPropagation();
      apply(!isMinimized());
    }, true);
  }

  function init() {
    bindClicks();
    if (document.getElementById('battle-turn-order')) restore();
  }

  if (typeof document !== 'undefined') {
    if (document.readyState === 'loading') {
      document.addEventListener('DOMContentLoaded', init);
    } else {
      init();
    }
  }

  return { init: init, apply: apply, restore: restore, isMinimized: isMinimized, KEY: KEY };
});
