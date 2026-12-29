/**
 * Unit tests for the shared combat-log renderer (log_render.js).
 *
 * @jest-environment jsdom
 */

const $ = require('jquery');
global.$ = global.jQuery = $;

const N20LogRender = require('./log_render.js');

describe('N20LogRender', () => {
  beforeEach(() => {
    document.body.innerHTML = '<div id="console" class="console"></div>';
    // Drop delegated listeners from the previous test before the module
    // re-installs them (document survives across tests in this env).
    $(document).off();
    N20LogRender._resetColorCache();
    N20LogRender._resetListeners();
  });

  test('entryHtml renders a timestamp chip and trusted server html', () => {
    const html = N20LogRender.entryHtml({
      timestamp: '2026:05:01.14:03:05',
      html: '<span class="log-ent" data-uid="g1">Goblin</span> died.',
    });
    expect(html).toContain('<span class="log-time">14:03:05</span>');
    expect(html).toContain('<span class="log-ent" data-uid="g1">Goblin</span>');
  });

  test('entryHtml escapes legacy plain messages', () => {
    const html = N20LogRender.entryHtml({ message: 'a <b>risky</b> message' });
    expect(html).toContain('&lt;b&gt;risky&lt;/b&gt;');
    expect(html).not.toContain('<b>risky');
  });

  test('lineClasses adds path + line_class hooks', () => {
    expect(N20LogRender.lineClasses({ line_class: 'log-crit-hit' }))
      .toContain('log-crit-hit');
    expect(N20LogRender.lineClasses({ rich: { path: { squares: [[1, 2]] } } }))
      .toContain('log-has-path');
    expect(N20LogRender.lineClasses({ rich: { path: { squares: [] } } }))
      .not.toContain('log-has-path');
  });

  test('entityColor is stable per uid and varies across uids', () => {
    expect(N20LogRender.entityColor('bob')).toBe(N20LogRender.entityColor('bob'));
    const colors = new Set();
    for (let i = 0; i < 8; i++) colors.add(N20LogRender.entityColor('uid-' + i));
    expect(colors.size).toBeGreaterThan(1);
  });

  test('appendEntry renders a rich line, colors entities, and marks the path', () => {
    N20LogRender.appendEntry('#console', {
      message: '2026:05:01.14:03:05: Goblin moved',
      html: '<span class="log-ent" data-uid="g1">Goblin</span> moved',
      timestamp: '2026:05:01.14:03:05',
      line_class: 'log-move',
      rich: { kind: 'move', path: { squares: [[1, 2], [2, 2]], feet: 10 } },
    });
    const $p = $('#console p');
    expect($p.length).toBe(1);
    expect($p.hasClass('log-line')).toBe(true);
    expect($p.hasClass('log-move')).toBe(true);
    expect($p.attr('data-log-path')).toBe('[[1,2],[2,2]]');
    expect($p.find('.log-ent').css('color')).not.toBe('');
  });

  test('appendEntry falls back to escaped message when no html', () => {
    N20LogRender.appendEntry('#console', { message: 'plain <i>text</i>' });
    expect($('#console p').text()).toContain('plain <i>text</i>');
  });

  test('roll tooltip content is built from the data-roll JSON', () => {
    N20LogRender.appendEntry('#console', {
      html: '<span class="log-roll" data-roll=\'{"expr":"d20(15) + 5","total":20,"dc":17,"outcome":"hit","crit":true}\'>d20(15) + 5 = 20</span>',
    });
    const el = document.querySelector('.log-roll');
    $(el).trigger('mouseover', { clientX: 10, clientY: 10 });
    const tip = document.querySelector('#log-tooltip');
    expect(tip).not.toBeNull();
    expect(tip.style.display).not.toBe('none');
    expect(el.textContent).toBe('20');
    expect(tip.textContent).toContain('d20(15) + 5 = 20');
    expect(tip.textContent).toContain('17');
    expect(tip.textContent).toContain('Critical');
    $(el).trigger('mouseout');
    expect(tip.style.display).toBe('none');
  });

  test('appendEntry compacts a legacy roll span and drops a duplicate damage total', () => {
    N20LogRender.appendEntry('#console', {
      html: 'Goblin took <span class="log-roll" data-roll=\'{"expr":"2d8(3,5) + 3","total":11,"kind":"damage"}\'>2d8(3,5) + 3</span> = 11 slashing damage.',
    });
    const el = document.querySelector('.log-roll');
    expect(el.textContent).toBe('11');
    expect($('#console p').text()).toContain('Goblin took 11 slashing damage.');
    expect($('#console p').text()).not.toContain('= 11');
  });

  test('enhance compacts server-rendered history rolls to the total', () => {
    $('#console').html(
      '<p class="log-line"><span class="log-body">hits with attack roll ' +
      '<span class="log-roll" data-roll=\'{"expr":"d20(15* | 18) + 10","total":25,"kind":"attack"}\'>' +
      'd20(15* | 18) + 10 = 25</span>.</span></p>'
    );
    N20LogRender.enhance('#console');
    const el = document.querySelector('.log-roll');
    expect(el.textContent).toBe('25');
    $(el).trigger('mouseover', { clientX: 10, clientY: 10 });
    expect(document.querySelector('#log-tooltip').textContent)
      .toContain('d20(15* | 18) + 10 = 25');
  });

  test('spell tooltip shows the description', () => {
    N20LogRender.appendEntry('#console', {
      html: '<span class="log-spell" data-desc="8d6 fire damage">Fireball</span>',
    });
    const el = document.querySelector('.log-spell');
    $(el).trigger('mouseover', { clientX: 10, clientY: 10 });
    const tip = document.querySelector('#log-tooltip');
    expect(tip.textContent).toContain('Fireball');
    expect(tip.textContent).toContain('8d6 fire damage');
  });

  test('hovering a path line calls window.N20LogHighlight', () => {
    const highlighted = [];
    window.N20LogHighlight = {
      highlight: (squares) => highlighted.push(['on', squares]),
      clear: () => highlighted.push(['off']),
    };
    N20LogRender.appendEntry('#console', {
      html: 'Goblin moved',
      rich: { kind: 'move', path: { squares: [[3, 4]] } },
    });
    const el = document.querySelector('[data-log-path]');
    // jQuery delegates mouseenter/mouseleave as filtered mouseover/mouseout.
    el.dispatchEvent(new MouseEvent('mouseover', { bubbles: true, relatedTarget: document.body }));
    expect(highlighted).toEqual([['on', [[3, 4]]]]);
    el.dispatchEvent(new MouseEvent('mouseout', { bubbles: true, relatedTarget: document.body }));
    expect(highlighted[1]).toEqual(['off']);
    delete window.N20LogHighlight;
  });
});
