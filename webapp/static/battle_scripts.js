/**
 * DM Console > Battle Scripts panel.
 *
 * Lists every map carrying a `battle_script:` and lets the DM run or reset
 * one manually via GET/POST /dm/battle_script (DM-only). While campaign
 * edit mode is on the on_map_load auto-arm is suppressed, so this panel is
 * how the DM starts a scripted battle during authoring (docs/BATTLE_SCRIPTS.md).
 */
(function (root) {
  'use strict';

  var state = { loaded: false, scripts: [] };

  function esc(s) {
    return $('<div>').text(s == null ? '' : String(s)).html();
  }

  function api(payload) {
    return $.ajax({
      url: '/dm/battle_script',
      method: 'POST',
      contentType: 'application/json',
      data: JSON.stringify(payload),
    }).then(function (resp) {
      if (resp && resp.status && resp.status !== 'ok') {
        return $.Deferred().reject(resp.error || 'Error').promise();
      }
      return resp;
    });
  }

  function load() {
    return $.get('/dm/battle_script').then(function (resp) {
      state.scripts = resp.scripts || [];
      state.loaded = true;
      render();
    });
  }

  function row(script) {
    var status = script.active ? 'running' : (script.has_run ? 'done' : 'pending');
    var runLabel = script.has_run ? 'Re-run' : 'Run';
    return '<tr>' +
      '<td>' + esc(script.id) + '</td>' +
      '<td>' + esc(script.map) + '</td>' +
      '<td>' + esc(script.trigger) + '</td>' +
      '<td>' + (script.once ? 'yes' : 'no') + '</td>' +
      '<td>' + (script.combatants || 0) + '</td>' +
      '<td><span class="label label-' +
        (script.active ? 'primary' : script.has_run ? 'default' : 'success') +
        '">' + status + '</span></td>' +
      '<td>' +
        '<button type="button" class="btn btn-xs btn-primary battle-script-run" ' +
          'data-map="' + esc(script.map) + '">' + runLabel + '</button> ' +
        '<button type="button" class="btn btn-xs btn-default battle-script-reset" ' +
          'data-map="' + esc(script.map) + '">Reset</button>' +
      '</td></tr>';
  }

  function render() {
    var $root = $('#battle-script-root');
    if (!$root.length) return;
    var html = '<p class="text-muted">Maps with a <code>battle_script:</code> block. ' +
      'Running one starts the battle with initiative rolled. While <em>edit mode</em> ' +
      'is on the automatic start is suppressed &mdash; run scripts from here.</p>';
    if (!state.scripts.length) {
      html += '<p>No battle scripts found in this campaign.</p>';
    } else {
      html += '<table class="table table-condensed table-bordered"><thead><tr>' +
        '<th>Script</th><th>Map</th><th>Trigger</th><th>Once</th>' +
        '<th>Combatants</th><th>Status</th><th></th></tr></thead><tbody>' +
        state.scripts.map(row).join('') + '</tbody></table>';
    }
    $root.html(html);
  }

  function init() {
    if (state.loaded) { render(); return; }
    load();
  }

  $(document).on('click', '.battle-script-run', function () {
    var map = $(this).data('map');
    var $btn = $(this).prop('disabled', true);
    api({ op: 'run', map: map, force: true }).always(function () {
      $btn.prop('disabled', false);
      load();
    });
  });

  $(document).on('click', '.battle-script-reset', function () {
    var map = $(this).data('map');
    api({ op: 'reset', map: map }).always(load);
  });

  $(function () {
    $('#battle-script-tab').on('shown.bs.tab click', init);
  });

  root.BattleScripts = state;
  root.refreshBattleScriptsPanel = load;
})(window);
