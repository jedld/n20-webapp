const Utils = {
  // function definitions go here
  setVttMenuLabel: function (target, text) {
    let el = null;
    if (target && target.jquery && target.length) {
      el = target[0];
    } else if (target && target.nodeType === 1) {
      el = target;
    } else if (typeof target === 'string') {
      el = document.querySelector(target);
    }
    if (!el) {
      return;
    }
    const label = el.querySelector('.vtt-menu-label');
    if (label) {
      label.textContent = text;
      return;
    }
    el.textContent = text;
  },
  setEditModeBannerMap: function (mapName) {
    const $map = $('.edit-mode-banner-map');
    if (!$map.length) {
      return;
    }
    const name = String(mapName || '').trim();
    if (name) {
      $map.text(name).removeAttr('hidden');
    } else {
      $map.text('').attr('hidden', true);
    }
  },
  manhattanDistance: function (sourceX, sourceY, destX, destY) {
    return Math.abs(sourceX - destX) + Math.abs(sourceY - destY);
  },
  euclideanDistance: function (sourceX, sourceY, destX, destY) {
    return Math.sqrt(Math.pow(sourceX - destX, 2) + Math.pow(sourceY - destY, 2));
  },
  toggleNoteOverlay: function (btn) {
    const overlay = btn.nextElementSibling;
    overlay.style.display = (overlay.style.display === "none" || overlay.style.display === "") ? "block" : "none";
  },
  reloadEditOverlayIfNeeded: function () {
    if (window.EditMode && String($('body').attr('data-edit-mode') || '').toLowerCase() === 'true') {
      if (typeof window.EditMode.reloadOverlay === 'function') {
        window.EditMode.reloadOverlay(0);
      } else if (typeof window.EditMode.loadOverlay === 'function') {
        window.EditMode.loadOverlay();
      }
    }
    if (window.DmNotes && typeof window.DmNotes.reload === 'function') {
      window.DmNotes.reload();
    }
    if (window.Notebook && typeof window.Notebook.reloadMapLinks === 'function') {
      window.Notebook.reloadMapLinks();
    }
  },
  refreshPortraits: function () {
    Utils.ajaxGet('/refresh-portraits', {}, (data) => {
      $('#floating-entity-portraits').html(data);
      if (typeof window.initDmPortraitSections === 'function') {
        window.initDmPortraitSections();
      }
    });
  },
  _switchMapInFlight: false,
  _pendingSwitchMapId: null,
  _tilesContainer: function () {
    return $('#main-map-area .tiles-container, #tiles-area').first();
  },
  syncMapPickerUI: function (mapName, stackFloors) {
    const name = String(mapName || '').trim();
    $('#map-grid .map-card[data-map-name]').removeClass('is-current');
    if (name) {
      $('#map-grid .map-card').filter(function () {
        return String($(this).data('map-name') || '') === name;
      }).addClass('is-current');
    }
    if (name) {
      $('body').attr('data-current-map', name);
      $('body').data('current-map', name);
    }
    Utils.updateStackLayerUI(stackFloors, name);
    if (String($('body').attr('data-edit-mode') || '').toLowerCase() === 'true') {
      Utils.setEditModeBannerMap(name);
    }
  },
  updateStackLayerUI: function (stackFloors, currentMap) {
    const floors = Array.isArray(stackFloors) ? stackFloors : [];
    let $focus = $('#stack-layer-focus');
    if (floors.length <= 1) {
      if ($focus.length) {
        $focus.hide();
      }
      return;
    }
    if (!$focus.length) {
      $focus = $(
        '<div id="stack-layer-focus" title="Switch which floor you are viewing in this building">'
          + '<label for="stack-layer-select">Floor</label>'
          + '<select id="stack-layer-select" class="form-control input-sm"></select>'
          + '</div>',
      );
      $('#coords-box').after($focus);
    }
    const $select = $('#stack-layer-select');
    $select.empty();
    floors.forEach(function (floor) {
      const mapName = floor.map_name || floor.map;
      if (!mapName) {
        return;
      }
      const label = floor.label || mapName;
      $select.append($('<option></option>').val(mapName).text(label));
    });
    if (currentMap) {
      $select.val(currentMap);
    }
    $focus.show();
  },
  hideMapModalSafely: function () {
    const $modal = $('#mapModal');
    if (!$modal.length) {
      return;
    }
    try {
      if (document.activeElement && $modal[0].contains(document.activeElement)) {
        document.activeElement.blur();
      }
    } catch (e) { /* noop */ }
    if ($modal.hasClass('in') || $modal.is(':visible')) {
      $modal.modal('hide');
    }
  },
  finishSwitchMap: function (canvas, first_callback) {
    Utils._switchMapInFlight = false;
    const pending = Utils._pendingSwitchMapId;
    Utils._pendingSwitchMapId = null;
    if (pending && pending !== String($('body').attr('data-current-map') || '')) {
      Utils.switchMap(pending, canvas, first_callback);
      return;
    }
    if (typeof first_callback === 'function') {
      first_callback();
    }
  },
  switchMap: function (mapId, canvas, first_callback = null) {
    const targetId = String(mapId || '').trim();
    if (!targetId) {
      return;
    }
    if (Utils._switchMapInFlight) {
      Utils._pendingSwitchMapId = targetId;
      return;
    }
    Utils._switchMapInFlight = true;
    $.ajax({
      url: '/switch_map',
      type: 'POST',
      data: { map: targetId },
      success: (data) => {
        console.log('Map selection successful:', data);
        Utils.hideMapModalSafely();
        // The new map will have a different .tiles-container bounding rect and
        // possibly a different tile size, so any cached pathfinding origin or
        // memoized /path responses from the previous map are stale.
        try { if (typeof clearMovePathCache === 'function') clearMovePathCache(); } catch (e) { }
        Utils.invalidateMovementGridCache();
        // Update map metadata before fetching tiles so refreshTileSet does not
        // ignore the response due to a stale body[data-current-map] value.
        Utils.updateMapDisplay(data, canvas);
        Utils.syncMapPickerUI(data.name, data.stack_floors);
        if (window.EditMode && typeof window.EditMode.clearOverlay === 'function') {
          window.EditMode.clearOverlay();
        }
        Utils.refreshTileSet(false, false, 0, 0, null, () => {
          // Re-invalidate after DOM swap so the next draw recomputes from the
          // freshly mounted tiles container.
          Utils.invalidateMovementGridCache();
          // Refresh portraits when map is switched
          Utils.refreshPortraits();
          // Show narration if present
          Utils.checkNarration(data);
          // Apply map-default effects if provided and DM has no active override
          try {
            if (!data.dm_active && typeof Effects !== 'undefined') {
              var arr = Array.isArray(data.map_default_effects) ? data.map_default_effects.slice() : [];
              if (!arr.length && data.map_default_effect) arr = [data.map_default_effect];
              if (arr.length && Effects.applyEffect) {
                // Ensure stacking by default
                arr = arr.map(function (p) { try { if (p && typeof p === 'object' && p.exclusive === undefined) p.exclusive = false; } catch (e) { } return p; });
                Effects.applyEffect(arr);
              } else if (Effects.stopAll) {
                // No default and no DM override: ensure any prior effect is removed
                Effects.stopAll();
              }
            }
          } catch (e) { console.warn('Failed to apply map default effect', e); }
          // Ask server to (re)send effects after map switch in case client missed anything
          try { if (typeof socket !== 'undefined' && socket && socket.emit) socket.emit('request_effects'); } catch (e) { }
          if (window.EditMode) {
            if (typeof window.EditMode.reloadOverlay === 'function') {
              window.EditMode.reloadOverlay(0);
            } else if (typeof window.EditMode.loadOverlay === 'function') {
              window.EditMode.loadOverlay();
            }
          }
          if (window.MapAnnotationsEdit && typeof window.MapAnnotationsEdit.reload === 'function') {
            window.MapAnnotationsEdit.reload();
          }
          Utils.finishSwitchMap(canvas, first_callback);
        }, true, () => {
          Utils._switchMapInFlight = false;
          Utils._pendingSwitchMapId = null;
          try {
            alert('Map switched but tile refresh failed. Try Reload Map or refresh the page.');
          } catch (e) { /* noop */ }
          if (typeof first_callback === 'function') {
            first_callback();
          }
        });
      },
      error: (jqXHR, textStatus, errorThrown) => {
        console.error('Map switch failed:', textStatus, errorThrown);
        Utils._switchMapInFlight = false;
        Utils._pendingSwitchMapId = null;
        try {
          const msg = (jqXHR && jqXHR.responseJSON && jqXHR.responseJSON.error) || 'Failed to switch map.';
          alert(msg);
        } catch (e) {
          alert('Failed to switch map.');
        }
      },
    });
  },


  refreshTileSet: function (is_setup = false, pov = false, x = 0, y = 0, entity_uid = null, callback = null, forceFullRefresh = false, onError = null) {
    if (!window.tileUpdateSequence) {
      window.tileUpdateSequence = 0;
    }


    const currentSequence = ++window.tileUpdateSequence;
    const $tilesContainer = Utils._tilesContainer();
    // Capture any active map toasts so we can restore them after refresh
    const _activeToasts = Utils.collectAllToasts ? Utils.collectAllToasts() : [];

    const handleRefreshError = () => {
      if (typeof onError === 'function') {
        onError();
      } else if (callback) {
        callback();
      }
    };

    // Full DOM replace when debugging, battle setup, or post-move reconcile — not
    // the same as is_setup (which also enables add-to-initiative plus buttons).
    if (window.disableTileOptimization || is_setup || forceFullRefresh) {
      Utils.ajaxGet('/update', { is_setup, pov, x, y, entity_uid }, (data) => {
        // Only apply if this is still the most recent request
        if (currentSequence >= (window.lastAppliedSequence || 0)) {
          lastMovedEntityBeforeRefresh = null;
          $tilesContainer.html(data);
          window.lastAppliedSequence = currentSequence;
          // Refresh portraits when tiles are refreshed
          Utils.refreshPortraits();
          // Re-apply persistent status overlays (bless/shield/mage armor)
          try { if (window.PersistentEffects && window.PersistentEffects.applyAll) window.PersistentEffects.applyAll(); } catch (e) { }
          // Ensure popover menus stay on top after full refresh
          Utils.ensurePopoverMenusOnTop();
          // Restore map toasts after full refresh
          try { if (Utils.restoreAllToasts) Utils.restoreAllToasts(_activeToasts); } catch (e) { console.warn('Failed to restore map toasts after full refresh', e); }
          try { if (typeof applyPovPerceptionQuickActionVisibility === 'function') applyPovPerceptionQuickActionVisibility(); } catch (_) { }
        } else {
          console.log('Ignoring out-of-order tile update (full): ' + currentSequence + ' < ' + window.lastAppliedSequence);
        }
        if (callback) callback();
        try { if (window.PersistentEffects && PersistentEffects.applyAll) PersistentEffects.applyAll(); } catch (e) { }
        Utils.reloadEditOverlayIfNeeded();
      }, handleRefreshError);
      return;
    }

    // For regular updates, use optimized approach
    Utils.ajaxGet('/update', { is_setup, pov, x, y, entity_uid }, (data) => {
      lastMovedEntityBeforeRefresh = null;

      // Get current map from body attribute
      const currentMap = $('body').attr('data-current-map');

      // Parse the HTML to extract individual tiles and check for map info
      const $newContent = $('<div>').html(data);
      if ($newContent.find('[data-stack-id]').length) {
        $tilesContainer.html(data);
        window.lastAppliedSequence = currentSequence;
        try { if (typeof applyPovPerceptionQuickActionVisibility === 'function') applyPovPerceptionQuickActionVisibility(); } catch (_) { }
        if (callback) callback();
        Utils.reloadEditOverlayIfNeeded();
        return;
      }
      const $newTiles = $newContent.find('.tile');

      // Check if this update is for the current map
      if ($newTiles.length > 0) {
        // Look for the map metadata div
        const $mapMetadata = $newContent.find('.map-metadata[data-map-name]').first();

        if ($mapMetadata.length > 0) {
          const updateMapName = $mapMetadata.data('map-name');

          if (updateMapName && currentMap && updateMapName !== currentMap) {
            console.warn('Ignoring tile update - for map "' + updateMapName + '" but current map is "' + currentMap + '"');
            if (callback) callback();
            return;
          }
        }

        // Additional coordinate-based validation
        const existingTilesCount = $('.tiles-container .tile').length;

        if (existingTilesCount > 0) {
          // Sample a few tiles to check if they belong to the current map context
          let mapMismatch = false;
          $newTiles.slice(0, 3).each(function () {
            const $newTile = $(this);
            const x = $newTile.data('coords-x');
            const y = $newTile.data('coords-y');

            if (x !== undefined && y !== undefined) {
              const $existingTile = $('.tile[data-coords-x="' + x + '"][data-coords-y="' + y + '"]');
              // If this coordinate should exist but doesn't, we might have a map mismatch
              if ($existingTile.length === 0) {
                const tilesContainer = $('.tiles-container');
                const containerWidth = tilesContainer.data('width') || 0;
                const containerHeight = tilesContainer.data('height') || 0;
                // Check if coordinates are way outside expected bounds
                if (x < -10 || y < -10 || x > containerWidth + 10 || y > containerHeight + 10) {
                  mapMismatch = true;
                  return false; // Break out of each loop
                }
              }
            }
          });

          if (mapMismatch) {
            console.warn('Ignoring tile update - coordinates appear to be for a different map');
            if (callback) callback();
            return;
          }
        }
      }

      // Update only changed tiles
      if (currentSequence >= (window.lastAppliedSequence || 0)) {
        Utils.updateChangedTilesOptimized($newTiles);
        window.lastAppliedSequence = currentSequence;

        // Refresh portraits when tiles are refreshed
        Utils.refreshPortraits();
        // Re-apply persistent status overlays (bless/shield/mage armor)
        try { if (window.PersistentEffects && window.PersistentEffects.applyAll) window.PersistentEffects.applyAll(); } catch (e) { }

        // Ensure popover menus stay on top after optimized updates
        Utils.ensurePopoverMenusOnTop();

        // Re-apply persistent effects overlays after partial updates
        try { if (window.PersistentEffects && PersistentEffects.applyAll) PersistentEffects.applyAll(); } catch (e) { }

        // Add entity delete buttons for DMs (if function exists)
        if (typeof window.addEntityDeleteButtons === 'function') {
          setTimeout(window.addEntityDeleteButtons, 100);
        }
        // For safety, if optimized path caused a full container update elsewhere, attempt toast restore too
        try { if (Utils.restoreAllToasts) Utils.restoreAllToasts(_activeToasts, true /*skipExisting*/); } catch (e) { }
        try { if (typeof applyPovPerceptionQuickActionVisibility === 'function') applyPovPerceptionQuickActionVisibility(); } catch (_) { }
      } else {
        console.log('Ignoring out-of-order tile update (optimized): ' + currentSequence + ' < ' + window.lastAppliedSequence);
      }

      if (callback) callback();
      Utils.reloadEditOverlayIfNeeded();
    }, handleRefreshError);
  },

  // Optimized tile update that preserves interactive elements
  updateChangedTilesOptimized: function ($newTiles) {
    let tilesUpdated = 0;
    let tilesPreserved = 0;
    const savedBubbles = (window.Chat && typeof Chat.collectConversationBubbles === 'function')
      ? Chat.collectConversationBubbles()
      : [];

    $newTiles.each(function () {
      const $newTile = $(this);
      const x = $newTile.data('coords-x');
      const y = $newTile.data('coords-y');

      if (x === undefined || y === undefined) return;

      const $existingTile = $('.tile[data-coords-x="' + x + '"][data-coords-y="' + y + '"]');

      if ($existingTile.length === 0) {
        // New tile - just add it
        $('.tiles-container').append($newTile);
        tilesUpdated++;
        return;
      }

      // Check if tile has actually changed by comparing key attributes
      if (Utils.tilesAreEqual($existingTile, $newTile)) {
        tilesPreserved++;
        return; // No change needed - preserve interactive elements
      }

      // Capture any active map toasts on this tile so we can restore them after replacement
      const toastsOnTile = Utils.collectToastsFromTile ? Utils.collectToastsFromTile($existingTile) : [];

      // Debug logging for fog of war changes
      const oldFog = $existingTile.find('.fog-of-war').length;
      const newFog = $newTile.find('.fog-of-war').length;
      if (oldFog !== newFog && console && console.log) {
        console.log('Fog of war change detected at (' + x + ',' + y + '): ' + oldFog + ' -> ' + newFog);
      }

      // Preserve any active interactive elements
      const preservedElements = Utils.preserveInteractiveElements($existingTile);

      // Replace the tile
      $existingTile.replaceWith($newTile);
      tilesUpdated++;

      // Restore preserved elements
      Utils.restoreInteractiveElements($('.tile[data-coords-x="' + x + '"][data-coords-y="' + y + '"]'), preservedElements);

      // Restore any map toasts captured for this tile with their remaining time
      if (toastsOnTile && toastsOnTile.length) {
        try {
          const $tileAfter = $('.tile[data-coords-x="' + x + '"][data-coords-y="' + y + '"]');
          Utils.mountToastsOnTile($tileAfter, toastsOnTile);
        } catch (e) { console.warn('Failed to restore map toasts on tile', x, y, e); }
      }
    });

    if (window.Chat && typeof Chat.restoreConversationBubbles === 'function') {
      Chat.restoreConversationBubbles(savedBubbles);
    }
    if (window.Chat && typeof Chat.removeDismissedConversationBubbles === 'function') {
      Chat.removeDismissedConversationBubbles();
    }

    // Debug logging to show optimization effectiveness
    if (console && console.log) {
      console.log('Tile update optimization: ' + tilesUpdated + ' updated, ' + tilesPreserved + ' preserved');
    }

    // Re-initialize die roll components on updated tiles
    if (Utils.autoInsertDieRoll) { Utils.autoInsertDieRoll(); }
    if (Utils.initDieRollComponent) { Utils.initDieRollComponent(); }

    // Ensure popover menus stay on top after tile updates
    Utils.ensurePopoverMenusOnTop();
    $('.tile .entity, .tile .npc').css('visibility', ''); // Ensure entities are visible
  },

  // Compare tiles to see if they need updating
  tilesAreEqual: function ($tile1, $tile2) {
    // Compare key attributes that would indicate a meaningful change
    const attrs = ['data-coords-id', 'data-light', 'data-difficult', 'data-darkvision', 'data-tooltip', 'data-blocked'];

    for (let attr of attrs) {
      if ($tile1.attr(attr) !== $tile2.attr(attr)) {
        return false;
      }
    }

    // Compare entity/NPC presence and identity robustly
    const $ents1 = $tile1.find('.entity, .npc');
    const $ents2 = $tile2.find('.entity, .npc');
    if ($ents1.length !== $ents2.length) {
      return false;
    }
    // When counts match, compare IDs (support multiple attribute variants)
    for (let i = 0; i < $ents1.length; i++) {
      const $e1 = $($ents1[i]);
      const $e2 = $($ents2[i]);
      const id1 = $e1.attr('data-entity-id') || $e1.attr('data-entity-uid') || $e1.attr('data-entityId') || $e1.attr('data-id') || '';
      const id2 = $e2.attr('data-entity-id') || $e2.attr('data-entity-uid') || $e2.attr('data-entityId') || $e2.attr('data-id') || '';
      if (id1 !== id2) {
        return false;
      }
      // Fallback: if no IDs available, compare basic HTML signature
      if (!id1 && !id2) {
        const sig1 = ($e1.prop('outerHTML') || '').replace(/\s+/g, ' ');
        const sig2 = ($e2.prop('outerHTML') || '').replace(/\s+/g, ' ');
        if (sig1 !== sig2) return false;
      }
    }

    // Compare health bar if present
    const health1 = $tile1.find('.health-bar').attr('style');
    const health2 = $tile2.find('.health-bar').attr('style');
    if (health1 !== health2) {
      return false;
    }

    // Compare nameplate
    const name1 = $tile1.find('.nameplate').text();
    const name2 = $tile2.find('.nameplate').text();
    if (name1 !== name2) {
      return false;
    }

    // Compare effects
    const effects1 = $tile1.find('.effect img').length;
    const effects2 = $tile2.find('.effect img').length;
    if (effects1 !== effects2) {
      return false;
    }

    // Compare conversation bubbles (but not the preserved interactive ones)
    const bubble1 = $tile1.find('.conversation-bubble .bubble-content').text();
    const bubble2 = $tile2.find('.conversation-bubble .bubble-content').text();
    if (bubble1 !== bubble2) {
      return false;
    }

    // Compare fog of war - this is critical for line of sight changes!
    const fog1 = $tile1.find('.fog-of-war').length;
    const fog2 = $tile2.find('.fog-of-war').length;
    if (fog1 !== fog2) {
      return false;
    }

    // Also compare fog of war styling if present (opacity, visibility changes)
    if (fog1 > 0 && fog2 > 0) {
      const fog1Style = $tile1.find('.fog-of-war').attr('style') || '';
      const fog2Style = $tile2.find('.fog-of-war').attr('style') || '';
      if (fog1Style !== fog2Style) {
        return false;
      }
    }

    // Compare brightness overlay for lighting changes
    const brightness1 = $tile1.find('.brightness-overlay').attr('style') || '';
    const brightness2 = $tile2.find('.brightness-overlay').attr('style') || '';
    if (brightness1 !== brightness2) {
      return false;
    }

    // Compare objects on the tile
    const objects1 = $tile1.find('.object-container').length;
    const objects2 = $tile2.find('.object-container').length;
    if (objects1 !== objects2) {
      return false;
    }
    if (objects1 > 0) {
      const sig1 = $tile1.find('.object-container').map(function () {
        const $obj = $(this);
        const qa = $obj.find('.object-quick-action').map(function () {
          return String($(this).data('objectAction') || '');
        }).get().sort().join('+');
        return String($obj.data('id') || '') + ':' + ($obj.find('img.object-image').attr('src') || '') + ':' + qa;
      }).get().sort().join('|');
      const sig2 = $tile2.find('.object-container').map(function () {
        const $obj = $(this);
        const qa = $obj.find('.object-quick-action').map(function () {
          return String($(this).data('objectAction') || '');
        }).get().sort().join('+');
        return String($obj.data('id') || '') + ':' + ($obj.find('img.object-image').attr('src') || '') + ':' + qa;
      }).get().sort().join('|');
      if (sig1 !== sig2) {
        return false;
      }
    }

    // Compare ground items
    const items1 = $tile1.find('.item-container').length;
    const items2 = $tile2.find('.item-container').length;
    if (items1 !== items2) {
      return false;
    }

    // Compare door highlight markers (edit / DM door indicators)
    const doorHighlight1 = $tile1.find('.door-highlight-marker').length;
    const doorHighlight2 = $tile2.find('.door-highlight-marker').length;
    if (doorHighlight1 !== doorHighlight2) {
      return false;
    }
    if ($tile1.hasClass('tile-door-highlight') !== $tile2.hasClass('tile-door-highlight')) {
      return false;
    }

    // compare notes
    const notes1 = $tile1.find('.show-note-btn').length;
    const notes2 = $tile2.find('.show-note-btn').length;
    if (notes1 !== notes2) {
      return false;
    }

    // compare unread note state
    const unread1 = $tile1.find('.show-note-btn.unread').length;
    const unread2 = $tile2.find('.show-note-btn.unread').length;
    if (unread1 !== unread2) {
      return false;
    }

    // check if the dialog bubbles are the same
    const dialog1 = $tile1.find('.dialog-bubble').length;
    const dialog2 = $tile2.find('.dialog-bubble').length;
    if (dialog1 !== dialog2) {
      return false;
    }

    return true; // Tiles are effectively the same
  },

  // Preserve interactive elements that shouldn't be removed
  preserveInteractiveElements: function ($tile) {
    const preserved = {};

    // Preserve visible action menus
    const $actionMenus = $tile.find('.popover-menu:visible, .popover-menu-2:visible');
    if ($actionMenus.length > 0) {
      preserved.actionMenus = $actionMenus.clone(true);
    }

    // Preserve visible die roll components
    const $dieRolls = $tile.find('.die-roll-component:visible');
    if ($dieRolls.length > 0) {
      preserved.dieRolls = $dieRolls.clone(true);
    }

    // Preserve any other active interactive elements
    const $interactive = $tile.find('.target-selection:visible, .active-selection:visible');
    if ($interactive.length > 0) {
      preserved.interactive = $interactive.clone(true);
    }

    return preserved;
  },

  // Restore preserved interactive elements
  restoreInteractiveElements: function ($tile, preserved) {
    if (preserved.actionMenus) {
      // Remove any new action menus and replace with preserved ones
      $tile.find('.popover-menu, .popover-menu-2').remove();
      $tile.append(preserved.actionMenus);
    }

    if (preserved.dieRolls) {
      $tile.append(preserved.dieRolls);
    }

    if (preserved.interactive) {
      $tile.append(preserved.interactive);
    }

    // Ensure restored popover menus have correct z-index
    if (preserved.actionMenus && Utils.ensurePopoverMenusOnTop) {
      // Small delay to ensure DOM is updated
      setTimeout(function () {
        Utils.ensurePopoverMenusOnTop();
      }, 10);
    }
  },

  // --- Map Toast Preservation Helpers ---
  // Collect toasts for a single tile as array of { text, remainingMs }
  collectToastsFromTile: function ($tile) {
    const res = [];
    try {
      const now = Date.now();
      $tile.find('.map-toast').each(function () {
        const $t = $(this);
        const exp = parseInt($t.attr('data-toast-expiry')) || (now + 5000);
        const remaining = Math.max(0, exp - now);
        const text = $t.find('.map-toast-text').text() || $t.text();
        const className = $t.attr('data-toast-class') || ($t.hasClass('contextual-sound') ? 'contextual-sound' : '');
        const prefix = ($t.find('.map-toast-prefix').text() || '').trim();
        if (remaining > 50 && text) {
          res.push({ text: text, remainingMs: remaining, className: className, prefix: prefix });
        }
      });
    } catch (e) { }
    return res;
  },
  // Mount a list of toast data back onto a given tile
  mountToastsOnTile: function ($tile, toasts) {
    if (!$tile || !$tile.length || !Array.isArray(toasts)) return;
    const now = Date.now();
    toasts.forEach(function (t) {
      const dur = Math.max(0, parseInt(t.remainingMs) || 0);
      if (dur <= 50) return;
      try {
        const $toast = $('<div class="map-toast"></div>');
        if (t.className) $toast.addClass(t.className);
        if (t.prefix) {
          $('<span class="map-toast-prefix"></span>').text(t.prefix).appendTo($toast);
        }
        $('<span class="map-toast-text"></span>').text(t.text).appendTo($toast);
        $toast.css({ position: 'absolute', left: '50%', top: '-6px', transform: 'translate(-50%, -100%)' });
        $toast.attr('data-toast-expiry', now + dur);
        if (t.className) $toast.attr('data-toast-class', t.className);
        $tile.append($toast);
        setTimeout(function () { try { $toast.fadeOut(400, function () { $toast.remove(); }); } catch (_) { } }, dur);
      } catch (e) { /* noop */ }
    });
  },
  // Collect all active toasts across the map with their tile coords
  collectAllToasts: function () {
    const res = [];
    const now = Date.now();
    $('.map-toast').each(function () {
      const $t = $(this);
      const $tile = $t.closest('.tile');
      if (!$tile.length) return;
      const x = $tile.data('coords-x');
      const y = $tile.data('coords-y');
      const exp = parseInt($t.attr('data-toast-expiry')) || (now + 5000);
      const remaining = Math.max(0, exp - now);
      const text = $t.find('.map-toast-text').text() || $t.text();
      const className = $t.attr('data-toast-class') || ($t.hasClass('contextual-sound') ? 'contextual-sound' : '');
      const prefix = ($t.find('.map-toast-prefix').text() || '').trim();
      if (x !== undefined && y !== undefined && text && remaining > 50) {
        res.push({ x: x, y: y, text: text, remainingMs: remaining, className: className, prefix: prefix });
      }
    });
    return res;
  },
  // Restore captured toasts after a full or partial refresh
  restoreAllToasts: function (toasts, skipExisting) {
    if (!Array.isArray(toasts) || toasts.length === 0) return;
    toasts.forEach(function (t) {
      const selector = '.tile[data-coords-x="' + t.x + '"][data-coords-y="' + t.y + '"]';
      const $tile = $(selector);
      if (!$tile.length) return;
      if (skipExisting) {
        // Avoid duplicating if a toast with same text is already present
        const exists = $tile.find('.map-toast').filter(function () { return $(this).text() === t.text; }).length > 0;
        if (exists) return;
      }
      Utils.mountToastsOnTile($tile, [{ text: t.text, remainingMs: t.remainingMs }]);
    });
  },

  showToast: function (text, durationMs) {
    const safeText = (text == null) ? '' : String(text);
    if (!safeText) {
      return;
    }
    const dur = (typeof durationMs === 'number' && durationMs > 0) ? durationMs : 8000;
    const $toast = $('<div>').addClass('toast-message').text(safeText);
    if (!$('.toast-container').length) {
      $('body').append('<div class="toast-container"></div>');
    }
    $('.toast-container').append($toast);
    setTimeout(() => $toast.fadeOut(() => $toast.remove()), dur);
  },

  ajaxGet: function (url, data, onSuccess, onError) {
    $.ajax({
      url,
      type: 'GET',
      data,
      success: onSuccess,
      error: (jqXHR, textStatus, errorThrown) => {
        console.error('Error with GET ' + url + ':', textStatus, errorThrown);
        if (typeof onError === 'function') {
          onError(jqXHR, textStatus, errorThrown);
        }
      }
    });
  },
  rollable: function (entity_id, roll_str, advantage, disadvantage, description) {
    json_data = JSON.stringify({
      id: entity_id,
      roll: roll_str,
      description: description,
      advantage: advantage,
      disadvantage: disadvantage
    });

    $.ajax({
      type: 'POST',
      url: '/manual_roll',
      contentType: 'application/json',
      data: json_data,
      success: function (data) {
        var result = data.roll_result;
        var breakdown = data.roll_explaination;
        console.log(data);
        const $toast = $('<div>')
          .addClass('toast-message')
          .text('Roll completed: ' + description + ' ' + breakdown + "= " + result);
        // Append to toast container, create one if it doesn't exist
        if (!$('.toast-container').length) {
          $('body').append('<div class="toast-container"></div>');
        }
        $('.toast-container').append($toast);
        setTimeout(() => $toast.fadeOut(() => $toast.remove()), 10000);
      }
    }
    );
  },
  draggable: function (container_selector) {
    $(function () {
      var isDragging = false;
      var lastX, lastY;

      $(container_selector + ' .header').mousedown(function (e) {
        isDragging = true;
        lastX = e.clientX;
        lastY = e.clientY;
      });

      $(document).mousemove(function (e) {
        if (isDragging) {
          var deltaX = e.clientX - lastX;
          var deltaY = e.clientY - lastY;
          var offset = $(container_selector).offset();
          $(container_selector).offset({
            top: offset.top + deltaY,
            left: offset.left + deltaX
          });
          lastX = e.clientX;
          lastY = e.clientY;
        }
      }).mouseup(function () {
        isDragging = false;
      });
    });
  },
  diceIconSvg: function () {
    return '<svg class="dice-icon" viewBox="0 0 24 24" aria-hidden="true" focusable="false">' +
      '<path fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" d="M12 2.3 20.7 7.3v9.4L12 21.7 3.3 16.7V7.3Z"/>' +
      '<path fill="none" stroke="currentColor" stroke-width="1.35" stroke-linejoin="round" d="M12 2.3v19.4M3.3 7.3h17.4M3.3 16.7 12 7.3l8.7 9.4M3.3 7.3 12 16.7 20.7 7.3"/>' +
      '</svg>';
  },
  autoInsertDieRoll: function () {
    $('.auto-die-roll').each(function () {
      var $container = $(this);
      // Only insert if not already present
      if ($container.find('.die-roll-component').length === 0) {
        // Read entity id from the container's data attribute (data-entity)
        var entityId = $container.data('entity');
        var compact = $container.data('compact');
        var description = $container.data('description');
        var rollStr = $container.data('roll');
        if (!rollStr) {
          rollStr = $container.text();
        }
        var safeDescription = $('<div>').text(description).html();
        var dice = Utils.diceIconSvg();
        var rollControl = '<span class="rollable-die" data-roll="' + rollStr + '" data-entity="' + entityId +
          '" data-description="' + safeDescription + '" title="Roll" role="button" tabindex="0">' +
          dice + '<span class="rollable-die-label">Roll</span></span>';
        var switchHtml = '<div class="roll-switch">' +
          '<button type="button" class="roll-mode" data-mode="normal" title="Normal" aria-label="Normal">&nbsp;</button>' +
          '<button type="button" class="roll-mode" data-mode="advantage" title="Advantage" aria-label="Advantage">+</button>' +
          '<button type="button" class="roll-mode" data-mode="disadvantage" title="Disadvantage" aria-label="Disadvantage">-</button>' +
          '</div>';

        if (compact) {
          $container.append(
            '<button type="button" class="die-roll-toggle" title="Roll" aria-label="Roll">' + dice + '</button>' +
            '<div class="die-roll-component">' + rollControl + switchHtml + '</div>'
          );
          $container.find('.die-roll-toggle').on('click', function (e) {
            e.preventDefault();
            e.stopPropagation();
            Utils.toggleDieRollPopover($container);
          });
        } else {
          $container.append('<div class="die-roll-component">' + rollControl + switchHtml + '</div>');
        }
      }
    });
  },
  closeDieRollPopovers: function (except) {
    var $open = $('.die-roll-component.is-open');
    if (except) {
      $open = $open.not(except);
    }
    $open.removeClass('is-open');
  },
  toggleDieRollPopover: function ($container) {
    var $panel = $container.find('.die-roll-component').first();
    var willOpen = !$panel.hasClass('is-open');
    Utils.closeDieRollPopovers();
    if (willOpen) {
      $panel.addClass('is-open');
    }
  },
  bindDieRollPopoverDismiss: function () {
    if (Utils._dieRollOutsideClickBound) {
      return;
    }
    Utils._dieRollOutsideClickBound = true;
    $(document).on('click.dieRollPopover', function (e) {
      if (!$(e.target).closest('.die-roll-component, .die-roll-toggle').length) {
        Utils.closeDieRollPopovers();
      }
    });
    $(document).on('keydown.dieRollPopover', function (e) {
      if (e.key === 'Escape') {
        Utils.closeDieRollPopovers();
      }
    });
  },
  initDieRollComponent: function () {
    Utils.bindDieRollPopoverDismiss();
    $('.die-roll-component').each(function () {
      var $component = $(this);
      // set the first button as active by default
      $component.find('.roll-mode[data-mode="normal"]').addClass('active');

      // toggle selected mode
      $component.find('.roll-mode').click(function () {
        $component.find('.roll-mode').removeClass('active');
        $(this).addClass('active');
      });

      // bind click event on the die roll text
      $component.find('.rollable-die').click(function () {
        var rollStr = $(this).attr('data-roll');
        var entityId = $(this).attr('data-entity');
        var description = $(this).data('description');
        var mode = $component.find('.roll-mode.active').attr('data-mode');
        var advantage = (mode === "advantage");
        var disadvantage = (mode === "disadvantage");
        Utils.rollable(entityId, rollStr, advantage, disadvantage, description);
      });
    });
  },
  drawMovementPath: function (ctx, movePath, available_cost, placeable, terrainInfo, options) {
    // Coalesce all redraws onto a single requestAnimationFrame; the latest
    // pending args win. This avoids forced layouts and synchronous canvas
    // work on every mousemove across browsers.
    Utils._movementPendingArgs = [ctx, movePath, available_cost, placeable, terrainInfo, options];
    if (Utils._movementRafId) return;
    if (typeof requestAnimationFrame !== 'function') {
      const args = Utils._movementPendingArgs;
      Utils._movementPendingArgs = null;
      Utils._doDrawMovementPath.apply(Utils, args);
      return;
    }
    Utils._movementRafId = requestAnimationFrame(function () {
      const args = Utils._movementPendingArgs;
      Utils._movementPendingArgs = null;
      Utils._movementRafId = null;
      if (args) Utils._doDrawMovementPath.apply(Utils, args);
    });
  },

  // Invalidate the cached tile-grid origin (call on resize/scroll/map switch).
  invalidateMovementGridCache: function () {
    Utils._movementGridOrigin = null;
    Utils._movementLastSignature = null;
  },

  /** Stack-composite overlay offset (overlay-local coords → world/base grid). */
  getStackCompositeOffset: function () {
    const meta = document.querySelector('.map-metadata[data-stack-composite="1"]');
    if (!meta) {
      return { active: false, x: 0, y: 0, mapName: null };
    }
    return {
      active: true,
      x: parseInt(meta.getAttribute('data-stack-anchor-x'), 10) || 0,
      y: parseInt(meta.getAttribute('data-stack-anchor-y'), 10) || 0,
      mapName: meta.getAttribute('data-stack-active-map')
        || meta.getAttribute('data-map-name')
        || null,
    };
  },

  /**
   * Prefer the overlay-floor tile for an entity in stack-composite view.
   * Base tiles also render a projected copy at world coords, which breaks
   * pathfinding and viewport centering if selected first.
   */
  getEntityTile: function (entityUid) {
    if (!entityUid) {
      return $();
    }
    const $all = $(`.tile[data-coords-id="${entityUid}"]`);
    if (!$all.length) {
      return $(`.entity[data-id="${entityUid}"]`).closest('.tile');
    }
    const $overlay = $all.filter(function () {
      return $(this).closest('.map-stack-overlay').length > 0;
    });
    if ($overlay.length) {
      return $overlay.first();
    }
    const stackOff = Utils.getStackCompositeOffset();
    const $primary = $all.filter(function () {
      return $(this).attr('data-stack-overlay-entity') !== '1';
    });
    return ($primary.length ? $primary : $all).first();
  },

  /** Map-local coordinates for /path (overlay floor uses local grid). */
  pathCoordsFromTile: function ($tile) {
    if (!$tile || !$tile.length) {
      return null;
    }
    if ($tile.closest('.map-stack-overlay').length) {
      return {
        x: Number($tile.data('coords-x')),
        y: Number($tile.data('coords-y')),
      };
    }
    const stackOff = Utils.getStackCompositeOffset();
    if (stackOff && stackOff.active && $tile.attr('data-stack-overlay-entity') === '1') {
      const wx = Number($tile.data('coords-x'));
      const wy = Number($tile.data('coords-y'));
      return { x: wx - stackOff.x, y: wy - stackOff.y };
    }
    return {
      x: Number($tile.data('coords-x')),
      y: Number($tile.data('coords-y')),
    };
  },

  /** World/base-grid coordinates for viewport panning. */
  viewportCoordsFromTile: function ($tile) {
    if (!$tile || !$tile.length) {
      return null;
    }
    let x = Number($tile.data('coords-x'));
    let y = Number($tile.data('coords-y'));
    if ($tile.closest('.map-stack-overlay').length) {
      const worldX = $tile.data('world-x');
      const worldY = $tile.data('world-y');
      if (worldX !== undefined && worldY !== undefined) {
        x = Number(worldX);
        y = Number(worldY);
      } else {
        const stackOff = Utils.getStackCompositeOffset();
        if (stackOff && stackOff.active) {
          x += stackOff.x;
          y += stackOff.y;
        }
      }
    } else if ($tile.data('world-x') !== undefined && $tile.data('world-y') !== undefined) {
      x = Number($tile.data('world-x'));
      y = Number($tile.data('world-y'));
    }
    if (!Number.isFinite(x) || !Number.isFinite(y)) {
      return null;
    }
    return { x, y };
  },

  /**
   * Center of grid cell (x, y) in the global canvas coordinate space, using
   * the same origin/stack-offset math as _doDrawMovementPath so canvas marks
   * land on the exact squares the movement path touches.
   */
  tileCenterForGrid: function (x, y) {
    if (!Number.isFinite(x) || !Number.isFinite(y)) {
      return null;
    }
    const grid = Utils._getMovementGridOrigin();
    if (!grid) {
      return null;
    }
    const stackOff = Utils.getStackCompositeOffset();
    const gx = stackOff && stackOff.active ? x + (stackOff.x || 0) : x;
    const gy = stackOff && stackOff.active ? y + (stackOff.y || 0) : y;
    return {
      x: grid.ox + gx * grid.tile + grid.tile / 2,
      y: grid.oy + gy * grid.tile + grid.tile / 2,
      tile: grid.tile,
    };
  },

  // Compute and cache the tile grid origin in viewport coords. Tiles are laid
  // out at (x+1)*tile_size, (y+1)*tile_size relative to .tiles-container
  // (see templates/map.html), so we only need ONE getBoundingClientRect on
  // the container per draw burst.
  _getMovementGridOrigin: function () {
    if (Utils._movementGridOrigin) return Utils._movementGridOrigin;
    const container = document.querySelector('.tiles-container');
    if (!container) return null;
    const logicalTileSize =
      Number(container.getAttribute('data-tile-size')) ||
      ($('.tile').height() || 50);
    // Use the displayed tile size so pan/zoom (CSS transform on .image-container)
    // stays aligned with getBoundingClientRect-based origins.
    let tileSize = logicalTileSize;
    const sampleTile = container.querySelector('.tile');
    if (sampleTile) {
      const tileRect = sampleTile.getBoundingClientRect();
      if (tileRect.width > 0) {
        tileSize = tileRect.width;
      }
    }
    const rect = container.getBoundingClientRect();
    const scrollLeft = window.pageXOffset || document.documentElement.scrollLeft || 0;
    const scrollTop = window.pageYOffset || document.documentElement.scrollTop || 0;
    Utils._movementGridOrigin = {
      // Origin is the top-left of tile (0,0) in document coords.
      // Tile (x,y) sits at (x+1)*tileSize, (y+1)*tileSize within container.
      ox: rect.left + scrollLeft + tileSize,
      oy: rect.top + scrollTop + tileSize,
      tile: tileSize,
    };
    return Utils._movementGridOrigin;
  },

  // Internal implementation of movement path drawing (no throttling)
  _doDrawMovementPath: function (ctx, movePath, available_cost, placeable, terrainInfo, options) {
    const suppressArrow = options && options.suppressArrow === true;
    const pathColors = options && Array.isArray(options.pathColors)
      ? options.pathColors
      : null;
    const drawOptions = options || {};
    const grid = Utils._getMovementGridOrigin();
    if (!grid) return;
    const tile_size = grid.tile;
    const half = tile_size / 2;
    const stackOff = Utils.getStackCompositeOffset();

    // Skip work when the request is identical to the previously rendered one.
    // Include the complete route and terrain: two waypoint routes can share
    // endpoints and length while having different intermediate squares.
    let signature = '';
    try {
      const pathSignature = Array.isArray(movePath)
        ? movePath.map((p) => p[0] + ',' + p[1]).join(';')
        : '';
      const terrainSignature = Array.isArray(terrainInfo)
        ? terrainInfo.map((info) => JSON.stringify(info)).join(';')
        : '';
      const stackSignature = JSON.stringify({
        stackDescent: drawOptions.stackDescent || null,
        basePath: drawOptions.basePath || null,
        basePathColors: drawOptions.basePathColors || null,
        baseTerrainInfo: drawOptions.baseTerrainInfo || null,
      });
      signature = pathSignature + '|' + terrainSignature + '|' +
        available_cost + '|' + (placeable ? 1 : 0) + '|' + (suppressArrow ? 1 : 0) + '|' +
        (pathColors ? pathColors.join(',') : '') + '|' + stackSignature + '|' +
        grid.ox + ',' + grid.oy + ',' + grid.tile + '|' +
        JSON.stringify(stackOff);
    } catch (e) { signature = ''; }
    if (signature && Utils._movementLastSignature === signature) {
      return;
    }
    Utils._movementLastSignature = signature;

    ctx.clearRect(0, 0, ctx.canvas.width, ctx.canvas.height);
    if (!movePath || movePath.length === 0) return;

    // Terrain metadata is route-indexed, not coordinate-indexed. A loop can
    // enter the same square from different directions with different costs.
    // Keep the coordinate lookup only as a compatibility fallback for older
    // callers that supplied metadata for just the new A* segment.
    const terrainLookup = {};
    if (terrainInfo) {
      for (let i = 0; i < terrainInfo.length; i++) {
        const info = terrainInfo[i];
        terrainLookup[info.x + ',' + info.y] = !!info.difficult;
      }
    }
    const indexedTerrain = Array.isArray(terrainInfo) && terrainInfo.length === movePath.length;
    const terrainAt = (index) => {
      if (indexedTerrain) return !!terrainInfo[index].difficult;
      const point = movePath[index];
      return !!terrainLookup[point[0] + ',' + point[1]];
    };

    // Compute all centers in O(n) with no DOM reads.
    const centers = new Array(movePath.length);
    for (let i = 0; i < movePath.length; i++) {
      const c = movePath[i];
      const gx = stackOff.active ? c[0] + stackOff.x : c[0];
      const gy = stackOff.active ? c[1] + stackOff.y : c[1];
      centers[i] = { x: grid.ox + gx * tile_size + half, y: grid.oy + gy * tile_size + half };
    }

    // Stroke contiguous runs with one path per run. Grouping non-adjacent
    // segments would reconnect them across a differently-colored run.
    ctx.strokeStyle = 'green';
    ctx.lineWidth = 5;

    const segmentColor = (segmentIndex) => {
      const status = pathColors ? pathColors[segmentIndex - 1] : null;
      if (status === 'dash') return 'yellow';
      if (status === 'unreachable') return 'red';
      return 'green';
    };
    const flush = (color, dashed, segments) => {
      if (segments.length === 0) return;
      ctx.strokeStyle = color;
      ctx.setLineDash(dashed ? [10, 10] : []);
      ctx.beginPath();
      for (let i = 0; i < segments.length; i++) {
        const s = segments[i];
        ctx.moveTo(s.fx, s.fy);
        ctx.lineTo(s.tx, s.ty);
      }
      ctx.stroke();
    };

    let run = null;
    for (let i = 1; i < movePath.length; i++) {
      const a = centers[i - 1];
      const b = centers[i];
      const dashed = terrainAt(i);
      const color = segmentColor(i);
      const key = color + (dashed ? '|dashed' : '|solid');
      if (!run || run.key !== key) {
        flush(run ? run.color : null, run ? run.dashed : false, run ? run.segments : []);
        run = { key, color, dashed, segments: [] };
      }
      run.segments.push({ fx: a.x, fy: a.y, tx: b.x, ty: b.y });
    }
    flush(run ? run.color : null, run ? run.dashed : false, run ? run.segments : []);

    // Arrow + cost at the end.
    if (!suppressArrow) {
      const lastIdx = movePath.length - 1;
      const end = centers[lastIdx];
      const prev = lastIdx > 0 ? centers[lastIdx - 1] : end;
      const angle = (lastIdx > 0) ? Math.atan2(end.y - prev.y, end.x - prev.x) : 0;
      const arrowSize = 10;
      const finalStatus = pathColors && lastIdx > 0 ? pathColors[lastIdx - 1] : null;
      const arrowColor = !placeable
        ? 'red'
        : (finalStatus === 'dash' ? 'yellow' : (finalStatus === 'unreachable' ? 'red' : 'green'));

      ctx.strokeStyle = arrowColor;
      ctx.setLineDash([]);
      ctx.beginPath();
      if (placeable) {
        ctx.moveTo(end.x - arrowSize * Math.cos(angle - Math.PI / 6), end.y - arrowSize * Math.sin(angle - Math.PI / 6));
        ctx.lineTo(end.x, end.y);
        ctx.lineTo(end.x - arrowSize * Math.cos(angle + Math.PI / 6), end.y - arrowSize * Math.sin(angle + Math.PI / 6));
      } else {
        ctx.moveTo(end.x - arrowSize, end.y - arrowSize);
        ctx.lineTo(end.x + arrowSize, end.y + arrowSize);
        ctx.moveTo(end.x + arrowSize, end.y - arrowSize);
        ctx.lineTo(end.x - arrowSize, end.y + arrowSize);
      }
      ctx.stroke();

      ctx.font = '20px Arial';
      ctx.fillStyle = arrowColor;
      ctx.textAlign = 'left';
      ctx.textBaseline = 'middle';
      const costLabel = Math.round(Number(available_cost) || 0);
      ctx.fillText(String(costLabel) + 'ft', end.x, end.y + half);

      if (drawOptions.stackDescent) {
        const sd = drawOptions.stackDescent;
        ctx.font = 'bold 14px Arial';
        ctx.fillStyle = '#cc5500';
        const label = sd.label || 'Jump to lower level';
        ctx.fillText(label, end.x + 6, end.y - tile_size * 0.6);
        const basePath = drawOptions.basePath;
        if (Array.isArray(basePath) && basePath.length > 1) {
          const baseColors = Array.isArray(drawOptions.basePathColors)
            ? drawOptions.basePathColors
            : null;
          const baseTerrainInfo = drawOptions.baseTerrainInfo;
          const baseTerrain = {};
          if (Array.isArray(baseTerrainInfo)) {
            for (const info of baseTerrainInfo) {
              baseTerrain[info.x + ',' + info.y] = !!info.difficult;
            }
          }
          const indexedBaseTerrain = Array.isArray(baseTerrainInfo)
            && baseTerrainInfo.length === basePath.length;
          const baseTerrainAt = (index) => {
            if (indexedBaseTerrain) return !!baseTerrainInfo[index].difficult;
            const point = basePath[index];
            return !!baseTerrain[point[0] + ',' + point[1]];
          };
          const baseColor = (segmentIndex) => {
            const status = baseColors ? baseColors[segmentIndex - 1] : null;
            if (status === 'dash') return 'yellow';
            if (status === 'unreachable') return 'red';
            return '#cc8800';
          };
          let baseRun = null;
          const flushBase = (run) => {
            if (!run || !run.segments.length) return;
            ctx.strokeStyle = run.color;
            ctx.lineWidth = 4;
            ctx.setLineDash(run.dashed ? [10, 10] : [6, 4]);
            ctx.beginPath();
            for (const segment of run.segments) {
              ctx.moveTo(segment.fx, segment.fy);
              ctx.lineTo(segment.tx, segment.ty);
            }
            ctx.stroke();
          };
          for (let bi = 1; bi < basePath.length; bi++) {
            const c0 = basePath[bi - 1];
            const c1 = basePath[bi];
            const color = baseColor(bi);
            const dashed = baseTerrainAt(bi);
            const key = color + (dashed ? '|dashed' : '|solid');
            if (!baseRun || baseRun.key !== key) {
              flushBase(baseRun);
              baseRun = { key, color, dashed, segments: [] };
            }
            baseRun.segments.push({
              fx: grid.ox + c0[0] * tile_size + half,
              fy: grid.oy + c0[1] * tile_size + half,
              tx: grid.ox + c1[0] * tile_size + half,
              ty: grid.oy + c1[1] * tile_size + half,
            });
          }
          flushBase(baseRun);
        }
      }
    }

    ctx.setLineDash([]);
  },
  toggleBubble: function (bubble) {
    bubble.classList.toggle('minimized');
  },
  dismissBubble: function (bubble) {
    if (!bubble) {
      return;
    }
    if (window.Chat && typeof Chat.dismissConversationBubble === 'function') {
      Chat.dismissConversationBubble(bubble);
      return;
    }
    $(bubble).remove();
  },
  showNoteModal: function (btn) {
    const noteContent = btn.nextElementSibling.innerHTML;
    const name = btn.getAttribute('data-name');
    const label = btn.getAttribute('data-label');
    const noteId = btn.getAttribute('data-note-id');
    const title = label || name || 'Notes';

    $('#noteModalTitle').text(title);
    $('#noteModalContent').html(noteContent);
    $('#noteModal').show();

    // Mark as read
    if (noteId && btn.classList.contains('unread')) {
      btn.classList.remove('unread');
      fetch('/mark_note_read', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ note_id: noteId })
      }).catch(function () {});
    }
  },
  closeNoteModal: function () {
    $('#noteModal').hide();
  },

  // Ensure popover menus always stay on top of other elements
  ensurePopoverMenusOnTop: function () {
    $('.popover-menu:visible, .popover-menu-2:visible').each(function () {
      const $menu = $(this);
      // Force the z-index to be very high to stay above tiles, fog of war, etc.
      $menu.css('z-index', '10001');

      // Also ensure the parent tile doesn't interfere
      const $parentTile = $menu.closest('.tile');
      if ($parentTile.length > 0) {
        // Save original z-index if it exists
        if (!$parentTile.data('original-z-index')) {
          $parentTile.data('original-z-index', $parentTile.css('z-index') || 'auto');
        }
        // Set tile z-index to be just below the menu
        $parentTile.css('z-index', '10000');
      }
    });

    // Debug log when fixing z-index issues
    const visibleMenus = $('.popover-menu:visible, .popover-menu-2:visible').length;
    if (visibleMenus > 0 && console && console.log) {
      console.log('Ensured ' + visibleMenus + ' popover menus stay on top');
    }
  },

  // Utility function to close all interactive UI elements when switching characters
  closeAllInteractiveElements: function () {
    // Close any open action bars/menus
    $(".popover-menu, .popover-menu-2").hide();
    if (typeof window.closeCenterActionBar === 'function') {
      window.closeCenterActionBar();
    } else {
      $('#centerActionBar').hide();
    }

    // Close target selection modal if open
    $('#targetSelectionModal').modal('hide');

    // Hide any other floating UI elements
    $(".add-to-target").hide();
    $('#multi-target-confirm-bar').hide();

    // Clear any highlighted tiles or selections
    $(".highlighted").removeClass("highlighted");
    $(".target-selection, .active-selection").hide();

    // Hide any visible compact die-roll popovers
    if (typeof Utils.closeDieRollPopovers === 'function') {
      Utils.closeDieRollPopovers();
    } else {
      $(".die-roll-component.is-open").removeClass("is-open");
    }

    // Clear any canvas drawings (movement paths, targeting lines, etc.)
    if (typeof globalCanvas !== 'undefined' && globalCanvas && typeof globalCtx !== 'undefined' && globalCtx) {
      globalCtx.clearRect(0, 0, globalCanvas.width, globalCanvas.height);
    }

    // Reset all interactive modes if variables are defined
    if (typeof targetMode !== 'undefined') targetMode = false;
    if (typeof multiTargetMode !== 'undefined') multiTargetMode = false;
    if (typeof moveMode !== 'undefined') moveMode = false;
    if (typeof coneMode !== 'undefined') coneMode = false;

    console.log('Closed all interactive elements for character switch');
  },

  updateMapDisplay: function (data, canvas) {
    const tile_size = parseInt($('.tiles-container').data('tile-size'), 10) || 0;
    const $imageContainer = $("#main-map-area .image-container");
    const imageOffset = data.image_offset_px || [0, 0];
    const offsetX = Number(imageOffset[0]) || 0;
    const offsetY = Number(imageOffset[1]) || 0;

    // Match index.html initial load:
    // - .image-container at (tile_size, tile_size); image_offset is NOT applied here
    // - #tiles-area at -(tile_size + image_offset)
    // The previous formula (-tile_size + offset on tiles, +offset on the container)
    // flipped the sign vs a full page refresh and misaligned maps like basement_2.
    $imageContainer.css({
      height: data.height + 'px',
      top: tile_size + 'px',
      left: tile_size + 'px',
    });

    const $tilesContainer = $("#main-map-area .tiles-container");
    $tilesContainer
      .css({
        position: 'absolute',
        top: (-tile_size - offsetY) + 'px',
        left: (-tile_size - offsetX) + 'px',
        width: data.width + 'px',
        height: data.height + 'px',
      })
      .data({ width: data.width, height: data.height });

    // Do NOT resize or reposition the global overlay canvas here.
    // It's created as a full-viewport fixed canvas in createGlobalCanvas().
    // Changing its size/position during POV switches caused visual artifacts.
    if (canvas && canvas.getContext) {
      try {
        const ctx = canvas.getContext('2d');
        if (ctx) ctx.clearRect(0, 0, canvas.width, canvas.height);
      } catch (e) { /* noop */ }
    }

    // Update background - handle both img and video elements
    const bgSrc = data.background;
    const isVideo = bgSrc && (bgSrc.endsWith('.mp4') || bgSrc.endsWith('.webm'));
    const stretch = !!data.stretch;
    const objectFit = stretch ? 'fill' : 'cover';
    const $existingImg = $imageContainer.find('img.background-image, img').first();
    const $existingVideo = $imageContainer.find('video').first();

    if (isVideo) {
      // New background is video - remove existing img if present, add/update video
      if ($existingImg.length) {
        $existingImg.remove();
      }
      if ($existingVideo.length) {
        // Update existing video source
        $existingVideo.find('source').attr('src', bgSrc);
        $existingVideo[0].load();
        $existingVideo[0].play().catch(() => {});
      } else {
        // Create new video element (insert before tiles-container)
        const $video = $('<video autoplay loop muted playsinline></video>')
          .css({ width: data.width + 'px', height: stretch ? data.height + 'px' : 'inherit', objectFit: objectFit, objectPosition: 'top' })
          .append($('<source>').attr('src', bgSrc).attr('type', 'video/mp4'));
        $imageContainer.find('.tiles-container').before($video);
        $video[0].play().catch(() => {});
      }
    } else {
      // New background is image - remove existing video if present, add/update img
      if ($existingVideo.length) {
        $existingVideo.remove();
      }
      const imgCss = {
        width: data.width + 'px',
        objectFit: objectFit,
        objectPosition: 'top',
        height: stretch ? data.height + 'px' : '',
      };
      if ($existingImg.length) {
        // Update existing image
        $existingImg.attr('src', bgSrc).css(imgCss);
      } else {
        // Create new img element (insert before tiles-container)
        const $img = $('<img class="background-image">')
          .attr('src', bgSrc)
          .css(imgCss);
        $imageContainer.find('.tiles-container').before($img);
      }
    }

    // Update map name in body data
    $('body').attr('data-current-map', data.name);
    $('body').data('current-map', data.name);
  },

  /**
   * Show the DM narration overlay.
   * @param {object} narration  – narration config (on_enter.title, on_enter.text, on_enter.once)
   * @param {string} mapName    – current map name (used as localStorage key when once=true)
   */
  showNarration: function (narration, mapName) {
    if (!narration || !narration.on_enter) return;
    var entry = narration.on_enter;
    if (!entry.text) return;

    // Outcome overlays (TPK / victory) and "once" map narrations should never replay.
    var dedupeKey = null;
    var outcome = entry.outcome || (entry.tpk ? 'tpk' : '');
    if (outcome === 'tpk' || outcome === 'victory' || entry.tpk) {
      dedupeKey = 'narration_outcome_' + outcome + '_' + (entry.title || '');
    } else if (entry.once) {
      dedupeKey = 'narration_shown_' + (mapName || 'default') + '_' + (entry.title || '');
    }
    if (dedupeKey) {
      try {
        if (localStorage.getItem(dedupeKey)) return;
        localStorage.setItem(dedupeKey, '1');
      } catch (e) { /* private browsing / quota — show anyway */ }
    }

    var $overlay = $('#narration-overlay');
    // Outcome-specific styling (e.g. TPK = bloody red title, victory = gold).
    $overlay.removeClass('narration-tpk narration-victory');
    if (entry.tpk || entry.outcome === 'tpk') {
      $overlay.addClass('narration-tpk');
    } else if (entry.outcome === 'victory') {
      $overlay.addClass('narration-victory');
    }
    if (entry.title) {
      $('#narration-title').text(entry.title).show();
      $overlay.find('.narration-divider').show();
    } else {
      $('#narration-title').hide();
      $overlay.find('.narration-divider').hide();
    }
    $('#narration-text').text(entry.text);
    $overlay.css({ display: 'flex', animation: 'narration-fade-in 0.8s ease-out' });

    // Dismiss on click
    $overlay.off('click.narration').on('click.narration', function () {
      $overlay.css('animation', 'narration-fade-out 0.4s ease-in forwards');
      setTimeout(function () { $overlay.hide(); }, 400);
    });
  },

  /**
   * Check narration data from a /switch_map response and show if present.
   */
  checkNarration: function (data) {
    if (data && data.narration) {
      Utils.showNarration(data.narration, data.name);
    }
  },

  parseNpcCr: function (value) {
    if (value === null || value === undefined || value === '') {
      return null;
    }
    if (typeof value === 'number' && isFinite(value)) {
      return value;
    }
    let text = String(value).trim().toLowerCase();
    if (!text || text === 'unknown' || text === 'unrated' || text === 'n/a' || text === '-') {
      return null;
    }
    if (text.indexOf('cr ') === 0) {
      text = text.slice(3).trim();
    }
    const fractions = { '1/8': 0.125, '1/4': 0.25, '1/2': 0.5, '1/16': 0.0625 };
    if (Object.prototype.hasOwnProperty.call(fractions, text)) {
      return fractions[text];
    }
    const numeric = parseFloat(text);
    return isNaN(numeric) ? null : numeric;
  },

  formatNpcCrLabel: function (value) {
    const numeric = Utils.parseNpcCr(value);
    if (numeric === null) {
      return 'Unrated';
    }
    const named = { 0: 'CR 0', 0.125: 'CR 1/8', 0.25: 'CR 1/4', 0.5: 'CR 1/2' };
    if (Object.prototype.hasOwnProperty.call(named, numeric)) {
      return named[numeric];
    }
    if (numeric === Math.floor(numeric)) {
      return 'CR ' + numeric;
    }
    return 'CR ' + numeric;
  },

  npcCrSortValue: function (value) {
    const numeric = Utils.parseNpcCr(value);
    return numeric === null ? 10000 : numeric;
  },

  npcSpawnerSearchHaystack: function (npc) {
    const parts = [
      npc && npc.name,
      npc && npc.id,
      npc && npc.type,
      npc && npc.size,
      npc && npc.cr,
      npc && npc.cr_label,
      npc && npc.unique ? 'unique named' : '',
      npc && npc.on_map ? ('on ' + npc.on_map) : '',
    ];
    return parts.join(' ').toLowerCase();
  },

  groupNpcsByCr: function (npcs) {
    const buckets = new Map();
    (npcs || []).forEach((npc) => {
      const label = (npc && npc.cr_label) || Utils.formatNpcCrLabel(npc && npc.cr);
      const sort = (npc && typeof npc.cr_sort === 'number')
        ? npc.cr_sort
        : Utils.npcCrSortValue(npc && npc.cr);
      if (!buckets.has(label)) {
        buckets.set(label, { label: label, sort: sort, npcs: [] });
      }
      buckets.get(label).npcs.push(npc);
    });
    return Array.from(buckets.values()).sort((a, b) => {
      if (a.sort !== b.sort) {
        return a.sort - b.sort;
      }
      return String(a.label).localeCompare(String(b.label));
    });
  },

  applyNpcSpawnerSearch: function (searchTerm, root) {
    const term = String(searchTerm || '').toLowerCase().trim();
    const searching = term.length > 0;
    let list = null;
    if (root && root.jquery && root.length) {
      list = root[0];
    } else if (root && root.nodeType === 1) {
      list = root;
    } else if (typeof root === 'string' && document && document.querySelector) {
      list = document.querySelector(root);
    } else if (document && document.getElementById) {
      list = document.getElementById('npc-list');
    }
    if (!list) {
      return;
    }
    list.querySelectorAll('.npc-cr-group').forEach((group) => {
      const groupHay = String(group.getAttribute('data-cr-label') || '').toLowerCase();
      const groupMatch = searching && groupHay.indexOf(term) !== -1;
      let visible = 0;
      group.querySelectorAll('.npc-item').forEach((item) => {
        const hay = String(item.getAttribute('data-search') || item.textContent || '').toLowerCase();
        const match = !searching || groupMatch || hay.indexOf(term) !== -1;
        item.style.display = match ? '' : 'none';
        if (match) {
          visible += 1;
        }
      });
      group.style.display = visible > 0 ? '' : 'none';
      if (searching) {
        if (visible > 0) {
          group.classList.remove('collapsed');
        }
      } else {
        const userCollapsed = group.getAttribute('data-user-collapsed') === '1';
        group.classList.toggle('collapsed', userCollapsed);
      }
    });
  }
};

$(document).ready(function () {
  // ...existing code...
  if (Utils.autoInsertDieRoll) { Utils.autoInsertDieRoll(); }
  if (Utils.initDieRollComponent) { Utils.initDieRollComponent(); }

  // Show initial narration if the server provided one
  if (window._initialNarration) {
    var mapName = $('body').attr('data-current-map') || '';
    Utils.showNarration(window._initialNarration, mapName);
  }

  // Ensure popover menus stay on top when page loads
  if (Utils.ensurePopoverMenusOnTop) {
    Utils.ensurePopoverMenusOnTop();

    // Also set up a periodic check to maintain z-index (every 2 seconds)
    setInterval(function () {
      if ($('.popover-menu:visible, .popover-menu-2:visible').length > 0) {
        Utils.ensurePopoverMenusOnTop();
      }
    }, 2000);
  }
});
