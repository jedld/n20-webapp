/**
 * Collapsible hamburger-menu groupings (Combat, Table, Spawn, Authoring, …).
 *
 * Sections start collapsed so the open menu stays short. Expand/collapse
 * state is stored in sessionStorage and restored for the rest of the tab
 * session (reopening the hamburger, map reloads, and page refreshes).
 *
 * UMD: `window.VttMenuSections` in the browser, `require()` in jest tests.
 */
(function (root, factory) {
  var api = factory();
  if (typeof module !== 'undefined' && module.exports) {
    module.exports = api;
  } else {
    root.VttMenuSections = api;
    if (root.document) {
      if (root.document.readyState === 'loading') {
        root.document.addEventListener('DOMContentLoaded', function () {
          api.init();
        });
      } else {
        api.init();
      }
    }
  }
})(typeof window !== 'undefined' ? window : this, function () {
  'use strict';

  var STORAGE_KEY = 'n20.vttMenuSections';

  function storage() {
    try {
      return window.sessionStorage;
    } catch (err) {
      return null;
    }
  }

  function readState() {
    var store = storage();
    if (!store) return {};
    try {
      var raw = store.getItem(STORAGE_KEY);
      if (!raw) return {};
      var parsed = JSON.parse(raw);
      return parsed && typeof parsed === 'object' && !Array.isArray(parsed) ? parsed : {};
    } catch (err) {
      return {};
    }
  }

  function writeState(state) {
    var store = storage();
    if (!store) return;
    try {
      store.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch (err) {
      // Private-mode / quota failures should not break the menu.
    }
  }

  function sectionId(section) {
    return section && section.getAttribute('data-menu-section');
  }

  function sectionList(section) {
    var toggle = section.querySelector('.vtt-menu-section-toggle');
    var controls = toggle && toggle.getAttribute('aria-controls');
    if (controls) {
      var byId = document.getElementById(controls);
      if (byId) return byId;
    }
    return section.querySelector('ul');
  }

  function setExpanded(section, expanded) {
    var toggle = section.querySelector('.vtt-menu-section-toggle');
    var list = sectionList(section);
    var chevron = section.querySelector('.vtt-menu-section-chevron');
    section.classList.toggle('is-collapsed', !expanded);
    if (toggle) {
      toggle.setAttribute('aria-expanded', expanded ? 'true' : 'false');
    }
    if (list) {
      if (expanded) {
        list.removeAttribute('hidden');
      } else {
        list.setAttribute('hidden', '');
      }
    }
    if (chevron) {
      chevron.classList.toggle('glyphicon-chevron-down', expanded);
      chevron.classList.toggle('glyphicon-chevron-right', !expanded);
    }
  }

  function currentState(menu) {
    var state = {};
    var sections = menu.querySelectorAll('.vtt-menu-section[data-menu-section]');
    for (var i = 0; i < sections.length; i++) {
      var id = sectionId(sections[i]);
      if (!id) continue;
      var toggle = sections[i].querySelector('.vtt-menu-section-toggle');
      state[id] = !!(toggle && toggle.getAttribute('aria-expanded') === 'true');
    }
    return state;
  }

  function applyStoredState(menu) {
    var stored = readState();
    var sections = menu.querySelectorAll('.vtt-menu-section[data-menu-section]');
    for (var i = 0; i < sections.length; i++) {
      var id = sectionId(sections[i]);
      setExpanded(sections[i], stored[id] === true);
    }
  }

  function onToggleClick(event) {
    var toggle = event.currentTarget;
    var section = toggle.closest('.vtt-menu-section');
    var menu = toggle.closest('#menu');
    if (!section || !menu) return;
    event.preventDefault();
    event.stopPropagation();
    var expanded = toggle.getAttribute('aria-expanded') !== 'true';
    setExpanded(section, expanded);
    writeState(currentState(menu));
  }

  function init(menu) {
    menu = menu || document.getElementById('menu');
    if (!menu || menu.getAttribute('data-vtt-menu-sections') === '1') return;
    menu.setAttribute('data-vtt-menu-sections', '1');
    applyStoredState(menu);
    var toggles = menu.querySelectorAll('.vtt-menu-section-toggle');
    for (var i = 0; i < toggles.length; i++) {
      toggles[i].addEventListener('click', onToggleClick);
    }
  }

  return {
    STORAGE_KEY: STORAGE_KEY,
    init: init,
    readState: readState,
    setExpanded: setExpanded
  };
});
