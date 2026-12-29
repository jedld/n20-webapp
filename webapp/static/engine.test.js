/**
 * Basic tests for engine.js behavior. Focuses on pure functions and EventQueue.
 */

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { JSDOM } = require('jsdom');

// Create a DOM window and expose global variables expected by engine.js
const dom = new JSDOM('<!doctype html><html><body><div id="game-time-text" data-seconds="0"></div></body></html>', {
  url: 'http://localhost/'
});
global.window = dom.window;
global.document = dom.window.document;
global.navigator = dom.window.navigator;
global.Utils = {
  // Default no-op network shims so deferred/delayed UI refreshes (debounced
  // refreshTurn/refreshTurnOrder) never hit an undefined ajax fn in tests.
  ajaxGet: () => {},
  ajaxPost: () => {},
};
// Provide a stable localStorage stub for all tests to prevent async callbacks from failing
global.localStorage = {
  getItem: () => null,
  setItem: () => {}
};

// Provide a minimal jQuery-like stub globally for engine.js to avoid heavy DOM wiring
function makeJqStub() {
  const stub = {
    length: 0,
    is: () => false,
    text: () => stub,
    css: () => stub,
    data: () => undefined,
    attr: () => stub,
    append: () => stub,
    html: () => stub,
    show: () => stub,
    hide: () => stub,
    on: () => stub,
    off: () => stub,
    keydown: () => stub,
    click: () => stub,
    fadeIn: () => stub,
    fadeOut: () => stub,
    toggle: () => stub,
    addClass: () => stub,
    removeClass: () => stub,
    find: () => stub,
    first: () => stub,
    closest: () => stub,
    each: () => stub,
    val: () => '',
    width: () => 0,
    height: () => 0,
    offset: () => ({ left: 0, top: 0 }),
    outerWidth: () => 0,
    scrollTop: () => stub,
    ready: () => stub,
    modal: () => stub,
    appendTo: () => stub,
    css: () => stub
  };
  return stub;
}

global.$ = function () { return makeJqStub(); };
global.jQuery = global.$;
global.window.$ = global.$;
global.window.jQuery = global.$;

// Stub setInterval/clearInterval to avoid background timers started by engine.js
global.setInterval = function () { return 0; };
global.clearInterval = function () {};

// Mock alert/confirm/prompt used in engine.js
global.alert = () => {};
global.confirm = () => true;
global.prompt = () => null;

// Provide default Chat and dialog trigger stubs globally so engine.js can reference them
global.Chat = {
  getCurrentPovEntity: () => null,
  addDialogMessage: () => {},
  showConversationBubble: () => {},
  handleLocalConversationEvent: () => {},
  shouldSkipConversationReply: () => false,
};
global.window.Chat = global.Chat;
global.showDialogTriggerBubble = () => {};
global.window.showDialogTriggerBubble = global.showDialogTriggerBubble;

// Mock canvas getContext to provide a minimal 2D API used by engine.js
class Canvas2DMock {
  constructor() {
    this.lineWidth = 1;
    this.strokeStyle = '#000';
    this.fillStyle = '#000';
    this.font = '10px Arial';
    this.textAlign = 'left';
  }
  save() {}
  restore() {}
  beginPath() {}
  moveTo() {}
  lineTo() {}
  quadraticCurveTo() {}
  stroke() {}
  fillText() {}
  clearRect() {}
  arc() {}
  fill() {}
  measureText() { return { width: 0 }; }
}
// Ensure calls to document.createElement('canvas') return an object with getContext
const originalCreateElement = global.document.createElement.bind(global.document);
global.document.createElement = function (tagName) {
  if (tagName && tagName.toLowerCase() === 'canvas') {
    return {
      width: 0,
      height: 0,
      style: {},
      getContext: () => new Canvas2DMock()
    };
  }
  return originalCreateElement(tagName);
};

// Load engine.js into the JSDOM environment
const enginePath = path.resolve(__dirname, 'engine.js');
const engineCode = fs.readFileSync(enginePath, 'utf8');

// Sanity check jQuery
if (typeof global.$ !== 'function' || typeof global.window.$ !== 'function') {
  throw new Error('jQuery not initialized as function before loading engine.js; typeof global.$=' + typeof global.$);
}

// Build a dynamic sandbox that forwards frequently-swapped globals via getters
const sandbox = {
  window: global.window,
  document: global.document,
  navigator: global.navigator,
  console: global.console,
};
const forward = (name) => {
  Object.defineProperty(sandbox, name, {
    get() { return global[name]; },
    set(v) { global[name] = v; },
    configurable: true,
    enumerable: true
  });
};
['$', 'jQuery', 'Utils', 'Chat', 'showDialogTriggerBubble', 'DMSoundManager', 'UserVolumeControl', 'Audio', 'localStorage', 'alert', 'confirm', 'prompt', 'setTimeout', 'setInterval', 'clearInterval'].forEach(forward);

const context = vm.createContext(sandbox);
// Run engine.js with proper filename so V8 coverage can attribute executed lines
new vm.Script(engineCode, { filename: enginePath }).runInContext(context);

// Expose selected symbols from the VM context
const expose = new vm.Script(`({
  formatGameTime: (typeof formatGameTime !== 'undefined') ? formatGameTime : undefined,
  EventQueue: (typeof EventQueue !== 'undefined') ? EventQueue : undefined,
  updateGameTimeDisplay: (typeof updateGameTimeDisplay !== 'undefined') ? updateGameTimeDisplay : undefined,
  drawLine: (typeof drawLine !== 'undefined') ? drawLine : undefined,
  applyViewportTransform: (typeof applyViewportTransform !== 'undefined') ? applyViewportTransform : undefined,
  centerOnTile: (typeof centerOnTile !== 'undefined') ? centerOnTile : undefined,
  centerOnTileXY: (typeof centerOnTileXY !== 'undefined') ? centerOnTileXY : undefined,
  centerOnEntityId: (typeof centerOnEntityId !== 'undefined') ? centerOnEntityId : undefined,
  getTilePositionInContainer: (typeof getTilePositionInContainer !== 'undefined') ? getTilePositionInContainer : undefined,
  getTilePositionForGridCoords: (typeof getTilePositionForGridCoords !== 'undefined') ? getTilePositionForGridCoords : undefined,
  renderMoveQuickAction: (typeof renderMoveQuickAction !== 'undefined') ? renderMoveQuickAction : undefined,
  executeMoveQuickAction: (typeof executeMoveQuickAction !== 'undefined') ? executeMoveQuickAction : undefined,
  updateCoordsBox: (typeof updateCoordsBox !== 'undefined') ? updateCoordsBox : undefined,
  appendTeleporterHoverHint: (typeof appendTeleporterHoverHint !== 'undefined') ? appendTeleporterHoverHint : undefined,
  DmDeleteUndo: (typeof DmDeleteUndo !== 'undefined') ? DmDeleteUndo : undefined,
  actionBarState: (typeof actionBarState !== 'undefined') ? actionBarState : undefined,
  ajaxPost: (typeof ajaxPost !== 'undefined') ? ajaxPost : undefined,
  postWithBusyButton: (typeof postWithBusyButton !== 'undefined') ? postWithBusyButton : undefined,
  switchPOV: (typeof switchPOV !== 'undefined') ? switchPOV : undefined,
  requestEndTurn: (typeof requestEndTurn !== 'undefined') ? requestEndTurn : undefined,
  reportEndTurnBlocked: (typeof reportEndTurnBlocked !== 'undefined') ? reportEndTurnBlocked : undefined,
  N20Busy: (typeof N20Busy !== 'undefined') ? N20Busy : undefined,
  joinMovementPathSegment: (typeof joinMovementPathSegment !== 'undefined') ? joinMovementPathSegment : undefined,
  movementPathDrawOptions: (typeof movementPathDrawOptions !== 'undefined') ? movementPathDrawOptions : undefined,
  movementPathSubmissionBlocked: (typeof movementPathSubmissionBlocked !== 'undefined') ? movementPathSubmissionBlocked : undefined,
  movementCostFeet: (typeof movementCostFeet !== 'undefined') ? movementCostFeet : undefined,
  setMovementPathTestState: (state) => {
    if (Object.prototype.hasOwnProperty.call(state, 'currentPosition')) currentPosition = state.currentPosition;
    if (Object.prototype.hasOwnProperty.call(state, 'movePath')) movePath = state.movePath;
  }
})`);
const Engine = expose.runInContext(context);

describe('engine.js basic behavior', () => {
  test('formatGameTime formats seconds correctly', () => {
    expect(Engine.formatGameTime(0)).toBe('0 seconds');
    expect(Engine.formatGameTime(1)).toBe('1 second');
    expect(Engine.formatGameTime(62)).toBe('1 minute, 2 seconds');
    // engine.js omits minutes/seconds when zero
    expect(Engine.formatGameTime(3600)).toBe('1 hour');
    expect(Engine.formatGameTime(86400 + 3661)).toBe('1 day, 1 hour, 1 minute, 1 second');
  // multiple days with no remainder
    expect(Engine.formatGameTime(2 * 24 * 60 * 60)).toBe('2 days');
  });

  test('updateCoordsBox writes coordinates and tooltip into #coords-box', () => {
    const orig$ = global.$;
    let written = null;
    global.$ = (sel) => {
      if (sel === '#coords-box') {
        return { html: (html) => { written = html; } };
      }
      return orig$(sel);
    };
    try {
      Engine.updateCoordsBox(11, 7, '<p>Difficult Terrain</p><p>Iron Gates</p>');
      expect(written).toContain('X: 11');
      expect(written).toContain('Y: 7');
      expect(written).toContain('Difficult Terrain');
      expect(written).toContain('Iron Gates');
    } finally {
      global.$ = orig$;
    }
  });

  test('appendTeleporterHoverHint adds party travel interact copy', () => {
    const marker = {
      length: 1,
      first() { return this; },
      attr(name) {
        if (name === 'data-destination') return 'Forest Clearing';
        if (name === 'data-party-travel') return '1';
        return '';
      },
    };
    const $tile = { find: () => marker };
    const html = Engine.appendTeleporterHoverHint($tile, '<p>Bright Light</p>');
    expect(html).toContain('→ Forest Clearing');
    expect(html).toContain('Interact to travel with the party');
  });

  test('EventQueue enqueues and processes events in order', async () => {
    const results = [];
    const q = new Engine.EventQueue();
    q.setDebugMode(false);

    // Override processEvent to record order and resolve quickly
    q.processEvent = async (event) => {
      results.push(event.type + ':' + event.message);
    };

    q.enqueue({ type: 'message', message: 'first' });
    q.enqueue({ type: 'message', message: 'second' });
    q.enqueue({ type: 'message', message: 'third' });

    // wait for queue to finish processing (poll via setTimeout to avoid stubbed setInterval)
    await new Promise((resolve, reject) => {
      const start = Date.now();
      const check = () => {
        if (!q.processing) return resolve();
        if (Date.now() - start > 1000) return reject(new Error('Queue did not finish'));
        setTimeout(check, 10);
      };
      setTimeout(check, 10);
    });

    expect(results).toEqual(['message:first', 'message:second', 'message:third']);
  });

  test('drawLine returns early when tile centers are missing (no ctx calls)', () => {
    // Fake ctx that throws if methods are called
    const calls = [];
    const ctx = new Proxy({}, {
      get: () => () => { calls.push('called'); }
    });

    // Use coordinates that won't map to existing tiles with our stub
    Engine.drawLine(ctx, { x: 1, y: 1 }, { x: 2, y: 2 }, { withArrow: true, text: 'test' });

    // When centers are missing, drawLine should exit without invoking ctx
    expect(calls.length).toBe(0);
  });

  test('getTilePositionInContainer uses tile grid layout under .image-container', () => {
    const origQuery = document.querySelector.bind(document);
    const tilesEl = {
      offsetLeft: -70,
      offsetTop: -70,
      getAttribute: (name) => (name === 'data-tile-size' ? '70' : null)
    };
    const mapEl = { offsetLeft: 0, offsetTop: 0 };
    document.querySelector = (sel) => {
      if (sel === '.tiles-container') return tilesEl;
      if (sel === '.image-container') return mapEl;
      return origQuery(sel);
    };

    const $tile = {
      length: 1,
      data: (key) => {
        if (key === 'coords-x') return 2;
        if (key === 'coords-y') return 3;
        return undefined;
      }
    };

    const pos = Engine.getTilePositionInContainer($tile, 70, 70);
    expect(pos).toEqual({ left: 189, top: 253 });

    document.querySelector = origQuery;
  });

  test('applyViewportTransform invalidates movement grid cache before updating transform', () => {
    const originalUtils = global.Utils;
    const original$ = global.$;
    const cssCalls = [];
    let invalidations = 0;

    global.Utils = {
      invalidateMovementGridCache: () => {
        invalidations += 1;
      }
    };

    global.$ = (selector) => {
      if (selector === '.image-container') {
        return {
          length: 1,
          css: (styles) => {
            cssCalls.push(styles);
          }
        };
      }
      return original$(selector);
    };

    Engine.applyViewportTransform();

    expect(invalidations).toBe(1);
    expect(cssCalls).toHaveLength(1);
    expect(cssCalls[0]).toHaveProperty('transform');

    global.Utils = originalUtils;
    global.$ = original$;
  });

  test('updateGameTimeDisplay writes formatted text into #game-time-text', () => {
    let written = null;
    const orig$ = global.$;
    // Swap $ just for this test to capture text writes
    global.$ = (selector) => {
      if (selector === '#game-time-text') {
        return {
          text: (val) => { written = val; return this; }
        };
      }
      return orig$(selector);
    };

    Engine.updateGameTimeDisplay(3661); // 1h 1m 1s

    expect(written).toBe('1 hour, 1 minute, 1 second');

    // restore
    global.$ = orig$;
  });

  test('EventQueue drops oldest when exceeding maxQueueSize', async () => {
    const q = new Engine.EventQueue();
    q.setDebugMode(false);
    q.maxQueueSize = 2;

    const processed = [];
    q.processEvent = async (evt) => { processed.push(evt.message); };

    // Prevent auto-processing so we can overflow the queue
    q.processing = true;
    q.enqueue({ type: 'message', message: 'a' });
    q.enqueue({ type: 'message', message: 'b' });
    q.enqueue({ type: 'message', message: 'c' }); // should drop 'a'

    expect(q.queue.length).toBe(2);

    q.processing = false;
    await q.processNext();

    expect(processed).toEqual(['b', 'c']);
  });

  test('EventQueue inserts ~100ms delay between consecutive move events', async () => {
    const q = new Engine.EventQueue();
    q.setDebugMode(false);

    // Make processEvent very fast
    q.processEvent = async () => {};

    const start = Date.now();
    q.enqueue({ type: 'move', message: 'm1' });
    q.enqueue({ type: 'move', message: 'm2' });

    await new Promise((resolve) => {
      const poll = () => {
        if (!q.processing && q.queue.length === 0) return resolve();
        setTimeout(poll, 5);
      };
      setTimeout(poll, 5);
    });

    const elapsed = Date.now() - start;
    expect(elapsed).toBeGreaterThanOrEqual(95); // allow small scheduling jitter
  });

  test('EventQueue getStatus reflects processing and counts', async () => {
    const q = new Engine.EventQueue();
    q.setDebugMode(false);
    q.processEvent = async () => {};

    // Initially empty
    let status = q.getStatus();
    expect(typeof status.queueLength).toBe('number');
    expect(typeof status.processing).toBe('boolean');
    expect(typeof status.processedCount).toBe('number');
    expect(typeof status.maxQueueSize).toBe('number');

    q.enqueue({ type: 'message', message: 'one' });
    q.enqueue({ type: 'message', message: 'two' });

    await new Promise((resolve) => {
      const poll = () => {
        if (!q.processing && q.queue.length === 0) return resolve();
        setTimeout(poll, 5);
      };
      setTimeout(poll, 5);
    });

    status = q.getStatus();
    expect(status.queueLength).toBe(0);
    expect(status.processing).toBe(false);
    expect(status.processedCount).toBeGreaterThanOrEqual(2);
  });

  test('EventQueue.processEvent logs message for type "message"', async () => {
    const q = new Engine.EventQueue();
    q.setDebugMode(false);
    const spy = jest.spyOn(console, 'log').mockImplementation(() => {});
    try {
      await q.processEvent({ type: 'message', message: 'hello-world' });
      const calls = spy.mock.calls.map(args => args.join(' '));
      expect(calls.some(c => c.includes('hello-world'))).toBe(true);
    } finally {
      spy.mockRestore();
    }
  });

  test('EventQueue.processEvent logs error for type "error"', async () => {
    const q = new Engine.EventQueue();
    q.setDebugMode(false);
    const spy = jest.spyOn(console, 'error').mockImplementation(() => {});
    try {
      await q.processEvent({ type: 'error', message: 'bad-thing' });
      const calls = spy.mock.calls.map(args => args.join(' '));
      expect(calls.some(c => c.includes('bad-thing'))).toBe(true);
    } finally {
      spy.mockRestore();
    }
  });

  test('centerOnTile animates scroll and toggles highlights', () => {
    const calls = { animate: null, faded: 0, addedRed: false, removedRed: false };

    // Build a fake tile element API with the minimal methods used
    const tileEl = {
      classList: new Set(),
      getBoundingClientRect: () => ({ left: 100, top: 200, width: 50, height: 50 }),
    };

    // Local $ override for this test
    const orig$ = global.$;
    const origUtils = global.Utils;
    global.Utils = {
      ...(origUtils || {}),
      viewportCoordsFromTile: null,
    };
    global.$ = (sel) => {
      // The function should receive the tile as a jQuery-like object, so we return our stub when it gets passed in
      if (sel === tileStub) return tileStub;
      // .tile and .tile .entity selections
      if (sel === '.tile .entity') {
        return { removeClass: () => { calls.removedRed = true; return this; } };
      }
      if (sel === '.tile') {
        return { removeClass: (cls) => { if (cls === 'focus-highlight-red') calls.removedRed = true; return this; } };
      }
      if (sel === 'html, body') {
        return { animate: (obj, ms, cb) => { calls.animate = { obj, ms }; if (cb) cb(); return this; } };
      }
      if (sel === '.image-container') {
        return { length: 1, css: () => {} };
      }
      if (sel === '#main-map-area') {
        return { length: 1, 0: { getBoundingClientRect: () => ({ width: 800, height: 600, left: 0, top: 0 }) } };
      }
      if (sel === '.tiles-container') {
        return { data: () => 70 };
      }
      return orig$(sel);
    };

    const tileStub = {
      0: tileEl,
      length: 1,
      width: () => 50,
      height: () => 50,
      offset: () => ({ left: 100, top: 200 }),
      data: (key) => key === 'coords-x' ? 5 : (key === 'coords-y' ? 3 : null),
      find: () => ({ addClass: (cls) => { if (cls === 'focus-highlight') {} return tileStub; } }),
      fadeOut: (ms) => { calls.faded += 1; return tileStub; },
      fadeIn: (ms) => { calls.faded += 1; return tileStub; },
      addClass: (cls) => { if (cls === 'focus-highlight-red') calls.addedRed = true; return tileStub; }
    };

    // Mock window size
    Object.defineProperty(global.window, 'innerWidth', { value: 800, configurable: true });
    Object.defineProperty(global.window, 'innerHeight', { value: 600, configurable: true });

    // centerOnTile is exposed as Engine.centerOnTile
    Engine.centerOnTile(tileStub, true);

    // Now uses viewport transform instead of scroll animation
    expect(calls.faded).toBe(2); // fadeOut + fadeIn
    expect(calls.addedRed).toBe(true);

    global.$ = orig$;
    global.Utils = origUtils;
  });

  test('centerOnTileXY selects tile by coords and triggers centering', () => {
    const seen = { selected: null };
    const orig$ = global.$;

    const tileStub = {
      length: 1,
      width: () => 50,
      height: () => 50,
      offset: () => ({ left: 100, top: 200 }),
      data: (key) => key === 'coords-x' ? 7 : (key === 'coords-y' ? 9 : null),
      find: () => ({ addClass: () => tileStub }),
      fadeOut: () => tileStub,
      fadeIn: () => tileStub,
      addClass: () => tileStub
    };

    global.$ = (sel) => {
      const m = sel && sel.match?.(/\.tile\[data-coords-x="(\d+)"\]\[data-coords-y="(\d+)"\]/);
      if (m) { seen.selected = { x: Number(m[1]), y: Number(m[2]) }; return tileStub; }
      if (sel === '.tile') { return { removeClass: () => ({}) } }
      if (sel === '.tile .entity') { return { removeClass: () => ({}) } }
      if (sel === '.image-container') { return { length: 1, css: () => {} }; }
      if (sel === '#main-map-area') { return { length: 1, 0: { getBoundingClientRect: () => ({ width: 800, height: 600, left: 0, top: 0 }) } }; }
      if (sel === '.tiles-container') { return { data: () => 70 }; }
      return orig$(sel);
    };

    // Window size
    Object.defineProperty(global.window, 'innerWidth', { value: 800, configurable: true });
    Object.defineProperty(global.window, 'innerHeight', { value: 600, configurable: true });

    Engine.centerOnTileXY(7, 9, true);

    expect(seen.selected).toEqual({ x: 7, y: 9 });

    global.$ = orig$;
  });

  test('centerOnEntityId selects tile by id and triggers centering', () => {
    const seen = { id: null };
    const orig$ = global.$;
    const origUtils = global.Utils;
    global.Utils = {
      ...(origUtils || {}),
      getEntityTile: null,
      viewportCoordsFromTile: null,
    };

    const tileStub = {
      length: 1,
      first: () => tileStub,
      width: () => 50,
      height: () => 50,
      offset: () => ({ left: 100, top: 200 }),
      data: (key) => key === 'coords-x' ? 5 : (key === 'coords-y' ? 3 : null),
      find: () => ({ addClass: () => tileStub }),
      fadeOut: () => tileStub,
      fadeIn: () => tileStub,
      addClass: () => tileStub
    };

    global.$ = (sel) => {
      const m = sel && sel.match?.(/\.tile\[data-coords-id="(.+?)"\]/);
      if (m) { seen.id = m[1]; return tileStub; }
      if (sel === '.tile') { return { removeClass: () => ({}) } }
      if (sel === '.tile .entity') { return { removeClass: () => ({}) } }
      if (sel === '.image-container') { return { length: 1, css: () => {} }; }
      if (sel === '#main-map-area') { return { length: 1, 0: { getBoundingClientRect: () => ({ width: 800, height: 600, left: 0, top: 0 }) } }; }
      if (sel === '.tiles-container') { return { data: () => 70 }; }
      return orig$(sel);
    };

    // Window size
    Object.defineProperty(global.window, 'innerWidth', { value: 800, configurable: true });
    Object.defineProperty(global.window, 'innerHeight', { value: 600, configurable: true });

    Engine.centerOnEntityId('E-123');

    expect(seen.id).toBe('E-123');

    global.$ = orig$;
    global.Utils = origUtils;
  });

  test('EventQueue focus event centers on coords with highlight', async () => {
    const q = new Engine.EventQueue();
    const seen = { selected: null };
    const orig$ = global.$;

    const tileStub = {
      length: 1,
      width: () => 50,
      height: () => 50,
      offset: () => ({ left: 100, top: 200 }),
      data: (key) => key === 'coords-x' ? 3 : (key === 'coords-y' ? 5 : null),
      find: () => ({ addClass: () => tileStub }),
      fadeOut: () => tileStub,
      fadeIn: () => tileStub,
      addClass: () => tileStub
    };

    global.$ = (sel) => {
      const m = sel && sel.match?.(/\.tile\[data-coords-x="(\d+)"\]\[data-coords-y="(\d+)"\]/);
      if (m) { seen.selected = { x: Number(m[1]), y: Number(m[2]) }; return tileStub; }
      if (sel === 'html, body') { return { animate: (o, ms, cb) => { calls.animate = { o, ms }; if (cb) cb(); return this; } }; }
      if (sel === '.tile') { return { removeClass: () => ({}) } }
      if (sel === '.tile .entity') { return { removeClass: () => ({}) } }
      if (sel === '.image-container') { return { length: 1, css: () => {} }; }
      if (sel === '#main-map-area') { return { length: 1, 0: { getBoundingClientRect: () => ({ width: 800, height: 600, left: 0, top: 0 }) } }; }
      if (sel === '.tiles-container') { return { data: () => 70 }; }
      return orig$(sel);
    };

    Object.defineProperty(global.window, 'innerWidth', { value: 800, configurable: true });
    Object.defineProperty(global.window, 'innerHeight', { value: 600, configurable: true });

    q.enqueue({ type: 'focus', message: { x: 3, y: 5 } });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(seen.selected).toEqual({ x: 3, y: 5 });

    global.$ = orig$;
  });

  test('EventQueue turn event updates game time display when game_time is provided', async () => {
    const q = new Engine.EventQueue();

    // Stub Utils.ajaxGet used by refreshTurn
    const originalUtils = global.Utils;
    global.Utils = { ajaxGet: (url, data, cb) => { if (typeof cb === 'function') cb('<div/>'); } };

    // Capture writes to #game-time-text
    let written = null;
    const orig$ = global.$;
    global.$ = (sel) => {
      if (sel === '#game-time-text') {
        return { text: (val) => { written = val; return this; } };
      }
      if (sel === '.game-turn-container') {
        return { html: () => ({ show: () => ({}) }) };
      }
      return orig$(sel);
    };

    q.enqueue({ type: 'turn', message: { game_time: 3661 } });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(written).toBe('1 hour, 1 minute, 1 second');

    // Restore
    global.$ = orig$;
    global.Utils = originalUtils;
  });

  test('EventQueue console event appends message to console container', async () => {
    const q = new Engine.EventQueue();
    const appended = [];
    const orig$ = global.$;

    const consoleInner = { append: (html) => { appended.push(html); return consoleInner; } };
    const consoleContainer = { 0: { scrollHeight: 100 }, scrollTop: () => consoleContainer };

    global.$ = (sel) => {
      if (sel === '#console-container #console') {
        return consoleInner;
      }
      if (sel === '#console-container') {
        return consoleContainer;
      }
      return orig$(sel);
    };

    q.enqueue({ type: 'console', message: 'hello-console' });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(appended.some(x => String(x).includes('<p>hello-console</p>'))).toBe(true);

    global.$ = orig$;
  });

  test('EventQueue console event delegates to N20LogRender when present', async () => {
    const q = new Engine.EventQueue();
    const calls = [];
    global.window.N20LogRender = {
      appendEntry: (container, data, scroll) => calls.push({ container, data, scroll }),
    };

    const data = {
      type: 'console',
      message: '2026:01:01.10:00:00: Goblin died.',
      html: '<span class="log-ent" data-uid="g1">Goblin</span> died.',
      timestamp: '2026:01:01.10:00:00',
      line_class: 'log-death',
      rich: { kind: 'died' },
    };
    q.enqueue(data);

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(calls.length).toBe(1);
    expect(calls[0].container).toBe('#console-container #console');
    expect(calls[0].data).toBe(data);
    expect(calls[0].scroll).toBe('#console-container');

    delete global.window.N20LogRender;
  });

  test('EventQueue map event updates image, containers, canvas, and refreshes tiles', async () => {
    const q = new Engine.EventQueue();

    const calls = { imageAttr: null, imageCss: null, imageContainerCss: null, tilesAreaCss: null, tilesDataSet: null };
    const orig$ = global.$;
    const origQS = global.document.querySelector.bind(global.document);

    const tilesContainerData = { width: null, height: null, tileSize: 32 };

    const imageObj = {
      attr: (k, v) => { if (k === 'src') calls.imageAttr = v; return imageObj; },
      css: (o) => { calls.imageCss = o; return imageObj; }
    };
    const imageContainerObj = { css: (o) => { calls.imageContainerCss = o; return imageContainerObj; } };
    const tilesAreaObj = { css: (o) => { calls.tilesAreaCss = o; return tilesAreaObj; } };
    const tilesContainerObj = {
      data: (arg) => {
        if (arg && typeof arg === 'object') { calls.tilesDataSet = arg; return tilesContainerObj; }
        if (arg === 'tile-size') return tilesContainerData.tileSize;
        return undefined;
      }
    };

    global.$ = (sel) => {
      if (sel === '.tiles-container') return tilesContainerObj;
      if (sel === '.image-container img') return imageObj;
      if (sel === '.image-container') return imageContainerObj;
      if (sel === '#tiles-area') return tilesAreaObj;
      return orig$(sel);
    };

    const canvasStub = { width: 0, height: 0 };
    global.document.querySelector = (selector) => {
      if (selector === 'canvas') return canvasStub;
      return origQS(selector);
    };

    const origUtils = global.Utils;
    global.Utils = { refreshTileSet: jest.fn(), ajaxGet: () => {} };

    q.enqueue({ type: 'map', message: 'http://example/map.png', width: 640, height: 480, image_offset_px: [10, 20] });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(calls.tilesDataSet).toEqual({ width: 640, height: 480 });
    expect(calls.imageAttr).toBe('http://example/map.png');
    expect(calls.imageCss).toEqual({ width: '640px', objectFit: 'cover', objectPosition: 'top', height: '' });
    // Matches Utils.updateMapDisplay: image_offset_px is applied to the tiles
    // area only; the image container stays at (tile_size, tile_size).
    expect(calls.imageContainerCss).toEqual({ height: '480px', top: tilesContainerData.tileSize, left: tilesContainerData.tileSize });
    expect(calls.tilesAreaCss).toEqual({ top: -tilesContainerData.tileSize - 20, left: -tilesContainerData.tileSize - 10 });
    expect(canvasStub.width).toBe(640 + tilesContainerData.tileSize);
    expect(canvasStub.height).toBe(480 + tilesContainerData.tileSize);
    expect(global.Utils.refreshTileSet).toHaveBeenCalled();

    global.$ = orig$;
    global.document.querySelector = origQS;
    global.Utils = origUtils;
  });

  test('renderMoveQuickAction shows quick icon for reachable empty hovered tile', () => {
    const orig$ = global.$;

    const tileStub = {
      length: 1,
      is: (selector) => selector === ':hover',
      find: () => ({ length: 0, remove: () => {} })
    };

    const rendered = { count: 0 };
    const originals = new vm.Script(`({
      shouldEnableMoveQuickAction,
      isTileOccupiedForMoveQuickAction,
      resolveMoveQuickActionPathToTile,
      ensureMoveQuickActionLayer
    })`).runInContext(context);

    new vm.Script(`
      shouldEnableMoveQuickAction = () => true;
      isTileOccupiedForMoveQuickAction = () => false;
      resolveMoveQuickActionPathToTile = (_tile, done) => done({ path: [[1,1],[1,2]], placeable: true, cost: { budget: 0, original_budget: 30 } });
      ensureMoveQuickActionLayer = () => { __renderedCounter.count += 1; return {}; };
    `).runInContext(context);

    context.__renderedCounter = rendered;
    Engine.renderMoveQuickAction(tileStub);
    expect(rendered.count).toBe(1);
    delete context.__renderedCounter;

    context.__origQuickMoveFns = originals;
    new vm.Script(`
      shouldEnableMoveQuickAction = __origQuickMoveFns.shouldEnableMoveQuickAction;
      isTileOccupiedForMoveQuickAction = __origQuickMoveFns.isTileOccupiedForMoveQuickAction;
      resolveMoveQuickActionPathToTile = __origQuickMoveFns.resolveMoveQuickActionPathToTile;
      ensureMoveQuickActionLayer = __origQuickMoveFns.ensureMoveQuickActionLayer;
    `).runInContext(context);
    delete context.__origQuickMoveFns;

    global.$ = orig$;
  });

  test('executeMoveQuickAction posts MoveAction with resolved path', () => {
    const orig$ = global.$;
    const origUtils = global.Utils;
    const oldAjax = global.$.ajax;
    const calls = [];
    const originals = new vm.Script(`({
      getMoveQuickActionPovUid,
      resolveMoveQuickActionPathToTile,
      noteMoveActionCompleted,
      hideMoveQuickActionLayer,
      clearMoveQuickActionPreview
    })`).runInContext(context);

    const tileStub = {
      length: 1,
      find: () => ({ remove: () => {} })
    };

    const btnStub = {};
    const btnJq = {
      length: 1,
      closest: () => tileStub,
      prop: () => btnJq,
      is: () => false,
    };

    global.$ = (selectorOrObj) => {
      if (selectorOrObj === btnStub) {
        return btnJq;
      }
      if (selectorOrObj === 'body') {
        return { attr: () => 'hero-1' };
      }
      return orig$(selectorOrObj);
    };

    global.Utils = {
      ...(global.Utils || {}),
      showToast: jest.fn(),
    };

    new vm.Script(`
      getMoveQuickActionPovUid = () => 'hero-1';
      resolveMoveQuickActionPathToTile = (_tile, done) => done({ path: [[3,3],[3,4]], placeable: true, cost: { budget: 0, original_budget: 30 } });
      noteMoveActionCompleted = () => {};
      hideMoveQuickActionLayer = () => {};
      clearMoveQuickActionPreview = () => {};
    `).runInContext(context);

    context.__ajaxCalls = calls;
    global.$.ajax = (opts) => {
      calls.push({ url: opts.url, payload: JSON.parse(opts.data || '{}') });
      if (opts && typeof opts.success === 'function') {
        opts.success({ status: 'ok' });
      }
    };
    Engine.executeMoveQuickAction(btnStub);

    expect(calls).toHaveLength(1);
    expect(calls[0].url).toBe('/action');
    expect(calls[0].payload.id).toBe('hero-1');
    expect(calls[0].payload.action).toBe('MoveAction');
    expect(calls[0].payload.path).toEqual([[3, 3], [3, 4]]);

    delete context.__ajaxCalls;
    context.__origExecuteMoveQuickFns = originals;
    new vm.Script(`
      getMoveQuickActionPovUid = __origExecuteMoveQuickFns.getMoveQuickActionPovUid;
      resolveMoveQuickActionPathToTile = __origExecuteMoveQuickFns.resolveMoveQuickActionPathToTile;
      noteMoveActionCompleted = __origExecuteMoveQuickFns.noteMoveActionCompleted;
      hideMoveQuickActionLayer = __origExecuteMoveQuickFns.hideMoveQuickActionLayer;
      clearMoveQuickActionPreview = __origExecuteMoveQuickFns.clearMoveQuickActionPreview;
    `).runInContext(context);
    delete context.__origExecuteMoveQuickFns;

    global.$.ajax = oldAjax;
    global.$ = orig$;
    global.Utils = origUtils;
  });

  test('EventQueue refresh_map calls Utils.refreshTileSet safely', async () => {
    const q = new Engine.EventQueue();
    const orig$ = global.$;

    global.$ = (sel) => {
      if (sel === 'body' || sel === 'body') {
        return {
          data: (key) => (key === 'role' ? 'dm' : undefined),
          attr: () => '',
        };
      }
      if (sel === '.tile') {
        return {
          removeClass: () => ({ }),
          each: () => {}
        };
      }
      if (sel === '.moving-entity-sprite') {
        return { remove: () => {} };
      }
      if (sel === '.entity') {
        return { css: () => {} };
      }
      return orig$(sel);
    };

    const origUtils = global.Utils;
    // Mock refreshTileSet to call the callback immediately
    global.Utils = { 
      ajaxGet: () => {},
      refreshTileSet: jest.fn((a, b, c, d, e, callback) => {
        if (typeof callback === 'function') callback();
      })
    };

    q.enqueue({ type: 'refresh_map' });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    await new Promise((resolve) => setTimeout(resolve, 240));

    expect(global.Utils.refreshTileSet).toHaveBeenCalled();

    global.$ = orig$;
    global.Utils = origUtils;
  });

  test('EventQueue party_membership refreshes portraits, toasts, and hides invite', async () => {
    const q = new Engine.EventQueue();
    const orig$ = global.$;
    const origUtils = global.Utils;
    const origChat = global.Chat;
    const dialogMessages = [];
    let inviteHidden = false;

    global.$ = (sel) => {
      if (sel === '#dialogEntityName') {
        return { data: (key) => (key === 'entity-id' ? 'npc_sister_anya' : undefined) };
      }
      if (sel === '#dialogInviteParty') {
        return {
          hide: () => { inviteHidden = true; },
          show: () => { inviteHidden = false; },
          toggle: (visible) => { inviteHidden = !visible; },
        };
      }
      return orig$(sel);
    };
    global.Utils = {
      ajaxGet: () => {},
      showToast: jest.fn(),
      refreshPortraits: jest.fn(),
      refreshTileSet: jest.fn((a, b, c, d, e, callback) => {
        if (typeof callback === 'function') callback();
      }),
    };
    const chatMock = {
      ...origChat,
      addDialogMessage: jest.fn((kind, text, type) => {
        dialogMessages.push({ kind, text, type });
      }),
    };
    global.Chat = chatMock;
    global.window.Chat = chatMock;

    q.enqueue({
      type: 'party_membership',
      message: {
        action: 'join',
        entity_uid: 'npc_sister_anya',
        name: 'Sister Anya',
        text: 'Sister Anya joined the party.',
        owners: ['keo'],
      },
    });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(global.Utils.showToast).toHaveBeenCalledWith('Sister Anya joined the party.');
    expect(global.Utils.refreshPortraits).toHaveBeenCalled();
    expect(inviteHidden).toBe(true);
    expect(dialogMessages.some((row) => row.text === 'Sister Anya joined the party.')).toBe(true);

    global.$ = orig$;
    global.Utils = origUtils;
    global.Chat = origChat;
    global.window.Chat = origChat;
  });

  test('EventQueue prompt shows alert and posts response', async () => {
    const q = new Engine.EventQueue();
    const alerts = [];
    const origAlert = global.alert;
    global.alert = (msg) => alerts.push(msg);

    const oldAjax = global.$.ajax;
    const ajaxCalls = [];
    global.$.ajax = (opts) => { ajaxCalls.push(opts); if (opts && typeof opts.success === 'function') opts.success('ok'); };

    q.enqueue({ type: 'prompt', message: 'Say something', callback: 'cb123' });

    await new Promise((resolve) => {
      const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); };
      setTimeout(poll, 5);
    });

    expect(alerts[0]).toBe('Say something');
    expect(ajaxCalls.length).toBe(1);
    expect(ajaxCalls[0].url).toBe('/response');

    // Restore
    global.alert = origAlert;
    global.$.ajax = oldAjax;
  });

  test('EventQueue initiative hides start buttons and shows end-battle', async () => {
    const q = new Engine.EventQueue();
    const actions = { hide: [], show: [] };
    const orig$ = global.$;

    const turnOrderObj = { html: () => ({ }), show: () => ({ }) };

    global.$ = (sel) => {
      if (sel === '#turn-order') return turnOrderObj;
      if (sel === '#battle-turn-order') return { show: () => ({}) };
      if (sel === '#start-initiative, #start-battle') return { hide: () => { actions.hide.push(sel); return this; } };
      if (sel === '#end-battle') return { show: () => { actions.show.push(sel); return this; } };
      return orig$(sel);
    };

    const origUtils = global.Utils;
    global.Utils = { ajaxGet: (url, data, cb) => { if (cb) cb('<li/>'); } };

    q.enqueue({ type: 'initiative' });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(actions.hide).toContain('#start-initiative, #start-battle');
    expect(actions.show).toContain('#end-battle');

    global.$ = orig$;
    global.Utils = origUtils;
  });

  test('EventQueue stop clears turn order, hides panels, toggles buttons', async () => {
    const q = new Engine.EventQueue();
    const record = { cleared: false, gameTurnHidden: false, orderFaded: false, startShown: false, endHidden: false };
    const orig$ = global.$;

    global.$ = (sel) => {
      if (sel === '#turn-order') return { html: (v) => { if (v === '') record.cleared = true; return this; } };
      if (sel === '.game-turn-container') return { hide: () => { record.gameTurnHidden = true; return this; } };
      if (sel === '#battle-turn-order') return { fadeOut: () => { record.orderFaded = true; return this; } };
      if (sel === '#start-initiative, #start-battle') return { show: () => { record.startShown = true; return this; } };
      if (sel === '#end-battle') return { hide: () => { record.endHidden = true; return this; } };
      return orig$(sel);
    };

    q.enqueue({ type: 'stop' });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(record.cleared).toBe(true);
    expect(record.gameTurnHidden).toBe(true);
    expect(record.orderFaded).toBe(true);
    expect(record.startShown).toBe(true);
    expect(record.endHidden).toBe(true);

    global.$ = orig$;
  });

  test('EventQueue switch_map calls Utils.switchMap and runs callback', async () => {
    const q = new Engine.EventQueue();
    const origUtils = global.Utils;
    const calls = [];
    global.Utils = { switchMap: (mapId, canvas, cb) => { calls.push({ mapId, canvas: !!canvas }); if (cb) cb(); } };

    q.enqueue({ type: 'switch_map', message: { map: 'MAP-42' } });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(calls[0].mapId).toBe('MAP-42');
    expect(typeof calls[0].canvas === 'boolean').toBe(true);

    global.Utils = origUtils;
  });

  test('EventQueue reaction fetches modal content and shows modal', async () => {
    const q = new Engine.EventQueue();
    const orig$ = global.$;
    const events = { htmlSet: null, modalShown: false };

    global.$ = (sel) => {
      if (sel === '#reaction-modal .reaction-content') return { html: (v) => { events.htmlSet = v; return this; } };
      if (sel === '#reaction-modal') return { modal: (cmd) => { if (cmd === 'show') events.modalShown = true; return this; } };
      return orig$(sel);
    };

    const origUtils = global.Utils;
    global.Utils = { ajaxGet: (url, data, cb) => { if (url === '/reaction' && cb) cb('<div>content</div>'); } };

    q.enqueue({ type: 'reaction' });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(events.htmlSet).toContain('content');
    expect(events.modalShown).toBe(true);

    global.$ = orig$;
    global.Utils = origUtils;
  });

  test('EventQueue command_response appends to #command-output', async () => {
    const q = new Engine.EventQueue();
    const orig$ = global.$;
    const appended = [];

    global.$ = (sel) => {
      if (sel === '#command-output') return { append: (v) => { appended.push(v); return this; } };
      return orig$(sel);
    };

    q.enqueue({ type: 'command_response', message: 'ACK' });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(appended).toContain('ACK\n');

    global.$ = orig$;
  });

  test('EventQueue narration event calls Utils.showNarration with message and map_name', async () => {
    const q = new Engine.EventQueue();
    const calls = [];
    const origUtils = global.Utils;
    global.Utils = { ...origUtils, showNarration: (narration, mapName) => { calls.push({ narration, mapName }); } };

    q.enqueue({ type: 'narration', message: { on_enter: { title: 'The Library', text: 'A grand room.', once: true } }, map_name: '2nd_floor' });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(calls.length).toBe(1);
    expect(calls[0].narration.on_enter.title).toBe('The Library');
    expect(calls[0].mapName).toBe('2nd_floor');

    global.Utils = origUtils;
  });

  test('EventQueue stoptrack fades out and clears active sound (pauses audio)', async () => {
    const q = new Engine.EventQueue();

    // Mock Audio and seed via track event
    const originalAudio = global.Audio;
    const created = [];
    global.Audio = function (url) { this.url = url; this.volume = 0.5; this.loop = false; this.currentTime = 0; this.play = jest.fn(); this.pause = jest.fn(); created.push(this); };

    // Ensure slider stub exists and modal not visible to avoid updateUI
    const orig$ = global.$;
    global.$ = (sel) => { if (sel === '.volume-slider') return { val: () => ({}) }; if (sel === '#modal-1') return { hasClass: () => false, is: () => false }; return orig$(sel); };

    // Seed active audio
    q.enqueue({ type: 'track', message: { url: 'u.mp3', track_id: 'TR-X', volume: 50, id: 'TR-X' } });
    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    // Provide async interval that runs callbacks until cleared
    const origSetInterval = global.setInterval;
    const origClearInterval = global.clearInterval;
    global.setInterval = (cb, _ms) => { const handle = { cleared: false }; const tick = () => { if (handle.cleared) return; cb(); setTimeout(tick, 0); }; setTimeout(tick, 0); return handle; };
    global.clearInterval = (handle) => { if (handle) handle.cleared = true; };

    q.enqueue({ type: 'stoptrack' });

    await new Promise((resolve) => { setTimeout(resolve, 20); });
    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(created[0].pause).toHaveBeenCalled();

    // Restore
    global.setInterval = origSetInterval;
    global.clearInterval = origClearInterval;
    global.Audio = originalAudio;
    global.$ = orig$;
  });

  test('EventQueue volume updates active sound volume and slider, and schedules user volume apply', async () => {
    const q = new Engine.EventQueue();

    // Mock Audio and seed via track event
    const originalAudio = global.Audio;
    const created = [];
    global.Audio = function (url) { this.url = url; this.volume = 1; this.loop = false; this.currentTime = 0; this.play = jest.fn(); this.pause = jest.fn(); created.push(this); };

    // Stub localStorage to avoid errors in DMSoundManager/UserVolumeControl
    const originalLocalStorage = global.localStorage;
    global.localStorage = { getItem: () => null, setItem: () => {} };

    const originalUVC = global.UserVolumeControl;
    global.UserVolumeControl = { applyUserVolume: jest.fn() };

    const orig$ = global.$;
    let sliderValSet = null;
    global.$ = (sel) => {
      if (sel === '.volume-slider') return { val: (v) => { sliderValSet = v; return this; } };
      if (sel === '#modal-1') return { hasClass: () => false, is: () => false }; // avoid updateUI
      if (sel === '.volume-display') return { text: () => ({}) };
      if (sel === 'body' || sel === 'body') return { attr: () => undefined }; // default DM volume 50
      return orig$(sel);
    };

    // Seed via track event
    q.enqueue({ type: 'track', message: { url: 'seed.mp3', track_id: 'T-1', volume: 60, id: 'T-1' } });
    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    // Now send volume event
    q.enqueue({ type: 'volume', message: { volume: 42 } });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(created[created.length - 1].volume).toBeCloseTo(0.42, 5);
    expect(sliderValSet).toBe(42);

    // Restore
    global.Audio = originalAudio;
    global.$ = orig$;
    global.UserVolumeControl = originalUVC;
    global.localStorage = originalLocalStorage;
  });

  test('EventQueue track creates and plays Audio with correct volume', async () => {
    const q = new Engine.EventQueue();

    const originalAudio = global.Audio;
    const created = [];
    global.Audio = function (url) { this.url = url.startsWith('/assets/') ? url : '/assets/' + url; this.volume = 0; this.loop = false; this.currentTime = 0; this.play = jest.fn(); this.pause = jest.fn(); created.push(this); };

    const orig$ = global.$;
    global.$ = (sel) => { if (sel === '.volume-slider') return { val: () => ({}) }; if (sel === '#modal-1') return { hasClass: () => false, is: () => false }; if (sel === 'body' || sel === 'body') return { attr: () => undefined }; return orig$(sel); };

    // Stub localStorage to avoid errors in UserVolumeControl
    const originalLocalStorage = global.localStorage;
    global.localStorage = { getItem: () => null, setItem: () => {} };

    q.enqueue({ type: 'track', message: { url: 'u.mp3', track_id: 'TR-9', volume: 77, id: 'TR-9' } });

    await new Promise((resolve) => { const poll = () => { if (!q.processing && q.queue.length === 0) return resolve(); setTimeout(poll, 5); }; setTimeout(poll, 5); });

    expect(created[0].url).toBe('/assets/u.mp3');
    // Verify initial volume set by playSound (prior to any user-volume adjustment)
    expect(created[0].volume).toBeCloseTo(0.77, 5);
    expect(created[0].play).toHaveBeenCalled();

    // Restore
    global.Audio = originalAudio;
    global.$ = orig$;
    global.localStorage = originalLocalStorage;
  });

  test('Conversation event: dialog-visible shows dialog; directed-to-POV triggers opener; visual-only skips bubbles; else bubble; invalid payload warns', async () => {
    const q = new Engine.EventQueue();

    // Create DOM nodes referenced by selectors
    const panel = document.createElement('div');
    panel.id = 'jrpgDialogPanel';
    const nameEl = document.createElement('div');
    nameEl.id = 'dialogEntityName';
    nameEl.setAttribute('data-entity-id', 'E1');
    document.body.appendChild(panel);
    document.body.appendChild(nameEl);

    const tile = document.createElement('div');
    tile.className = 'tile';
    tile.setAttribute('data-coords-id', 'E1');
    const nameplate = document.createElement('div');
    nameplate.className = 'nameplate';
    nameplate.textContent = 'NPC-1';
    tile.appendChild(nameplate);
    document.body.appendChild(tile);

    // Spies
    const dialogSpy = jest.spyOn(global.Chat, 'addDialogMessage').mockImplementation(() => {});
    const bubbleSpy = jest.spyOn(global.Chat, 'showConversationBubble').mockImplementation(() => {});
    const triggerSpy = jest.spyOn(global, 'showDialogTriggerBubble').mockImplementation(() => {});
    const povSpy = jest.spyOn(global.Chat, 'getCurrentPovEntity').mockImplementation(() => 'POV');
    const localConversationSpy = jest.spyOn(global.Chat, 'handleLocalConversationEvent').mockImplementation(() => {});

    const orig$ = global.$;

    // Case 1: panel visible and matching entity -> addDialogMessage
    global.$ = (sel) => {
      if (sel === '#jrpgDialogPanel') return { is: (s) => s === ':visible' ? true : false };
      if (sel === '#dialogEntityName') return { data: (k) => k === 'entity-id' ? 'E1' : undefined };
      if (sel === '.tile[data-coords-id="E1"]' || sel === `.tile[data-coords-id="E1"]`) {
        return { length: 1, find: () => ({ length: 1, text: () => 'NPC-1' }) };
      }
      return orig$(sel);
    };
    await q.processEvent({ type: 'conversation', message: { entity_id: 'E1', message: 'Hello' } });
    expect(dialogSpy).toHaveBeenCalledWith('entity', 'Hello', 'entity', expect.objectContaining({
      audio_url: null,
      tts_emotion: 'calm',
      entity_id: 'E1',
    }));
    expect(bubbleSpy).not.toHaveBeenCalled();
    expect(triggerSpy).not.toHaveBeenCalled();

    // Case 2: not visible, directed to POV -> trigger opener
    dialogSpy.mockClear(); bubbleSpy.mockClear(); triggerSpy.mockClear();
    global.$ = (sel) => {
      if (sel === '#jrpgDialogPanel') return { is: () => false };
      if (sel === '#dialogEntityName') return { data: () => 'OTHER' };
      return orig$(sel);
    };
    await q.processEvent({ type: 'conversation', message: { entity_id: 'E2', message: 'Hey POV', targets: ['POV'] } });
    expect(triggerSpy).toHaveBeenCalledWith('E2', 'Hey POV', expect.any(Object));
    expect(dialogSpy).not.toHaveBeenCalled();

    // Case 3: default bubble
    dialogSpy.mockClear(); bubbleSpy.mockClear(); triggerSpy.mockClear();
    await q.processEvent({ type: 'conversation', message: { entity_id: 'E3', message: 'Bubble' } });
    expect(bubbleSpy).toHaveBeenCalledWith('E3', 'Bubble', expect.any(Object));

    // Case 4: visual-only placeholder updates local chat but does not show dialog or bubble
    dialogSpy.mockClear(); bubbleSpy.mockClear(); triggerSpy.mockClear(); localConversationSpy.mockClear();
    await q.processEvent({ type: 'conversation', message: { entity_id: 'E4', message: 'You can see them whispering, but cannot hear the words.', visual_only: true } });
    expect(localConversationSpy).toHaveBeenCalled();
    expect(dialogSpy).not.toHaveBeenCalled();
    expect(bubbleSpy).not.toHaveBeenCalled();
    expect(triggerSpy).not.toHaveBeenCalled();

    // Case 5: invalid payload -> warning only
    dialogSpy.mockClear(); bubbleSpy.mockClear(); triggerSpy.mockClear();
    const warnSpy = jest.spyOn(console, 'warn').mockImplementation(() => {});
    await q.processEvent({ type: 'conversation', message: { entity_id: '', message: '' } });
    expect(warnSpy).toHaveBeenCalled();
    expect(dialogSpy).not.toHaveBeenCalled();
    expect(bubbleSpy).not.toHaveBeenCalled();
    expect(triggerSpy).not.toHaveBeenCalled();
    warnSpy.mockRestore();

    // Case 6: duplicate reply_id (socket + HTTP fallback) renders once
    localConversationSpy.mockClear();
    const renderedReplyIds = new Set();
    global.Chat.shouldSkipConversationReply = (payload) => {
      const replyId = payload && payload.reply_id;
      return replyId ? renderedReplyIds.has(replyId) : false;
    };
    global.Chat.markConversationReplyRendered = (payload) => {
      const replyId = payload && payload.reply_id;
      if (replyId) {
        renderedReplyIds.add(replyId);
      }
    };
    const duplicatePayload = {
      entity_id: 'pip_barmaid',
      message: 'Well, aren\'t you a gentleman?',
      reply_id: 'reply-dup-test',
    };
    await q.processEvent({ type: 'conversation', message: duplicatePayload });
    await q.processEvent({ type: 'conversation', message: duplicatePayload });
    expect(localConversationSpy).toHaveBeenCalledTimes(1);

    // restore
    global.$ = orig$;
    dialogSpy.mockRestore();
    bubbleSpy.mockRestore();
    triggerSpy.mockRestore();
    povSpy.mockRestore();
    localConversationSpy.mockRestore();
  });

  test('tileCoordsFromClientPoint uses transformed tile bounds', () => {
    const orig$ = global.$;
    document.body.innerHTML = `
      <div class="tiles-container">
        <div class="tile" data-coords-x="5" data-coords-y="0"
             style="position:absolute;left:0;top:0;width:50px;height:50px;"></div>
        <div class="tile" data-coords-x="6" data-coords-y="0"
             style="position:absolute;left:50px;top:0;width:50px;height:50px;"></div>
      </div>
    `;
    const tiles = document.querySelectorAll('.tile');
    tiles[0].getBoundingClientRect = () => ({
      left: 0, top: 0, right: 50, bottom: 50, width: 50, height: 50,
    });
    tiles[1].getBoundingClientRect = () => ({
      left: 50, top: 0, right: 100, bottom: 50, width: 50, height: 50,
    });
    document.elementFromPoint = (x, y) => {
      if (x >= 50 && x < 100) return tiles[1];
      if (x >= 0 && x < 50) return tiles[0];
      return null;
    };

    global.$ = (arg) => {
      if (arg && arg.nodeType === 1) {
        const element = arg;
        const tileEl = element.classList && element.classList.contains('tile')
          ? element
          : (element.closest ? element.closest('.tile') : null);
        return {
          length: tileEl ? 1 : 0,
          closest: () => {
            if (!tileEl) {
              return { length: 0, attr: () => undefined };
            }
            return {
              length: 1,
              attr: (name) => tileEl.getAttribute(name),
            };
          },
          attr: (name) => (tileEl ? tileEl.getAttribute(name) : undefined),
        };
      }
      return orig$(arg);
    };

    const hit = global.tileCoordsFromClientPoint(75, 25);
    expect(hit).toEqual(expect.objectContaining({ x: 6, y: 0 }));

    global.$ = orig$;
  });
});

describe('DM Delete / Ctrl+Z (DmDeleteUndo)', () => {
  const $ = global.$;

  afterEach(() => {
    global.$ = $;
  });

  function setBodyRole(role, povUid = null) {
    global.$ = (sel) => {
      if (sel === 'body') {
        return {
          attr: (name) => {
            if (name === 'data-role') return role;
            if (name === 'data-pov-entity') return povUid;
            return null;
          },
          data: () => null,
        };
      }
      return $(sel);
    };
  }

  test('exposes the DmDeleteUndo surface', () => {
    expect(typeof Engine.DmDeleteUndo).toBe('object');
    expect(typeof Engine.DmDeleteUndo.pushUndo).toBe('function');
    expect(typeof Engine.DmDeleteUndo.hotkeyActive).toBe('function');
    expect(typeof Engine.DmDeleteUndo.focusedEntityUid).toBe('function');
    expect(typeof Engine.DmDeleteUndo.stack).toBe('function');
    expect(Engine.DmDeleteUndo.limit).toBe(20);
  });

  test('hotkeyActive requires the DM role and no typing target', () => {
    setBodyRole('dm');
    expect(Engine.DmDeleteUndo.hotkeyActive()).toBe(true);

    setBodyRole('player');
    expect(Engine.DmDeleteUndo.hotkeyActive()).toBe(false);

    setBodyRole(['player']);
    expect(Engine.DmDeleteUndo.hotkeyActive()).toBe(false);

    setBodyRole(['dm', 'player']);
    expect(Engine.DmDeleteUndo.hotkeyActive()).toBe(true);
  });

  test('focusedEntityUid prefers the action-bar entry over the POV entity', () => {
    setBodyRole('dm', 'pov-1');
    expect(Engine.DmDeleteUndo.focusedEntityUid()).toBe('pov-1');

    const bar = Engine.actionBarState;
    const savedVisible = bar.visible;
    const savedUid = bar.activeEntityUid;
    bar.visible = true;
    bar.activeEntityUid = 'npc-42';
    try {
      expect(Engine.DmDeleteUndo.focusedEntityUid()).toBe('npc-42');
    } finally {
      bar.visible = savedVisible;
      bar.activeEntityUid = savedUid;
    }
  });

  test('pushUndo caps the stack at the limit, newest first', () => {
    for (let i = 1; i <= 25; i++) {
      Engine.DmDeleteUndo.pushUndo({ entity_uid: `npc-${i}` });
    }
    const stack = Engine.DmDeleteUndo.stack();
    expect(stack).toHaveLength(20);
    // Oldest five entries were dropped.
    expect(stack[0].entity_uid).toBe('npc-6');
    expect(stack[stack.length - 1].entity_uid).toBe('npc-25');
    // Pushing junk is ignored.
    Engine.DmDeleteUndo.pushUndo(null);
    Engine.DmDeleteUndo.pushUndo({});
    expect(Engine.DmDeleteUndo.stack()).toHaveLength(20);
  });
});

describe('ajaxPost error propagation', () => {
  // Regression: the Instruct modal used to freeze at "Starting..." because
  // non-2xx responses (409 off-turn, 503 no decision model) never reached
  // the caller's handler. ajaxPost must forward the server's JSON error body
  // to an optional onError callback.
  function captureAjax() {
    let captured = null;
    global.$.ajax = (opts) => { captured = opts; };
    return () => captured;
  }

  test('onError receives the parsed JSON error body on 4xx/5xx', () => {
    const getOpts = captureAjax();
    let ok = null, err = null;
    Engine.ajaxPost('/instruction', { id: 'x', instruction: 'Kill the Goblin' },
      (d) => { ok = d; }, true, (d) => { err = d; });
    const opts = getOpts();
    expect(typeof opts.error).toBe('function');
    opts.error(
      { responseJSON: { status: 'error', message: "It is not this character's turn." } },
      'error', 'Conflict'
    );
    expect(ok).toBeNull();
    expect(err).toEqual({ status: 'error', message: "It is not this character's turn." });
  });

  test('onError falls back to a synthetic error body for non-JSON responses', () => {
    const getOpts = captureAjax();
    let err = null;
    Engine.ajaxPost('/instruction/step', {}, () => {}, true, (d) => { err = d; });
    getOpts().error({ responseJSON: undefined }, 'timeout', '');
    expect(err.status).toBe('error');
    expect(err.message).toBe('timeout');
  });

  test('onSuccess still fires on 2xx and onError is not called', () => {
    const getOpts = captureAjax();
    let ok = null, err = null;
    Engine.ajaxPost('/instruction/step', {}, (d) => { ok = d; }, true, (d) => { err = d; });
    getOpts().success({ status: 'step', steps: 1 });
    expect(ok).toEqual({ status: 'step', steps: 1 });
    expect(err).toBeNull();
  });
});

describe('duplicate /action POST guard', () => {
  function captureAjaxCalls() {
    const calls = [];
    global.$.ajax = (opts) => { calls.push(opts); };
    return calls;
  }

  afterEach(() => {
    // Restore the base stub for later suites.
    global.$.ajax = undefined;
  });

  test('same action payload is dropped while one is in flight', () => {
    const calls = captureAjaxCalls();
    const payload = { id: 'npc-1', action: 'AttackAction', opts: { target: 'pc-1' } };
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(true);
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(false);
    expect(calls).toHaveLength(1);
    // After the response, a distinct action still dispatches.
    calls[0].success({ status: 'ok' });
    const other = { id: 'npc-1', action: 'AttackAction', opts: { target: 'pc-2' } };
    expect(Engine.ajaxPost('/action', other, () => {}, true)).toBe(true);
    expect(calls).toHaveLength(2);
    calls[1].success({ status: 'ok' });
  });

  test('identical payload is suppressed briefly after completion too', () => {
    const calls = captureAjaxCalls();
    const payload = { id: 'npc-2', action: 'SpellAction', opts: { spell: 'fire_bolt' } };
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(true);
    calls[0].success({ status: 'ok' });
    // Double-click landing just after the first response is still deduped.
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(false);
    expect(calls).toHaveLength(1);
  });

  test('failed action POST releases the guard', () => {
    const calls = captureAjaxCalls();
    const payload = { id: 'npc-3', action: 'AttackAction', opts: {} };
    expect(Engine.ajaxPost('/action', payload, () => {}, true, () => {})).toBe(true);
    calls[0].error({ responseJSON: { status: 'error', message: 'no' } }, 'error', 'Conflict');
    // An identical retry after a rejection is blocked only inside the short
    // rapid-repeat window; in-flight is released either way (checked via the
    // duplicateRapid branch keeping total calls at 1 here).
    expect(Engine.ajaxPost('/action', payload, () => {}, true, () => {})).toBe(false);
    expect(calls).toHaveLength(1);
    calls[0].error({ responseJSON: null }, 'error', '');
  });

  test('non-/action POSTs are not deduplicated', () => {
    const calls = captureAjaxCalls();
    const payload = { entity_uid: 'npc-4' };
    expect(Engine.ajaxPost('/delete_entity', payload, () => {}, true)).toBe(true);
    expect(Engine.ajaxPost('/delete_entity', payload, () => {}, true)).toBe(true);
    expect(calls).toHaveLength(2);
    calls.forEach((c) => c.success({ status: 'ok' }));
  });

  test('the existing MoveAction guard still applies', () => {
    const calls = captureAjaxCalls();
    const payload = { id: 'pc-9', action: 'MoveAction', path: [[1, 1], [2, 2]] };
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(true);
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(false);
    expect(calls).toHaveLength(1);
    calls[0].success({ status: 'ok' });
  });
});

describe('N20Busy server-busy badge', () => {
  test('in-flight POSTs are counted and cleared on success/error', () => {
    let opts = null;
    global.$.ajax = (o) => { opts = o; };
    const busy = Engine.N20Busy;
    const before = busy.local;

    Engine.ajaxPost('/action', { id: 'a', action: 'X' }, () => {}, true);
    expect(busy.local).toBe(before + 1);
    expect(busy.isBusy()).toBe(true);
    opts.success({ status: 'ok' });
    expect(busy.local).toBe(before);

    Engine.ajaxPost('/action', { id: 'b', action: 'Y' }, () => {}, true, () => {});
    expect(busy.local).toBe(before + 1);
    opts.error({ responseJSON: null }, 'timeout', '');
    expect(busy.local).toBe(before);
  });

  test('suppressed duplicate POSTs never count as busy', () => {
    global.$.ajax = () => {};
    const busy = Engine.N20Busy;
    const before = busy.local;
    const payload = { id: 'npc-50', action: 'AttackAction', opts: { t: 1 } };
    Engine.ajaxPost('/action', payload, () => {}, true);
    const callsBefore = busy.local;
    expect(Engine.ajaxPost('/action', payload, () => {}, true)).toBe(false);
    expect(busy.local).toBe(callsBefore);
    // release for later suites
    busy.local = before;
  });

  test('server busy flag toggles independently of local requests', () => {
    const busy = Engine.N20Busy;
    busy.setServerBusy(true, 'Combat is resolving\u2026');
    expect(busy.isBusy()).toBe(true);
    busy.setServerBusy(false, '');
    expect(busy.isBusy()).toBe(busy.local > 0);
  });
});

describe('postWithBusyButton', () => {
  function fakeButton() {
    const state = { disabled: false };
    const $btn = {
      length: 1,
      prop: (name, val) => {
        if (name !== 'disabled') return $btn;
        if (val === undefined) return state.disabled;
        state.disabled = val;
        return $btn;
      },
      addClass: () => $btn,
      removeClass: () => $btn,
    };
    return { $btn, state };
  }

  test('disables the button while pending and restores on completion', () => {
    let opts = null;
    global.$.ajax = (o) => { opts = o; };
    const { $btn, state } = fakeButton();
    let ok = null;
    const sent = Engine.postWithBusyButton($btn, '/stop', {}, (d) => { ok = d; }, false, () => {});
    expect(sent).toBe(true);
    expect(state.disabled).toBe(true);
    opts.success({ status: 'ok' });
    expect(ok).toEqual({ status: 'ok' });
    expect(state.disabled).toBe(false);
  });

  test('clicks on an already-pending button are ignored', () => {
    let count = 0;
    global.$.ajax = () => { count += 1; };
    const { $btn } = fakeButton();
    expect(Engine.postWithBusyButton($btn, '/stop', {}, () => {}, false)).toBe(true);
    expect(Engine.postWithBusyButton($btn, '/stop', {}, () => {}, false)).toBe(false);
    expect(count).toBe(1);
  });
});

describe('DM delete / undo single-flight guard', () => {
  test('rapid Ctrl+Z does not fire overlapping undo POSTs', () => {
    const calls = [];
    global.$.ajax = (o) => { calls.push(o); };
    Engine.DmDeleteUndo.pushUndo({ entity_uid: 'npc-77' });
    Engine.DmDeleteUndo.undo();
    expect(calls).toHaveLength(1);
    expect(Engine.DmDeleteUndo.inFlight()).toBe(true);
    Engine.DmDeleteUndo.undo(); // suppressed while the first is in flight
    expect(calls).toHaveLength(1);
    calls[0].error({ responseJSON: null }, 'timeout', '');
    expect(Engine.DmDeleteUndo.inFlight()).toBe(false);
    // And a queued undo can now proceed.
    Engine.DmDeleteUndo.undo();
    expect(calls).toHaveLength(2);
    calls[1].error({ responseJSON: null }, 'timeout', '');
  });
});

describe('POV switch feedback', () => {
  test('switchPOV marks the view updating until the tile refresh completes', async () => {
    const orig$ajax = global.$.ajax;
    const origUtils = global.Utils;

    let tileRefreshCb = null;
    global.Utils = {
      ...origUtils,
      closeAllInteractiveElements: () => {},
      updateMapDisplay: () => {},
      refreshTileSet: (isSetup, pov, x, y, uid, cb) => { tileRefreshCb = cb; },
    };
    global.$.ajax = (opts) => {
      if (opts.url === '/switch_pov' && typeof opts.success === 'function') {
        opts.success({ name: 'start' });
      }
    };

    document.body.classList.remove('pov-switching');
    try {
      Engine.switchPOV('pov-uid-1', null);

      // The tile refresh kicked off; the view is still applying.
      expect(tileRefreshCb).not.toBeNull();
      // Past the 150 ms flicker window: the updating-view chip is on.
      await new Promise((r) => setTimeout(r, 220));
      expect(document.body.classList.contains('pov-switching')).toBe(true);

      // Applying the new tiles clears the indicator.
      try { if (tileRefreshCb) tileRefreshCb(); } catch (e) { /* canvas helpers absent */ }
      expect(document.body.classList.contains('pov-switching')).toBe(false);
    } finally {
      global.$.ajax = orig$ajax;
      global.Utils = origUtils;
      document.body.classList.remove('pov-switching');
    }
  });
});

describe('End Turn blocked feedback', () => {
  // ajaxPost hands onError the parsed JSON body first and the raw jqXHR
  // third; reportEndTurnBlocked must read both correctly. A 409 must also
  // re-fetch GET /reaction so a missed reaction modal reopens (otherwise
  // combat waits on an input nobody was shown).
  function stubEndTurn(status, message) {
    const orig$ajax = global.$.ajax;
    const origUtils = global.Utils;
    const state = { toasts: [], gets: [] };
    global.Utils = {
      ...origUtils,
      showToast: (m) => { state.toasts.push(m); },
      ajaxGet: (url, data, cb) => { state.gets.push(url); if (cb) cb(''); },
    };
    global.$.ajax = (o) => {
      if (o.url === '/end_turn' && typeof o.error === 'function') {
        o.error(
          { status, responseJSON: { status: 'error', message } },
          'error',
          ''
        );
      }
    };
    return { state, restore: () => { global.$.ajax = orig$ajax; global.Utils = origUtils; } };
  }

  test('a 409 end_turn toast reports the reason and re-opens the reaction prompt', () => {
    const { state, restore } = stubEndTurn(409, 'Waiting for a reaction.');
    try {
      Engine.requestEndTurn(null);
      expect(state.toasts).toEqual(['Waiting for a reaction.']);
      expect(state.gets).toContain('/reaction');
    } finally {
      restore();
    }
  });

  test('a 403 end_turn toast reports the reason without a reaction re-fetch', () => {
    const { state, restore } = stubEndTurn(403, "It is Rumblebelly's turn.");
    try {
      Engine.requestEndTurn(null);
      expect(state.toasts).toEqual(["It is Rumblebelly's turn."]);
      expect(state.gets).not.toContain('/reaction');
    } finally {
      restore();
    }
  });

  test('repeat clicks while one end_turn is in flight are not double-posted', () => {
    const orig$ajax = global.$.ajax;
    let posts = 0;
    global.$.ajax = (o) => { if (o.url === '/end_turn') posts += 1; }; // never resolves
    try {
      Engine.requestEndTurn(null);
      Engine.requestEndTurn(null);
      expect(posts).toBe(1);
    } finally {
      global.$.ajax = orig$ajax;
    }
  });
});

describe('multi-occupant action bar entity tabs', () => {
  const Tabs = new vm.Script(`({
    buildCenterActionEntityTabs,
    renderCenteredActionBarSections,
    activateCenterActionEntry,
    cycleCenterActionEntityTab,
    closeCenterActionBar
  })`).runInContext(context);

  test('buildCenterActionEntityTabs emits one tab per entity (2+), none for single', () => {
    expect(Tabs.buildCenterActionEntityTabs([])).toBe('');
    expect(Tabs.buildCenterActionEntityTabs([{ id: 'a', label: 'Solo', type: 'creature' }])).toBe('');

    const html = Tabs.buildCenterActionEntityTabs([
      { id: 'pc-1', label: 'Zavra', type: 'creature', thumb: '/static/assets/zavra.png' },
      { id: 'obj-2', label: 'Chalk "Wall"', type: 'object' },
    ]);
    expect(html).toContain('center-action-entity-tabs');
    expect(html).toContain('role="tablist"');
    const tabCount = (html.match(/class="center-action-entity-tab[" ]/g) || []).length;
    expect(tabCount).toBe(2);
    expect(html).toContain('data-entity-uid="pc-1"');
    expect(html).toContain('Zavra');
    expect(html).toContain('Chalk &quot;Wall&quot;');
    expect(html).toContain('is-active');
    // Token thumbnail only for occupants that have an image.
    expect(html).toContain('<img class="center-action-entity-tab-thumb" src="/static/assets/zavra.png"');
    expect((html.match(/center-action-entity-tab-thumb/g) || []).length).toBe(1);
  });

  test('renderCenteredActionBarSections uses tabs and activates only the first entry', () => {
    const $jq = require('jquery');
    const orig$ = global.$;
    global.$ = $jq;
    try {
      document.body.innerHTML = `
        <div id="centerActionBar">
          <div id="centerActionBarTitle"></div>
          <div id="centerActionBarSubtitle"></div>
          <div id="centerActionBarContent"></div>
        </div>`;

      const html = '<div class="action-bar-tabs-main"><button class="action-button">Attack</button></div>';
      Tabs.renderCenteredActionBarSections([
        { entry: { id: 'pc-1', label: 'Zavra', type: 'creature', thumb: '/static/assets/zavra.png' }, html },
        { entry: { id: 'obj-2', label: 'Chest', type: 'object' }, html },
      ], 3, 4);

      const $content = $jq('#centerActionBarContent');
      expect($content.find('.center-action-entity-tab').length).toBe(2);
      expect($content.find('.center-action-entity-tab-thumb').length).toBe(1);
      expect($content.find('.popover-actions-stack').hasClass('is-tabbed')).toBe(true);

      const $entries = $content.find('.center-action-entry');
      expect($entries.length).toBe(2);
      expect($entries.first().hasClass('is-active')).toBe(true);
      expect($entries.last().hasClass('is-active')).toBe(false);

      // Switching entries syncs the tab strip.
      Tabs.activateCenterActionEntry($entries.last());
      expect($content.find('.center-action-entity-tab').last().hasClass('is-active')).toBe(true);
      expect($content.find('.center-action-entity-tab').last().attr('aria-selected')).toBe('true');

      // Alt+Right style cycling wraps back to the first entity.
      expect(Tabs.cycleCenterActionEntityTab(1)).toBe(true);
      expect($entries.first().hasClass('is-active')).toBe(true);

      Tabs.closeCenterActionBar();
    } finally {
      global.$ = orig$;
      document.body.innerHTML = '';
    }
  });

  test('single-occupant tiles keep the plain action bar (no tabs)', () => {
    const $jq = require('jquery');
    const orig$ = global.$;
    global.$ = $jq;
    try {
      document.body.innerHTML = `
        <div id="centerActionBar">
          <div id="centerActionBarTitle"></div>
          <div id="centerActionBarSubtitle"></div>
          <div id="centerActionBarContent"></div>
        </div>`;

      Tabs.renderCenteredActionBarSections([
        {
          entry: { id: 'pc-1', label: 'Zavra', type: 'creature' },
          html: '<div class="action-bar-tabs-main"><button class="action-button">Attack</button></div>',
        },
      ], 3, 4);

      const $content = $jq('#centerActionBarContent');
      expect($content.find('.center-action-entity-tab').length).toBe(0);
      expect($content.find('.popover-actions-stack').hasClass('is-tabbed')).toBe(false);
      expect(Tabs.cycleCenterActionEntityTab(1)).toBe(false);

      Tabs.closeCenterActionBar();
    } finally {
      global.$ = orig$;
      document.body.innerHTML = '';
    }
  });
});

describe('reaction prompt queue (multiple simultaneous prompts)', () => {
  const RQ = new vm.Script(`({ ReactionQueue })`).runInContext(context);
  const queue = RQ.ReactionQueue;

  function resetQueue() {
    queue._open = false;
    queue._running = false;
    queue._rerun = false;
    queue._hideInFlight = false;
  }

  function stubNetwork({ reactionHtml = '', stepHtml = '', async = false } = {}) {
    const calls = { gets: [], htmlSet: null, modalCmds: [], pending: [] };
    const orig$ = global.$;
    const origUtils = global.Utils;
    global.$ = (sel) => {
      if (sel === '#reaction-modal .reaction-content') {
        return { html: (v) => { calls.htmlSet = v; return this; } };
      }
      if (sel === '#reaction-modal') {
        return { modal: (cmd) => { calls.modalCmds.push(cmd); return this; } };
      }
      return orig$(sel);
    };
    global.Utils = {
      ajaxGet: (url, data, onSuccess, onError) => {
        calls.gets.push(url);
        if (async) {
          calls.pending.push({ url, onSuccess });
          return;
        }
        onSuccess(url === '/reaction' ? reactionHtml : stepHtml);
      },
    };
    return {
      calls,
      restore: () => {
        global.$ = orig$;
        global.Utils = origUtils;
      },
    };
  }

  test('first pending async prompt opens the modal', () => {
    resetQueue();
    const stub = stubNetwork({ reactionHtml: '<div>Counterspell?</div>' });
    try {
      queue.refresh();
      expect(stub.calls.htmlSet).toContain('Counterspell');
      expect(stub.calls.gets).toEqual(['/reaction']);
      expect(stub.calls.modalCmds).toEqual(['show']);
    } finally {
      stub.restore();
    }
  });

  test('the next queued prompt swaps content in place: no hide, no second show (stale-backdrop fix)', () => {
    resetQueue();
    let stub = stubNetwork({ reactionHtml: '<div>Prompt A: guard one OA</div>' });
    try {
      queue.refresh();
    } finally {
      stub.restore();
    }
    stub = stubNetwork({ reactionHtml: '<div>Prompt B: guard two OA</div>' });
    try {
      queue.refresh();
      expect(stub.calls.htmlSet).toContain('guard two');
      // The modal was never hidden between prompts: exactly one 'show'.
      expect(stub.calls.modalCmds).toEqual([]);
      expect(queue._open).toBe(true);
    } finally {
      stub.restore();
    }
  });

  test('falls through to the passive step window when no async prompt is pending', () => {
    resetQueue();
    const stub = stubNetwork({
      reactionHtml: '',
      stepHtml: '<div class="reaction-step-prompt" data-uid="pc-1">Step?</div>',
    });
    try {
      queue.refresh();
      expect(stub.calls.gets).toEqual(['/reaction', '/reaction_step']);
      expect(stub.calls.htmlSet).toContain('reaction-step-prompt');
      expect(stub.calls.modalCmds).toEqual(['show']);
    } finally {
      stub.restore();
    }
  });

  test('a failed step-window fetch (no route / hiccup) still closes an unanswerable modal', () => {
    resetQueue();
    queue._open = true;
    const orig$ = global.$;
    const origUtils = global.Utils;
    const calls = { modalCmds: [] };
    global.$ = (sel) => {
      if (sel === '#reaction-modal .reaction-content') return { html: () => {} };
      if (sel === '#reaction-modal') return { modal: (cmd) => { calls.modalCmds.push(cmd); } };
      return orig$(sel);
    };
    global.Utils = {
      ajaxGet: (url, data, onSuccess, onError) => {
        if (url === '/reaction') onSuccess('');
        else if (onError) onError(); // 404: no /reaction_step route on this server
      },
    };
    try {
      queue.refresh();
      expect(calls.modalCmds).toEqual(['hide']);
      expect(queue._open).toBe(false);
    } finally {
      global.$ = orig$;
      global.Utils = origUtils;
    }
  });

  test('closes the modal and sweeps a stale backdrop when nothing is pending', async () => {
    resetQueue();
    queue._open = true; // modal is currently up
    document.body.innerHTML = '<div class="modal-backdrop"></div>';
    document.body.classList.add('modal-open');
    const stub = stubNetwork({ reactionHtml: '', stepHtml: '' });
    try {
      queue.refresh();
      expect(stub.calls.modalCmds).toEqual(['hide']);
      // The backdrop sweep runs after the hide transition (400ms).
      await new Promise((resolve) => setTimeout(resolve, 450));
      expect(document.querySelectorAll('.modal-backdrop').length).toBe(0);
      expect(document.body.classList.contains('modal-open')).toBe(false);
      expect(queue._open).toBe(false);
    } finally {
      stub.restore();
      document.body.innerHTML = '';
      document.body.classList.remove('modal-open');
    }
  });

  test('concurrent triggers coalesce: one chain at a time, then a rerun lands the newest prompt', () => {
    resetQueue();
    const stub = stubNetwork({ async: true });
    try {
      queue.refresh();
      queue.refresh();
      queue.refresh();
      // Three events, one in-flight chain.
      expect(stub.calls.gets).toEqual(['/reaction']);
      stub.calls.pending[0].onSuccess('<div>Prompt one</div>');
      // The coalesced reruns started new chains synchronously.
      expect(stub.calls.gets.length).toBeGreaterThanOrEqual(2);
      stub.calls.pending[stub.calls.pending.length - 1].onSuccess('<div>Prompt two</div>');
      expect(stub.calls.htmlSet).toContain('Prompt two');
      expect(queue._running).toBe(false);
    } finally {
      stub.restore();
    }
  });

  test('show is deferred while a hide transition is in flight (no show mid-hide)', async () => {
    resetQueue();
    queue._open = true;
    const first = stubNetwork({ reactionHtml: '', stepHtml: '' });
    try {
      queue.refresh(); // closes
      expect(queue._hideInFlight).toBe(true);
    } finally {
      first.restore();
    }
    resetQueueForDeferredShow();
    const next = stubNetwork({ reactionHtml: '<div>Next prompt</div>' });
    try {
      queue.refresh();
      // Not shown yet: the hide transition owns the modal for now.
      expect(next.calls.modalCmds).toEqual([]);
      // The hide transition guard lifts at ~400ms; the retry opens then.
      await new Promise((resolve) => setTimeout(resolve, 500));
      expect(next.calls.modalCmds).toEqual(['show']);
      expect(next.calls.htmlSet).toContain('Next prompt');
    } finally {
      next.restore();
    }
  });

  function resetQueueForDeferredShow() {
    // _hideInFlight must stay true across the deferral test; the other
    // flags are cleared.
    queue._open = false;
    queue._running = false;
    queue._rerun = false;
  }
});

describe('budget-aware movement path previews', () => {
  test('joins a new A* segment without duplicating its pivot', () => {
    expect(Engine.joinMovementPathSegment([], [[0, 0], [1, 0]])).toEqual([[0, 0], [1, 0]]);
    expect(Engine.joinMovementPathSegment(
      [[0, 0], [1, 0], [2, 0]],
      [[2, 0], [3, 0]],
    )).toEqual([[0, 0], [1, 0], [2, 0], [3, 0]]);
    // A loop is a real route, not a duplicate to normalize away.
    expect(Engine.joinMovementPathSegment(
      [[0, 0], [1, 0], [0, 0]],
      [[0, 0], [1, 0]],
    )).toEqual([[0, 0], [1, 0], [0, 0], [1, 0]]);
  });

  test('forwards full-route and stack-base colors to the canvas renderer', () => {
    const options = Engine.movementPathDrawOptions({
      path_colors: ['normal', 'dash', 'unreachable'],
      base_path_colors: ['dash', 'unreachable'],
      base_terrain_info: [{ x: 1, y: 0, difficult: true }],
      stack_descent: { base_path: [[0, 0], [1, 0], [2, 0]], label: 'Descend' },
    });
    expect(options.pathColors).toEqual(['normal', 'dash', 'unreachable']);
    expect(options.basePathColors).toEqual(['dash', 'unreachable']);
    expect(options.baseTerrainInfo).toHaveLength(1);
    expect(options.basePath).toHaveLength(3);
  });

  test('blocks yellow, red, missing, and wrong-destination submissions', () => {
    Engine.setMovementPathTestState({
      currentPosition: { x: 2, y: 0, reachable: false, can_move: true },
      movePath: [[0, 0], [1, 0], [2, 0]],
    });
    expect(Engine.movementPathSubmissionBlocked(2, 0)).toBe(true);

    Engine.setMovementPathTestState({
      currentPosition: { x: 2, y: 0, reachable: true, can_move: true },
      movePath: [[0, 0], [1, 0], [2, 0]],
    });
    expect(Engine.movementPathSubmissionBlocked(2, 0)).toBe(false);
    expect(Engine.movementPathSubmissionBlocked(3, 0)).toBe(true);

    Engine.setMovementPathTestState({ currentPosition: null, movePath: [] });
    expect(Engine.movementPathSubmissionBlocked(2, 0)).toBe(true);

    Engine.setMovementPathTestState({
      currentPosition: { x: 2, y: 0, reachable: true, can_move: true },
      movePath: [[0, 0], [1, 0]],
    });
    expect(Engine.movementPathSubmissionBlocked()).toBe(true);
  });

  test('validates a stack descent against its base-path destination', () => {
    Engine.setMovementPathTestState({
      currentPosition: {
        x: 4,
        y: 2,
        reachable: true,
        can_move: true,
        stackDescent: { base_path: [[0, 0], [1, 0], [4, 2]] },
      },
      movePath: [[0, 0], [1, 0]],
    });
    expect(Engine.movementPathSubmissionBlocked(4, 2)).toBe(false);
    expect(Engine.movementPathSubmissionBlocked(3, 2)).toBe(true);
  });

  test('uses the response grid size for cost labels and legacy fallback', () => {
    expect(Engine.movementCostFeet({ feet_per_grid: 10 }, 2)).toBe(20);
    expect(Engine.movementCostFeet({}, 2)).toBe(10);
  });
});
