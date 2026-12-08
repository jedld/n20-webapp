/**
 * Battle turn-order minimize toggle (static/turn_order_minimize.js).
 * Collapse #battle-turn-order to its header bar; persisted in localStorage.
 */
const path = require('path');

function freshDom() {
  document.body.innerHTML = `
    <div id="battle-turn-order">
      <div class="header">
        <span class="header-title">Battle Turn Order</span>
        <button id="turn-order-minimize" type="button" aria-expanded="true">&minus;</button>
      </div>
      <div class="dm-controls-bar"><button id="next-turn">Next Turn</button></div>
      <div id="turn-order"><div class="turn-order-item">Gale</div></div>
    </div>`;
  let T;
  jest.isolateModules(() => {
    T = require(path.join(__dirname, 'turn_order_minimize.js'));
  });
  return T;
}

describe('turn order minimize', () => {
  beforeEach(() => {
    localStorage.clear();
  });

  test('clicking the header button minimizes and expands', () => {
    const T = freshDom();
    T.init();
    const win = document.getElementById('battle-turn-order');
    const btn = document.getElementById('turn-order-minimize');

    btn.click();
    expect(win.classList.contains('minimized')).toBe(true);
    expect(btn.getAttribute('aria-expanded')).toBe('false');
    expect(btn.textContent).toBe('+');

    btn.click();
    expect(win.classList.contains('minimized')).toBe(false);
    expect(btn.getAttribute('aria-expanded')).toBe('true');
  });

  test('preference persists across page loads', () => {
    const T = freshDom();
    T.init();
    document.getElementById('turn-order-minimize').click();
    expect(localStorage.getItem(T.KEY)).toBe('1');

    // Simulate a new page load with the saved preference.
    const T2 = freshDom();
    T2.init();
    expect(document.getElementById('battle-turn-order').classList.contains('minimized')).toBe(true);
  });

  test('init without the window present is a no-op', () => {
    document.body.innerHTML = '';
    let T;
    jest.isolateModules(() => {
      T = require(path.join(__dirname, 'turn_order_minimize.js'));
    });
    expect(() => T.init()).not.toThrow();
  });
});
