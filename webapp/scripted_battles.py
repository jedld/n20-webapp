"""Webapp wiring for map/campaign battle scripts (docs/BATTLE_SCRIPTS.md).

Responsibilities:

* ``maybe_start_scripted_battles(game)`` — at campaign boot (and any time the
  DM asks), arm every active map whose ``battle_script.trigger`` is
  ``on_map_load``: build the battle from the map's placed entities (human
  players keep their WebControllers, NPCs follow ``combat.controller``), roll
  initiative and run the ``on_battle_start`` steps.
* ``finish_scripted_battle(game, battle)`` — called from
  ``GameManagement.end_current_battle`` to run the ``on_battle_end`` steps and
  clear the active-script pointer.
* ``battle_script_status`` / ``run_battle_script`` — DM/MCP visibility and a
  manual (re-)run of a script.
"""

from __future__ import annotations

import logging
from typing import Optional

from natural20.player_character import PlayerCharacter
from natural20.scripting import (
    battle_script_for_map,
    clear_active_script,
    get_active_script,
    has_script_run,
    mark_script_run,
    reset_script_run,
    script_id,
    script_is_once,
    set_active_script,
)
from natural20.scripting.runner import scripted_combatants, start_scripted_battle
from natural20.scripting.steps import execute_steps

logger = logging.getLogger(__name__)


def battle_script_status(game) -> list:
    """One row per map that carries a battle script."""
    session = game.game_session
    rows = []
    for name, battle_map in (getattr(game, 'maps', None) or {}).items():
        script = battle_script_for_map(session, battle_map)
        if not script:
            continue
        sid = script_id(script, battle_map)
        rows.append({
            'id': sid,
            'map': name,
            'trigger': str(script.get('trigger') or 'on_map_load'),
            'once': script_is_once(script),
            'has_run': has_script_run(session, sid),
            'active': (get_active_script(session) or {}).get('id') == sid,
            'combatants': len(scripted_combatants(battle_map, script.get('combat'))),
        })
    return rows


def _controller_for(game, entity, default_kind: Optional[str]):
    """Combat controller for a scripted combatant.

    Human-controlled player characters always keep their WebControllers (so
    people can act on their turns). NPCs follow the script's
    ``combat.controller`` default when given, else the campaign default.
    """
    if isinstance(entity, PlayerCharacter):
        controller = game.build_combat_controller_for_entity(entity)
        if controller is not None:
            return controller
    if default_kind:
        kind = str(default_kind).lower()
        if kind == 'ai':
            from natural20.generic_controller import GenericController
            return GenericController(game.game_session)
        built = game.build_combat_controller_for_entity(entity, kind)
        if built is not None:
            return built
    return game.build_combat_controller_for_entity(entity)


def start_battle_script(game, battle_map, script, *, force: bool = False,
                        map_name: Optional[str] = None):
    """Run one map's battle script now. Returns the Battle or None.

    ``map_name`` is the key of ``battle_map`` in ``game.maps`` (used to find
    the map again when the script's battle ends); it defaults to the map's
    own ``name`` attribute.
    """
    session = game.game_session
    sid = script_id(script, battle_map)
    if game.get_current_battle() is not None:
        raise ValueError('A battle is already active; end it first.')
    if has_script_run(session, sid) and script_is_once(script) and not force:
        return None
    combatants = scripted_combatants(battle_map, script.get('combat'))
    if not combatants:
        logger.info('battle script %s: no combatants on map %s', sid, battle_map.name)
        return None

    default_kind = (script.get('combat') or {}).get('controller')
    battle = start_scripted_battle(
        session,
        battle_map,
        script,
        controller_for=lambda entity: _controller_for(game, entity, default_kind),
        animation_log_enabled=True,
    )
    mark_script_run(session, sid, battle_map)
    set_active_script(session, {'id': sid,
                                'map': map_name or getattr(battle_map, 'name', None)})
    game.set_current_battle(battle)
    try:
        game.play_battle_music(battle)
    except Exception:
        pass
    game.schedule_game_loop(battle_start=True)
    logger.info('battle script %s started on map %s (%d combatants)',
                sid, getattr(battle_map, 'name', '?'), len(combatants))
    return battle


def maybe_start_scripted_battles(game) -> list:
    """Auto-arm every ``trigger: on_map_load`` script with pending runs."""
    session = game.game_session
    if game.get_current_battle() is not None:
        return []
    started = []
    for name, battle_map in list((getattr(game, 'maps', None) or {}).items()):
        script = battle_script_for_map(session, battle_map)
        if not script:
            continue
        if str(script.get('trigger') or 'on_map_load').lower() != 'on_map_load':
            continue
        sid = script_id(script, battle_map)
        if has_script_run(session, sid) and script_is_once(script):
            continue
        try:
            battle = start_battle_script(game, battle_map, script, map_name=name)
        except Exception:
            logger.exception('battle script %s failed to start', sid)
            continue
        if battle is not None:
            started.append(sid)
            break  # one battle at a time
    return started


def battle_scripts_auto_arm_allowed() -> bool:
    """False while the campaign is being authored, so opening the VTT does
    not start the scripted battle.

    True when the app was NOT started with ``--edit`` (``EDIT_MODE`` config)
    and the connecting session does not currently have campaign edit mode
    enabled. The DM can still run scripts manually (DM Console > Battle
    Scripts tab, MCP ``dm.battle_script op=run``)."""
    try:
        from .blueprints.helpers.runtime_state import get_app, get_edit_mode
        if get_app().config.get('EDIT_MODE'):
            return False
        return not get_edit_mode()
    except Exception:
        return True


def arm_battle_scripts(game) -> list:
    """One-shot auto-arm of ``on_map_load`` scripts (idempotent per process).

    Callers gate on :func:`battle_scripts_auto_arm_allowed`; while editing,
    the flag is left unset so the scripts arm on the first non-edit connect
    or when the DM turns edit mode off."""
    if getattr(game, '_battle_scripts_armed', False):
        return []
    game._battle_scripts_armed = True
    return maybe_start_scripted_battles(game)


def finish_scripted_battle(game, battle) -> None:
    """Run ``on_battle_end`` steps for the active scripted battle."""
    session = game.game_session
    active = get_active_script(session)
    if not active:
        return
    clear_active_script(session)
    maps = getattr(game, 'maps', None) or {}
    battle_map = maps.get(active.get('map'))
    if battle_map is None:
        # The pointer may hold the map's own name; fall back to the battle's map.
        battle_map = next((m for m in maps.values() if m is battle.map), None)
    if battle_map is None:
        return
    script = battle_script_for_map(session, battle_map)
    if not script or not script.get('on_battle_end'):
        return
    try:
        execute_steps(script.get('on_battle_end'), battle=battle,
                      session=session, battle_map=battle_map)
    except Exception:
        logger.exception('battle script %s on_battle_end steps failed',
                         active.get('id'))


def run_battle_script(game, *, map_name: Optional[str] = None,
                      sid: Optional[str] = None, force: bool = True):
    """Manual DM/MCP run (``trigger: manual`` scripts or a forced re-run)."""
    session = game.game_session
    for name, battle_map in (getattr(game, 'maps', None) or {}).items():
        script = battle_script_for_map(session, battle_map)
        if not script:
            continue
        this_id = script_id(script, battle_map)
        if map_name and name != map_name:
            continue
        if sid and this_id != sid:
            continue
        if force and script_is_once(script):
            reset_script_run(session, this_id)
        return start_battle_script(game, battle_map, script, force=force, map_name=name)
    raise ValueError(f'No battle script found (map={map_name!r}, id={sid!r})')
