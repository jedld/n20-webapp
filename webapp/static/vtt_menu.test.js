/**
 * Collapsible VTT hamburger menu groupings (vtt_menu.js).
 */

const path = require('path');

const VttMenuSections = require(path.join(__dirname, 'vtt_menu.js'));

function sectionHtml(id, label) {
  return `
    <div class="vtt-menu-section is-collapsed" data-menu-section="${id}">
      <h2 class="vtt-menu-section-heading">
        <button type="button" class="vtt-menu-section-toggle" aria-expanded="false" aria-controls="vtt-menu-section-${id}">
          <span class="glyphicon glyphicon-chevron-right vtt-menu-section-chevron" aria-hidden="true"></span>
          <span class="vtt-menu-section-label">${label}</span>
        </button>
      </h2>
      <ul id="vtt-menu-section-${id}" hidden>
        <li><button type="button" class="vtt-menu-item">${label} item</button></li>
      </ul>
    </div>
  `;
}

function buildMenu() {
  document.body.innerHTML = `
    <nav id="menu" class="vtt-menu">
      ${sectionHtml('table', 'Table')}
      ${sectionHtml('spawn', 'Spawn')}
      ${sectionHtml('authoring', 'Authoring')}
    </nav>
  `;
}

function section(id) {
  return document.querySelector(`[data-menu-section="${id}"]`);
}

function toggle(id) {
  return section(id).querySelector('.vtt-menu-section-toggle');
}

function list(id) {
  return document.getElementById(`vtt-menu-section-${id}`);
}

describe('VttMenuSections', () => {
  beforeEach(() => {
    sessionStorage.clear();
    buildMenu();
    VttMenuSections.init();
  });

  test('groups start collapsed when no session state is stored', () => {
    ['table', 'spawn', 'authoring'].forEach((id) => {
      expect(section(id).classList.contains('is-collapsed')).toBe(true);
      expect(toggle(id).getAttribute('aria-expanded')).toBe('false');
      expect(list(id).hasAttribute('hidden')).toBe(true);
    });
  });

  test('clicking a grouping expands it and leaves the others collapsed', () => {
    toggle('table').click();
    expect(toggle('table').getAttribute('aria-expanded')).toBe('true');
    expect(section('table').classList.contains('is-collapsed')).toBe(false);
    expect(list('table').hasAttribute('hidden')).toBe(false);
    expect(toggle('spawn').getAttribute('aria-expanded')).toBe('false');
    expect(list('spawn').hasAttribute('hidden')).toBe(true);
  });

  test('a second click collapses the grouping again', () => {
    toggle('authoring').click();
    toggle('authoring').click();
    expect(toggle('authoring').getAttribute('aria-expanded')).toBe('false');
    expect(list('authoring').hasAttribute('hidden')).toBe(true);
  });

  test('expanded state is written to sessionStorage and restored on re-init', () => {
    toggle('spawn').click();
    toggle('table').click();
    const stored = JSON.parse(sessionStorage.getItem(VttMenuSections.STORAGE_KEY));
    expect(stored.spawn).toBe(true);
    expect(stored.table).toBe(true);
    expect(stored.authoring).toBe(false);

    buildMenu();
    VttMenuSections.init();
    expect(toggle('spawn').getAttribute('aria-expanded')).toBe('true');
    expect(list('spawn').hasAttribute('hidden')).toBe(false);
    expect(toggle('table').getAttribute('aria-expanded')).toBe('true');
    expect(toggle('authoring').getAttribute('aria-expanded')).toBe('false');
    expect(list('authoring').hasAttribute('hidden')).toBe(true);
  });

  test('chevron swaps between collapsed and expanded glyphs', () => {
    const chevron = section('table').querySelector('.vtt-menu-section-chevron');
    expect(chevron.classList.contains('glyphicon-chevron-right')).toBe(true);
    toggle('table').click();
    expect(chevron.classList.contains('glyphicon-chevron-down')).toBe(true);
    expect(chevron.classList.contains('glyphicon-chevron-right')).toBe(false);
  });
});
