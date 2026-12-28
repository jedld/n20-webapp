/**
 * Edit-mode tile lookup must stay cheap on large dungeon maps.
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { JSDOM } = require('jsdom');

function makeJquery(dom) {
  const jq = require('jquery');
  const $ = function (selector, context) {
    if (typeof selector === 'string' && arguments.length === 1) {
      return jq(selector, dom.window.document);
    }
    return jq.apply(jq, arguments);
  };
  Object.assign($, jq);
  $.fn = jq.fn;
  return $;
}

function loadEditMode(tileCount) {
  const width = 100;
  const tiles = [];
  for (let i = 0; i < tileCount; i += 1) {
    const x = i % width;
    const y = Math.floor(i / width);
    tiles.push(
      `<div class="tile" data-coords-x="${x}" data-coords-y="${y}" data-blocked="${x === 0 || y === 0 ? 'True' : 'False'}"></div>`,
    );
  }
  const html = `<!doctype html><html><body data-edit-mode="false"><div class="tiles-container" data-tile-size="40">${tiles.join('')}</div></body></html>`;
  const dom = new JSDOM(html, { url: 'http://localhost/' });
  const $ = makeJquery(dom);
  const sandbox = {
    window: dom.window,
    document: dom.window.document,
    $,
    jQuery: $,
    console,
    setTimeout,
    clearTimeout,
  };
  sandbox.window.$ = $;
  sandbox.window.jQuery = $;
  vm.createContext(sandbox);
  const src = fs.readFileSync(path.join(__dirname, 'edit_mode.js'), 'utf8');
  vm.runInContext(src, sandbox);
  return sandbox;
}

describe('edit mode tile lookup', () => {
  test('findEditTile uses a coordinate index on large maps', () => {
    const sandbox = loadEditMode(6800);
    expect(typeof sandbox.window.EditMode.findEditTile).toBe('function');
    const started = Date.now();
    for (let i = 0; i < 4500; i += 1) {
      const x = i % 100;
      const y = Math.floor(i / 100);
      const $tile = sandbox.window.EditMode.findEditTile(x, y);
      expect($tile.length).toBe(1);
      expect(String($tile.attr('data-coords-x'))).toBe(String(x));
      expect(String($tile.attr('data-coords-y'))).toBe(String(y));
    }
    // Indexed lookups plus jQuery wrapping; a full-tile scan of 6800 nodes
    // previously took ~1.7s for only 200 lookups.
    expect(Date.now() - started).toBeLessThan(2000);
  });
});
