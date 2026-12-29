"""Navigation blueprint — index, map switching, pathfinding, and map tile updates.

Extracted from webapp/app.py.
Routes: /, /command, /reload_map, /response, /focus, /switch_map,
        /path, /path/cost_map, /jump_info, /refresh-portraits,
        /update, /map_state, /mark_note_read, /action-bar/preferences,
        /party/invite, /party/sidekick_follow
"""
import json
import os
import random
import threading
import time
from pathlib import Path
from collections import OrderedDict

import yaml

# Timing instrumentation toggle — set N20_DEBUG_TIMING=1 to log per-step timings.
_DEBUG_TIMING = bool(int(os.environ.get('N20_DEBUG_TIMING', '0')))


def _timing_log(msg):
    """Emit a timing log line when N20_DEBUG_TIMING=1."""
    if _DEBUG_TIMING:
        try:
            from .helpers.runtime_state import get_logger
            logger = get_logger()
            logger.warning(f"[timing] {msg}")
        except Exception:
            pass

from flask import (
    Blueprint,
    request,
    jsonify,
    session,
    redirect,
    url_for,
    render_template,
    make_response,
)

from natural20.ai.path_compute import PathCompute
from natural20.ai.pathfinding_cost_map import build_pathfinding_snapshot
from natural20.utils.movement import (
    Movement,
    compute_actual_moves,
    movement_budget_grids,
)
from natural20.player_character import PlayerCharacter
from webapp.pov_utils import build_portrait_render_context, dm_pov_portrait_entities
from natural20.web.json_renderer import JsonRenderer
from natural20.web.map_state import build_map_state
from natural20.web.stack_renderer import build_stack_render_layers, stack_for_map, stack_floors_for_ui, annotate_base_tiles_with_stack_overlay_entities

from .helpers.auth_utils import logged_in, session_username, user_role
from .helpers.pvp import pvp_team_config
from .helpers.map_sets import map_sets_payload
from .helpers.runtime_state import (
    get_current_game,
    get_game_session,
    get_socketio,
    get_controllers,
    get_active_effects,
    get_active_effects_map,
    get_level,
    get_title,
    get_logger,
    get_builder_only_mode,
    get_edit_mode,
    get_logins,
    get_tile_px,
    get_map_padding,
)
from .helpers.special_effects import (
    special_effects_enabled,
    map_default_effect_payloads,
    has_enabled_effect_payloads,
)
from .helpers.template_globals import (
    controller_of,
    entities_controlled_by,
    visible_log_entries_for_username,
    visible_log_messages_for_username,
)

navigation_bp = Blueprint('navigation', __name__)


def _action_bar_profile_path(entity_uid):
    """Find the campaign-local character sheet for a persistent loadout."""
    root = Path(get_game_session().root_path).resolve()
    characters_root = root / 'characters'
    if not characters_root.is_dir():
        return None
    for path in characters_root.glob('*.yml'):
        try:
            data = yaml.safe_load(path.read_text(encoding='utf-8')) or {}
        except (OSError, yaml.YAMLError):
            continue
        if str(data.get('entity_uid') or path.stem) == str(entity_uid):
            return path
    return None


def _sanitize_action_bar_config(payload):
    """Keep the profile field small and limited to action-bar preferences."""
    if not isinstance(payload, dict):
        raise ValueError('action_bar must be an object')
    result = {}
    for key in ('default_tab',):
        value = payload.get(key)
        if value is not None:
            result[key] = str(value)[:32]
    for key in ('favorites', 'common_action_types', 'tab_order'):
        value = payload.get(key)
        if value is not None:
            if not isinstance(value, list) or len(value) > 200:
                raise ValueError(f'{key} must be a list')
            result[key] = [str(item)[:240] for item in value]
    button_order = payload.get('button_order')
    if button_order is not None:
        if not isinstance(button_order, dict) or len(button_order) > 20:
            raise ValueError('button_order must be an object')
        result['button_order'] = {}
        for tab, descriptors in button_order.items():
            if not isinstance(descriptors, list) or len(descriptors) > 200:
                raise ValueError('button_order entries must be lists')
            result['button_order'][str(tab)[:32]] = [str(item)[:1000] for item in descriptors]
    return result


@navigation_bp.route('/action-bar/preferences', methods=['POST'])
def save_action_bar_preferences():
    if not session.get('username'):
        return jsonify(error='Not logged in'), 401
    payload = request.get_json(silent=True) or {}
    entity_uid = str(payload.get('entity_uid') or '').strip()
    if not entity_uid:
        return jsonify(error='entity_uid is required'), 400
    username = session['username']
    if 'dm' not in user_role() and not controller_of(entity_uid, username):
        return jsonify(error='Forbidden'), 403

    entity = get_current_game().get_entity_by_uid(entity_uid)
    if entity is None or not isinstance(getattr(entity, 'properties', None), dict):
        return jsonify(error='Character not found'), 404
    try:
        updates = _sanitize_action_bar_config(payload.get('action_bar'))
    except ValueError as exc:
        return jsonify(error=str(exc)), 400

    profile_path = _action_bar_profile_path(entity_uid)
    if profile_path is None:
        return jsonify(error='Character profile is not campaign-local'), 409
    try:
        document = yaml.safe_load(profile_path.read_text(encoding='utf-8')) or {}
        current = document.get('action_bar') or {}
        if not isinstance(current, dict):
            current = {}
        current.update(updates)
        document['action_bar'] = current
        profile_path.write_text(
            yaml.safe_dump(document, sort_keys=False, allow_unicode=True),
            encoding='utf-8',
        )
    except (OSError, yaml.YAMLError) as exc:
        get_logger().exception('Failed to save action-bar preferences for %s', entity_uid)
        return jsonify(error=f'Failed to save action-bar preferences: {exc}'), 500

    entity.properties['action_bar'] = current
    return jsonify(status='ok', action_bar=current)

# In-process per-user LRU cache for /path responses; bounded to keep memory
# flat under sustained mouse hover.
_PATH_RESPONSE_CACHE = {}
_PATH_RESPONSE_CACHE_LIMIT = 256

# Per-user /update HTML cache keyed by render epoch and POV context.
_UPDATE_RESPONSE_CACHE = {}
_UPDATE_RESPONSE_CACHE_LIMIT = 16
_UPDATE_CACHE_LOCK = threading.Lock()
_UPDATE_INFLIGHT = {}

# Global LRU cache for expensive /path/cost_map snapshots.
_COST_MAP_SNAPSHOT_CACHE = OrderedDict()
_COST_MAP_SNAPSHOT_CACHE_LIMIT = 64
_COST_MAP_CACHE_LOCK = threading.Lock()
_COST_MAP_INFLIGHT = {}


def _exploration_move_budget_squares(battle_map) -> int:
    """Grid-square budget used for out-of-combat MoveAction / path cost."""
    try:
        width, height = battle_map.size
    except Exception:
        return 64
    return int((int(width) + int(height)) * 4)


def _path_response_movement_cost(
    battle_map, entity, path, battle, *, can_move: bool, exploration: bool,
    available_movement=None,
):
    """Return Movement cost accounting that matches pathfinding + commit rules.

    In combat, budget is remaining battle movement. In exploration, A* and
    MoveAction are uncapped (aside from speed==0), so cost accounting must use
    the same large budget — otherwise long previews report budget<0 and the UI
    drops a path the server will still execute. ``available_movement`` lets the
    preview use the reaction-step budget as well as the entity's normal budget.
    """
    if not path:
        return Movement.empty()
    if not can_move:
        return Movement([], 0, [], [], [], [], [], 0, 0, 'cannot_move')
    if exploration or not (battle and entity in getattr(battle, 'entities', {})):
        budget = _exploration_move_budget_squares(battle_map)
        return compute_actual_moves(
            entity,
            path,
            battle_map,
            battle,
            budget,
            test_placement=False,
        )
    if available_movement is None:
        available_movement = entity.available_movement(battle)
    return compute_actual_moves(
        entity,
        path,
        battle_map,
        battle,
        movement_budget_grids(available_movement, battle_map),
        test_placement=False,
    )


def _path_dash_movement(entity, battle):
    """Extra feet of movement available from Dash actions this turn.

    The normal action and a bonus action can each grant one Speed of movement.
    Step of the Wind is another bonus-action Dash, so it shares the bonus-action
    slot rather than adding a second one. Out-of-turn previews never advertise
    a Dash that the creature could not take.
    """
    if not battle or entity not in getattr(battle, 'entities', {}):
        return 0
    current_turn = getattr(battle, 'current_turn', None)
    if callable(current_turn):
        try:
            if current_turn() is not entity:
                return 0
        except Exception:
            return 0
    try:
        speed = entity.speed()
    except Exception:
        return 0
    if not speed or speed <= 0:
        return 0

    try:
        # A grappled creature cannot use Dash to escape the grapple: the
        # engine keeps its available movement at zero until it is released.
        if entity.unconscious() or entity.grappled():
            return 0
    except Exception:
        pass

    from natural20.actions.dash import DashAction, DashBonusAction

    def resource_count(method):
        try:
            return max(0, int(method(battle) or 0))
        except Exception:
            return 0

    action_slots = resource_count(entity.total_actions)
    bonus_slots = resource_count(entity.total_bonus_actions)
    action_dash = False
    bonus_dash = False
    try:
        action_dash = action_slots > 0 and bool(DashAction.can(entity, battle))
    except Exception:
        pass
    try:
        bonus_dash = bonus_slots > 0 and bool(DashBonusAction.can(entity, battle))
    except Exception:
        pass
    if not bonus_dash:
        try:
            from natural20.actions.step_of_the_wind_action import StepOfTheWindAction
            bonus_dash = bonus_slots > 0 and bool(StepOfTheWindAction.can(entity, battle))
        except Exception:
            pass
    # Action Surge and Haste can provide more than one action slot. Count the
    # actual remaining slots rather than collapsing them to a single boolean.
    return speed * ((action_slots if action_dash else 0) + (bonus_slots if bonus_dash else 0))


def _path_preview_colors(
    battle_map, entity, path, battle, *, available_movement, dash_movement,
    exploration, can_move=None, movement_result=None,
):
    """Classify path segments as normal movement, Dash, or over budget.

    ``compute_actual_moves`` already owns difficult terrain, climbing, prone,
    squeezing, grappling and jump costs. Running it at the normal and
    normal-plus-Dash budgets gives us the exact prefix reachable with each
    budget without duplicating those rules in the web layer.
    """
    if not path:
        return []
    segment_count = max(0, len(path) - 1)
    if can_move is False:
        return ['unreachable'] * segment_count
    if exploration or not (battle and entity in getattr(battle, 'entities', {})):
        # Exploration has an uncapped movement pool, but blocked terrain and
        # other impediments still matter.  Use the same cost engine as the
        # response cost so a blocked suffix is red rather than a green route
        # that the submission guard rejects.
        result = movement_result
        if result is None:
            result = compute_actual_moves(
                entity,
                path,
                battle_map,
                battle,
                _exploration_move_budget_squares(battle_map),
                test_placement=False,
            )
        if result.impediment is None:
            return ['normal'] * segment_count
        normal_steps = max(0, len(result.movement) - 1)
        return [
            'normal' if index <= normal_steps else 'unreachable'
            for index in range(1, len(path))
        ]

    # Keep the pools in feet until both normal and potential Dash movement
    # are combined; Dash adds Speed to the same movement pool.  Convert the
    # resulting pool to whole grids with the map's actual grid size.
    normal_budget_feet = max(0, available_movement or 0)
    total_budget_feet = normal_budget_feet + max(0, dash_movement or 0)
    normal_budget = movement_budget_grids(normal_budget_feet, battle_map)
    total_budget = movement_budget_grids(total_budget_feet, battle_map)

    def reachable_steps(movement_budget):
        result = compute_actual_moves(
            entity,
            path,
            battle_map,
            battle,
            movement_budget,
            test_placement=False,
        )
        if result.impediment is None:
            return segment_count
        return max(0, len(result.movement) - 1)

    normal_steps = reachable_steps(normal_budget)
    dash_steps = (
        reachable_steps(total_budget) if total_budget > normal_budget else normal_steps
    )
    colors = []
    for index in range(1, len(path)):
        if index <= normal_steps:
            colors.append('normal')
        elif index <= dash_steps:
            colors.append('dash')
        else:
            colors.append('unreachable')
    return colors


def _stack_path_preview_metadata(
    battle_map, target_map, entity, battle, stack_plan, accumulated_path, *,
    available_movement, dash_movement, can_move, exploration,
    cache_namespace=None,
):
    """Add budget colors and submission status to a stack-descent plan.

    A descent has two A* segments plus a vertical movement cost. Color the
    overlay route normally, then classify the lower-floor route using the
    movement left after the overlay and descent. ``reachable`` always describes
    the entire route with the *current* (non-Dash) movement budget. The planner's
    cost is recomputed here because reaction-step movement can supply a larger
    budget than the entity's ordinary turn budget.
    """
    overlay_path = list(stack_plan.get('path') or [])
    descent = stack_plan.get('stack_descent') or {}
    base_path = list(descent.get('base_path') or [])
    accumulated = list(accumulated_path or [])
    if accumulated:
        overlay_full = accumulated + (overlay_path[1:] if overlay_path else [])
    else:
        overlay_full = overlay_path

    terrain_info = _path_terrain_info(
        battle_map, entity, battle, overlay_full, cache_namespace=cache_namespace,
    )
    base_terrain_info = _path_terrain_info(
        target_map, entity, battle, base_path, cache_namespace=cache_namespace,
    ) if base_path else []

    in_combat = bool(battle and entity in getattr(battle, 'entities', {}))
    exploration = not in_combat
    # A large internal budget lets us measure the complete route without
    # truncating it. Exploration uses the same bounded pool as MoveAction so
    # blocked/over-budget suffixes are colored from the real impediment.
    uncapped_budget = (
        _exploration_move_budget_squares(battle_map) if exploration
        else 1_000_000_000
    )
    overlay_result = compute_actual_moves(
        entity, overlay_full, battle_map, battle, uncapped_budget,
        test_placement=False,
    )
    base_result = compute_actual_moves(
        entity, base_path, target_map, battle, uncapped_budget,
        test_placement=False,
    )
    overlay_spent = max(0, overlay_result.original_budget - overlay_result.budget)
    base_spent = max(0, base_result.original_budget - base_result.budget)
    vertical_cost = int(descent.get('vertical_cost_grids') or 0)
    overlay_valid = overlay_result.impediment is None
    placeable = bool(stack_plan.get('placeable', False))

    path_colors = _path_preview_colors(
        battle_map,
        entity,
        overlay_full,
        battle,
        available_movement=available_movement,
        dash_movement=dash_movement,
        exploration=exploration,
        can_move=can_move,
        movement_result=overlay_result if exploration else None,
    )

    if exploration or not in_combat:
        exploration_budget = _exploration_move_budget_squares(battle_map)
        # Color the lower route from the budget left after the overlay and
        # vertical descent, not from a fresh full pool. This preserves blocked
        # suffixes and makes the final reachability flag agree with execution.
        remaining_base_budget = exploration_budget - overlay_spent - vertical_cost
        base_color_result = compute_actual_moves(
            entity,
            base_path,
            target_map,
            battle,
            max(0, remaining_base_budget),
            test_placement=False,
        )
        base_colors = _path_preview_colors(
            target_map,
            entity,
            base_path,
            battle,
            available_movement=None,
            dash_movement=0,
            exploration=True,
            can_move=can_move,
            movement_result=base_color_result,
        )
        combined_spent = overlay_spent + vertical_cost + base_spent
        route_impediment = overlay_result.impediment or base_result.impediment
        if route_impediment is None and combined_spent > exploration_budget:
            route_impediment = 'movement_budget'
        cost = dict(stack_plan.get('cost') or {})
        cost.update({
            'original_budget': exploration_budget,
            'budget': exploration_budget - combined_spent,
            'impediment': route_impediment,
        })
        stack_plan['cost'] = cost
        return {
            'path_colors': path_colors,
            'base_path_colors': base_colors,
            'dash_movement': 0,
            'can_move': can_move,
            'reachable': bool(
                can_move and placeable and route_impediment is None
            ),
            'terrain_info': terrain_info,
            'base_terrain_info': base_terrain_info,
        }

    normal_budget_feet = max(0, available_movement or 0)
    total_budget_feet = normal_budget_feet + max(0, dash_movement or 0)
    normal_budget = movement_budget_grids(normal_budget_feet, battle_map)
    total_budget = movement_budget_grids(total_budget_feet, battle_map)

    def reachable_steps(path, map_, budget):
        if not overlay_valid or not path:
            return 0
        result = compute_actual_moves(
            entity,
            path,
            map_,
            battle,
            max(0, budget),
            test_placement=False,
        )
        if result.impediment is None:
            return len(path) - 1
        return max(0, len(result.movement) - 1)

    base_normal_steps = reachable_steps(
        base_path, target_map, normal_budget - overlay_spent - vertical_cost,
    )
    base_dash_steps = (
        reachable_steps(
            base_path, target_map, total_budget - overlay_spent - vertical_cost,
        )
        if total_budget > normal_budget else base_normal_steps
    )
    base_colors = []
    for index in range(1, len(base_path)):
        if index <= base_normal_steps:
            base_colors.append('normal')
        elif index <= base_dash_steps:
            base_colors.append('dash')
        else:
            base_colors.append('unreachable')

    total_spent = overlay_spent + vertical_cost + base_spent
    route_impediment = overlay_result.impediment or base_result.impediment
    if route_impediment is None and total_spent > normal_budget + 1e-9:
        route_impediment = 'movement_budget'
    if route_impediment is None and not can_move:
        route_impediment = 'cannot_move'
    reachable = bool(can_move and placeable and route_impediment is None)

    # Keep the existing response shape, but make its cost agree with the
    # adjusted (possibly reaction-step) budget used for colors and reachability.
    cost = dict(stack_plan.get('cost') or {})
    cost.update({
        'original_budget': normal_budget,
        'budget': normal_budget - total_spent,
        'impediment': route_impediment,
    })
    stack_plan['cost'] = cost
    return {
        'path_colors': path_colors,
        'base_path_colors': base_colors,
        'dash_movement': dash_movement,
        'can_move': can_move,
        'reachable': reachable,
        'terrain_info': terrain_info,
        'base_terrain_info': base_terrain_info,
    }


# Memoize a per-(map, entity, battle) difficult-terrain lookup.
_DIFFICULT_TERRAIN_CACHE = {}

eval_context = {}


def _battle_map_for_render(current_game, username, *, is_dm=False):
    """Map used for tile rendering — follows the user's active map view."""
    return current_game.get_map_for_user(username)


def _sync_stack_pov_to_view_map(current_game, battle_map, pov_entities):
    """Never relocate POV tokens to match the viewed floor — only the camera may change."""
    return


def _stack_composite_mode(stack_layers):
    return bool(stack_layers and stack_layers.get('composite_mode'))


def _stack_underlay_mode(stack_layers):
    """Legacy alias — composite upstairs view."""
    return _stack_composite_mode(stack_layers)


def _stack_floors_for_user(session, battle_map):
    stack = stack_for_map(session, battle_map)
    return stack_floors_for_ui(stack)


def _json_renderer(battle_map, battle, padding, logger=None):
    return JsonRenderer(
        battle_map,
        battle,
        padding=padding,
        logger=logger,
        reveal_all_notes=bool(get_edit_mode()),
    )


def _premark_tiles_for_template(my_2d_array):
    """Fast-path simple tile markup (helpers.tile_markup) for map.html."""
    try:
        from .helpers.tile_markup import premark_simple_tiles
        from .helpers.campaign_config import highlight_doors_enabled
        from .helpers.runtime_state import get_index_data
        try:
            index_data = get_index_data() or {}
        except Exception:
            index_data = {}
        premark_simple_tiles(
            my_2d_array, get_tile_px(),
            highlight_doors=highlight_doors_enabled(index_data),
        )
    except Exception:
        # Purely an optimization: on any error every tile keeps the full
        # Jinja path.
        pass


def _render_tiles_for_user(current_game, battle_map, battle, map_padding, pov_entities, logger=None, metrics=None):
    """Return (stack_layers dict|None, tiles list for template)."""
    _t0 = time.perf_counter()
    session = current_game.game_session
    if metrics is None:
        metrics = {}
    stack = stack_for_map(session, battle_map)
    metrics['stack_lookup_ms'] = (time.perf_counter() - _t0) * 1000.0
    if stack is not None:
        floor = stack.floor_for_map(battle_map.name)
        if floor is not None and floor.is_base:
            _t_render = time.perf_counter()
            renderer = _json_renderer(battle_map, battle, map_padding, logger=logger)
            tiles = renderer.render(entity_pov=pov_entities)
            metrics['json_render_ms'] = (time.perf_counter() - _t_render) * 1000.0
            _t_annotate = time.perf_counter()
            annotate_base_tiles_with_stack_overlay_entities(
                stack, tiles, battle, pov_entities, battle_map,
            )
            metrics['annotate_overlay_ms'] = (time.perf_counter() - _t_annotate) * 1000.0
            stack_layers = {
                'id': stack.id,
                'floors': stack_floors_for_ui(stack),
                'active_map': battle_map.name,
                'composite_mode': False,
            }
            metrics['render_mode'] = 'stack_base'
            metrics['tiles_rendered'] = len(tiles) if isinstance(tiles, list) else None
            _premark_tiles_for_template([tiles])
            return stack_layers, [tiles]
        _t_layers = time.perf_counter()
        stack_layers = build_stack_render_layers(
            session, battle_map, battle, padding=map_padding, entity_pov=pov_entities,
            reveal_all_notes=bool(get_edit_mode()),
        )
        metrics['stack_layers_ms'] = (time.perf_counter() - _t_layers) * 1000.0
        if stack_layers and stack_layers.get('composite_mode'):
            stack_layers['floors'] = stack_floors_for_ui(stack)
            base_layer = stack_layers['layers'][0]
            metrics['render_mode'] = 'stack_composite'
            metrics['tiles_rendered'] = len(base_layer.get('tiles') or [])
            _premark_tiles_for_template([base_layer['tiles']])
            return stack_layers, [base_layer['tiles']]
    _t_plain = time.perf_counter()
    renderer = _json_renderer(battle_map, battle, map_padding, logger=logger)
    tiles = renderer.render(entity_pov=pov_entities)
    metrics['json_render_ms'] = (time.perf_counter() - _t_plain) * 1000.0
    metrics['render_mode'] = 'plain'
    metrics['tiles_rendered'] = len(tiles) if isinstance(tiles, list) else None
    _premark_tiles_for_template([tiles])
    return None, [tiles]


def _stack_display_map(current_game, battle_map):
    """When compositing an overlay, canvas size matches the base map."""
    stack = stack_for_map(current_game.game_session, battle_map)
    if stack is not None:
        floor = stack.floor_for_map(battle_map.name)
        if floor is not None and not floor.is_base:
            base = next((f for f in stack.floors if f.is_base), None)
            if base is not None:
                return base.map
    return battle_map


def _background_for_stack_view(current_game, username, battle_map, display_map, stack_composite):
    """Base-map background when compositing; otherwise the active map background."""
    if stack_composite and display_map is not battle_map:
        try:
            state = current_game.get_time_of_day_state() if hasattr(current_game, 'get_time_of_day_state') else None
            if state is not None:
                filename = display_map.background_image_for_time_of_day(state)
                if filename:
                    return f'maps/{filename}'
        except Exception:
            pass
        try:
            filename = display_map.background_image()
            if filename:
                return f'maps/{filename}'
        except Exception:
            pass
        return f'maps/{display_map.name}.png'
    return current_game.get_background_image_for_user(username)


def _difficult_terrain_lookup(battle_map, entity, battle, cache_namespace=None):
    """Return a memoized ``(x, y, from_pos) -> bool`` terrain lookup.

    ``cache_namespace`` includes the render epoch and battle turn state at the
    route call site, so dynamic terrain cannot leave stale dashed/solid styling
    in a cached preview. Directional objects use ``from_pos`` just like the
    authoritative movement-cost calculation.
    """
    entity_uid = None
    try:
        eu = getattr(entity, 'entity_uid', None)
        entity_uid = eu() if callable(eu) else eu
    except Exception:
        entity_uid = None
    key = (id(battle_map), entity_uid, id(battle), cache_namespace)
    bucket = _DIFFICULT_TERRAIN_CACHE.get(key)
    if bucket is None:
        bucket = {}
        if len(_DIFFICULT_TERRAIN_CACHE) > 32:
            _DIFFICULT_TERRAIN_CACHE.clear()
        _DIFFICULT_TERRAIN_CACHE[key] = bucket

    def _lookup(x, y, from_pos=None):
        origin = tuple(from_pos) if from_pos is not None else None
        k = (x, y, origin)
        v = bucket.get(k)
        if v is None:
            try:
                v = bool(battle_map.difficult_terrain(
                    entity, x, y, battle, from_pos=from_pos,
                ))
            except TypeError:
                # Keep small map doubles and older map implementations usable.
                v = bool(battle_map.difficult_terrain(entity, x, y, battle))
            bucket[k] = v
        return v

    return _lookup


def _path_step_elevation(battle_map, entity, from_sq, to_sq):
    """Per-step elevation classification for /path terrain_info.

    Returns None when the edge has no elevation relevance, otherwise a dict
    with 'elevation' ('step' | 'climb' | 'blocked'), a signed 'elevation_ft'
    delta, and (for climbs) 'climb_cost_grids'.
    """
    if not hasattr(battle_map, 'elevation_traverse'):
        return None
    try:
        verdict = battle_map.elevation_traverse(from_sq, to_sq, entity)
        if verdict == 'none':
            return None
        delta_ft = (
            battle_map.elevation_ft_at(to_sq[0], to_sq[1])
            - battle_map.elevation_ft_at(from_sq[0], from_sq[1])
        )
    except Exception:
        return None
    if verdict == 'free' and abs(delta_ft) < 0.01:
        return None
    info = {
        'elevation': 'climb' if verdict == 'climb' else ('blocked' if verdict == 'blocked' else 'step'),
        'elevation_ft': round(float(delta_ft), 2),
    }
    if verdict == 'climb':
        try:
            info['climb_cost_grids'] = round(
                float(battle_map.elevation_climb_cost_grids(from_sq, to_sq, entity)), 3)
        except Exception:
            pass
    return info


def _path_destination_elevation(battle_map, dest):
    """Destination-square elevation (feet) for the /path response, or None."""
    try:
        if not (0 <= dest[0] < battle_map.size[0] and 0 <= dest[1] < battle_map.size[1]):
            return None
        elev_ft = round(float(battle_map.elevation_ft_at(dest[0], dest[1])), 2)
        return {'elevation_ft': elev_ft}
    except Exception:
        return None


def _path_terrain_info(battle_map, entity, battle, path, cache_namespace=None):
    """Build terrain/elevation metadata for a complete rendered route.

    ``path`` may include accumulated waypoints. Keeping one entry per square
    lets both VTTs style the whole route, not just the latest A* segment.
    """
    terrain_info = []
    if not path:
        return terrain_info
    diff_lookup = _difficult_terrain_lookup(
        battle_map, entity, battle, cache_namespace=cache_namespace,
    )
    has_elevation = bool(getattr(battle_map, 'has_elevation', lambda: False)())
    prev_sq = None
    for x, y in path:
        entry = {
            'x': x,
            'y': y,
            'difficult': bool(diff_lookup(x, y, prev_sq)),
        }
        if has_elevation and prev_sq is not None:
            elev = _path_step_elevation(battle_map, entity, prev_sq, (int(x), int(y)))
            if elev:
                entry.update(elev)
        terrain_info.append(entry)
        prev_sq = (int(x), int(y))
    return terrain_info


def pov_entities():
    current_game = get_current_game()
    if 'dm' in user_role():
        battle_map = current_game.get_map_for_user(session['username'])
        return dm_pov_portrait_entities(current_game, battle_map)
    return entities_controlled_by(session['username'])


def render_pov_entities():
    current_game = get_current_game()
    if 'dm' in user_role():
        pov_entity = current_game.get_pov_entity_for_user(session['username'])
        return [pov_entity] if pov_entity else None
    return entities_controlled_by(session['username'])


@navigation_bp.route('/', endpoint='index')
def index():
    logger = get_logger()
    current_game = get_current_game()
    tile_px = get_tile_px()
    map_padding = get_map_padding()

    if get_builder_only_mode():
        return redirect(url_for('character.character_builder'))
    username = session_username()
    if not logged_in():
        print("not logged in")
        return redirect(url_for('auth.login'))

    _t_index = time.perf_counter()
    current_game.ensure_user_entities_spawned(session['username'])
    spawn_ms = (time.perf_counter() - _t_index) * 1000.0

    if 'dm' not in user_role():
        user_entities = entities_controlled_by(session['username'])
        if not user_entities:
            return redirect(url_for('auth.character_selection'))

        pov_entity = current_game.get_pov_entity_for_user(session['username'])
        if not pov_entity:
            current_game.set_pov_entity_for_user(session['username'], user_entities[0])
            pov_entity = user_entities[0]
            entity_map = current_game.get_map_for_entity(pov_entity)
            if entity_map is not None:
                try:
                    current_game.switch_map_for_user(session['username'], entity_map.name)
                except Exception:
                    pass
            battle_map = entity_map or current_game.get_map_for_user(session['username'])
        else:
            battle_map = _battle_map_for_render(current_game, session['username'])
    else:
        battle_map = _battle_map_for_render(current_game, session['username'], is_dm=True)

    battle = current_game.get_current_battle()
    available_maps = current_game.get_available_maps()
    rendered_pov_entities = entities_controlled_by(session['username'], battle_map)
    if not rendered_pov_entities:
        rendered_pov_entities = render_pov_entities()
    _sync_stack_pov_to_view_map(current_game, battle_map, rendered_pov_entities)

    render_metrics = {}
    _t_render = time.perf_counter()
    stack_layers, my_2d_array = _render_tiles_for_user(
        current_game, battle_map, battle, map_padding, rendered_pov_entities, logger=logger,
        metrics=render_metrics,
    )
    render_ms = (time.perf_counter() - _t_render) * 1000.0
    display_map = _stack_display_map(current_game, battle_map)
    stack_underlay_mode = _stack_underlay_mode(stack_layers)
    stack_composite = _stack_composite_mode(stack_layers)
    stack_floors = _stack_floors_for_user(current_game.game_session, battle_map)
    map_width, map_height = display_map.size
    left_offset_px, top_offset_px = display_map.image_offset_px
    background = _background_for_stack_view(
        current_game, session['username'], battle_map, display_map, stack_composite,
    )

    tiles_dimension_height = map_height * tile_px
    tiles_dimension_width = map_width * tile_px
    messages = visible_log_entries_for_username(session['username'], user_role())

    entity_ids = []
    for info in get_controllers():
        if session['username'] in info['controllers']:
            entity_ids.append(info['entity_uid'])
    web_extensions = battle_map.properties.get('extensions', {"web": {}})
    web_extensions = web_extensions.get('web', {})
    background_color = web_extensions.get('background_color', '#FFFFFF')
    width_px = (map_width + 2) * tile_px
    height_px = (map_height + 2) * tile_px
    if current_game.current_soundtrack:
        duration = max(1, int(current_game.current_soundtrack.get('duration') or 1))
        time_s = (time.time() - current_game.current_soundtrack['start_time']) % duration
        current_game.current_soundtrack['time'] = int(time_s)

    current_pov_entity = current_game.get_pov_entity_for_user(session['username'])
    if current_pov_entity and not battle:
        try:
            current_game.update_ambient_soundtrack(entity=current_pov_entity)
        except Exception:
            pass
    portrait_ctx = build_portrait_render_context(current_game, session['username'], user_role())
    _t_tpl = time.perf_counter()
    response = render_template(
        'index.html',
        tiles=my_2d_array,
        stack_layers=stack_layers,
        stack_underlay_mode=stack_underlay_mode,
        stack_floors=stack_floors,
        tile_size_px=tile_px,
        pov_entity=current_pov_entity,
        background_path=f"assets/{background}",
        background_width=tiles_dimension_width,
        background_stretch=display_map.background_stretch(),
        messages=messages,
        current_map=battle_map.name,
        current_map_name=battle_map.name,
        feet_per_grid=getattr(battle_map, 'feet_per_grid', 5) or 5,
        read_notes=current_game.read_notes,
        is_setup=False,
        background_height=tiles_dimension_height,
        battle=battle,
        entity_ids=entity_ids,
        background_color=background_color,
        width_px=width_px,
        height_px=height_px,
        waiting_for_reaction=current_game.waiting_for_reaction,
        soundtrack=current_game.current_soundtrack,
        title=get_title(),
        top_offset_px=top_offset_px,
        left_offset_px=left_offset_px,
        available_maps=available_maps,
        map_sets=map_sets_payload(current_game, getattr(battle_map, 'name', None)),
        user_entity_ids=[e.entity_uid for e in entities_controlled_by(session['username'])],
        current_pov=current_pov_entity.entity_uid if current_pov_entity else None,
        **portrait_ctx,
        game_session=current_game.game_session,
        username=session['username'],
        role=user_role(),
        DEFAULT_NPC_CONTROLLER=current_game.effective_npc_combat_controller(),
        NPC_LLM_COMBAT_ENABLED=current_game.force_llm_npc_combat,
        pvp_enabled=bool(pvp_team_config()),
        narration=battle_map.narration(),
        special_effects_enabled=special_effects_enabled(),
        edit_mode=get_edit_mode(),
        dm_ends_ai_turns=bool(getattr(current_game, 'dm_ends_ai_turns', lambda: False)()),
        dm_turn_hold=getattr(current_game, 'dm_turn_hold', None),
    )
    template_ms = (time.perf_counter() - _t_tpl) * 1000.0
    total_ms = (time.perf_counter() - _t_index) * 1000.0
    _timing_log(
        f"index:spawn={spawn_ms:.1f}ms render={render_ms:.1f}ms "
        f"json_render={render_metrics.get('json_render_ms', 0):.1f}ms "
        f"template={template_ms:.1f}ms total={total_ms:.1f}ms "
        f"map={getattr(battle_map, 'name', '?')} mode={render_metrics.get('render_mode')}"
    )
    return response


@navigation_bp.route('/command', methods=['POST'], endpoint='command')
def command():
    global eval_context
    current_game = get_current_game()
    game_session = get_game_session()
    logger = get_logger()
    battle_map = current_game.get_map_for_user(session['username'])
    battle = current_game.get_current_battle()

    command_text = request.form['command']
    logger.info(f"command: {command_text}")
    try:
        if command_text:
            battle_map = current_game.get_map_for_user(session['username'])
            battle = current_game.get_current_battle()
            eval_context.update({
                'map': battle_map,
                'battle': battle,
                'session': game_session,
                'game': current_game,
                'json': json,
            })

            if command_text.startswith('.'):
                command_text = f"map{command_text}"

            if command_text.startswith('!'):
                entity_uid = command_text[1:]
                entity = current_game.get_entity_by_uid(entity_uid)
                if entity:
                    eval_context[entity.name] = entity
                    eval_context['entity'] = entity
                    eval_context['entity_uid'] = entity_uid
                    return jsonify(str(entity))
                return jsonify(error=f"Entity {entity_uid} not found")

            output = eval(command_text, eval_context)
            eval_context['__output'] = output
            return jsonify(output)
    except Exception as e:
        return jsonify(error=str(e))
    return jsonify(status='ok')


@navigation_bp.route('/reload_map', methods=['POST'], endpoint='reload_map')
def reload_map():
    get_current_game().reload_map_for_user(session['username'])
    return jsonify(status='ok')


@navigation_bp.route('/response', methods=['POST'], endpoint='response')
def response():
    callback_id = request.json['callback']
    callback = get_current_game().callbacks.pop(callback_id, None)
    if callback:
        callback(request.json)
    return jsonify(status='ok')


@navigation_bp.route('/focus', methods=['POST'], endpoint='focus')
def focus():
    x = request.form['x']
    y = request.form['y']
    get_socketio().emit('message', {'type': 'focus', 'message': {'x': x, 'y': y}})
    return jsonify(status='ok')


@navigation_bp.route('/switch_map', methods=['POST'], endpoint='switch_map')
def switch_map():
    username = session_username()
    if not username:
        return jsonify(error='Not logged in'), 401
    current_game = get_current_game()
    game_session = get_game_session()
    active_effects = get_active_effects()
    active_effects_map = get_active_effects_map()
    level = get_level()
    tile_px = get_tile_px()

    map_name = request.form['map']
    if map_name not in current_game.maps:
        return jsonify(error=f'Unknown map: {map_name}'), 404
    current_game.switch_map_for_user(username, map_name)
    battle_map = current_game.get_map_for_user(username)
    battle = current_game.get_current_battle()
    display_map = _stack_display_map(current_game, battle_map)
    stack = stack_for_map(current_game.game_session, battle_map)
    floor = stack.floor_for_map(battle_map.name) if stack else None
    stack_underlay_mode = bool(stack and floor and not floor.is_base)
    stack_composite = stack_underlay_mode
    background = _background_for_stack_view(
        current_game, username, battle_map, display_map, stack_composite,
    )
    map_width, map_height = display_map.size
    tiles_dimension_height = map_height * tile_px
    tiles_dimension_width = map_width * tile_px

    map_default = None
    map_defaults = []
    try:
        map_defaults = map_default_effect_payloads(battle_map)
        map_default = map_defaults[0] if map_defaults else None
    except Exception:
        map_default = None

    dm_active = False
    try:
        game_key = (
            getattr(current_game.game_session, 'root_path', None)
            or getattr(game_session, 'root_path', None)
            or level
        )
        dm_active = has_enabled_effect_payloads(active_effects.get(game_key, {}).values())
        try:
            dm_active = dm_active or has_enabled_effect_payloads(
                active_effects_map.get(game_key, {}).get(map_name, {}).values()
            )
        except Exception:
            pass
    except Exception:
        dm_active = False

    stack_floors = _stack_floors_for_user(game_session, battle_map)

    return jsonify(
        background=f"assets/{background}",
        name=battle_map.name,
        image_offset_px=display_map.image_offset_px,
        stretch=display_map.background_stretch(),
        height=tiles_dimension_height,
        width=tiles_dimension_width,
        map_default_effect=map_default,
        map_default_effects=map_defaults,
        dm_active=dm_active,
        narration=battle_map.narration(),
        special_effects_enabled=special_effects_enabled(),
        stack_floors=stack_floors,
    )


def _resolve_path_source(battle_map, battle, username, source_x, source_y):
    """Resolve the moving entity and map-local path coordinates.

    In stack-composite overlay views the client may send world/base grid
    coordinates (from a projected base-layer token) while the active map is
    the overlay floor, which uses local coordinates.
    """
    source_x = int(source_x)
    source_y = int(source_y)
    entity = battle_map.entity_at(source_x, source_y)
    if entity is not None:
        return entity, source_x, source_y

    stack = getattr(battle_map, 'map_stack', None)
    floor = stack.floor_for_map(battle_map.name) if stack is not None else None

    if floor is not None and not floor.is_base:
        ax, ay = floor.anchor
        lx = source_x - int(ax)
        ly = source_y - int(ay)
        if 0 <= lx < battle_map.size[0] and 0 <= ly < battle_map.size[1]:
            entity = battle_map.entity_at(lx, ly)
            if entity is not None:
                return entity, lx, ly
            try:
                if battle_map.placeable(None, lx, ly, battle, True):
                    current_game = get_current_game()
                    pov = current_game.get_pov_entity_for_user(username)
                    if pov is not None:
                        return pov, lx, ly
            except Exception:
                pass

    current_game = get_current_game()
    pov = current_game.get_pov_entity_for_user(username)
    if pov is None:
        return None, source_x, source_y

    try:
        pos = battle_map.position_of(pov)
    except Exception:
        pos = None
    if pos is None:
        return None, source_x, source_y

    if floor is not None and not floor.is_base:
        return pov, int(pos[0]), int(pos[1])

    if stack is not None:
        local = stack.world_to_local(source_x, source_y, battle_map.name)
        if local is not None:
            lx, ly = local
            try:
                at_cell = battle_map.entity_at(lx, ly)
                if at_cell is pov or battle_map.placeable(pov, lx, ly, battle, True):
                    return pov, lx, ly
            except Exception:
                pass

    try:
        if battle_map.entity_at(int(pos[0]), int(pos[1])) is pov:
            return pov, int(pos[0]), int(pos[1])
    except Exception:
        pass

    return None, source_x, source_y


def _step_window_budget(entity, battle):
    """Movement budget (feet) from an open reaction step window (Mantle of
    Inspiration, natural20/utils/reaction_steps.py), when this creature is
    moving outside of its own turn and still has its reaction. None = n/a."""
    if battle is None or entity is None:
        return None
    try:
        from natural20.utils import reaction_steps
        if battle.current_turn() is entity:
            return None
        window = reaction_steps.step_window(entity, battle)
        if not window or not entity.has_reaction(battle):
            return None
        # A real open window with a zero budget is different from no window:
        # it must not fall back to the creature's ordinary remaining movement.
        return max(0, int(window.get('feet') or 0))
    except Exception:
        return None


def _path_render_epoch(current_game, username):
    """Return the map render epoch used to invalidate path previews."""
    try:
        return int(current_game.render_epoch_for_user(username))
    except Exception:
        return 0


@navigation_bp.route('/path', methods=['GET'], endpoint='compute_path')
def compute_path():
    _t0 = time.perf_counter()
    current_game = get_current_game()
    battle_map = current_game.get_map_for_user(session['username'])
    battle = current_game.get_current_battle()

    source = {
        'x': request.args.get('from[x]'),
        'y': request.args.get('from[y]'),
    }
    destination = {
        'x': request.args.get('to[x]'),
        'y': request.args.get('to[y]'),
        'local_x': request.args.get('to[localX]'),
        'local_y': request.args.get('to[localY]'),
    }
    dest = (int(destination['x']), int(destination['y']))
    entity_x = int(source['x'])
    entity_y = int(source['y'])

    allow_stack_descent = request.args.get('allow_stack_descent') in ('1', 'true', 'True')
    dest_map_name = request.args.get('to_map') or request.args.get('dest_map')

    # Fast path: if destination is clearly out-of-bounds on this map and this
    # isn't a cross-map/stack-descent request, return immediately. This avoids
    # expensive source resolution/pathfinding for hover events outside the map.
    if not (0 <= dest[0] < battle_map.size[0] and 0 <= dest[1] < battle_map.size[1]):
        local_x = destination.get('local_x')
        local_y = destination.get('local_y')
        if local_x is not None and local_y is not None:
            try:
                maybe_local = (int(local_x), int(local_y))
                if 0 <= maybe_local[0] < battle_map.size[0] and 0 <= maybe_local[1] < battle_map.size[1]:
                    dest = maybe_local
            except (TypeError, ValueError):
                pass

    if (
        not allow_stack_descent
        and not dest_map_name
        and not (0 <= dest[0] < battle_map.size[0] and 0 <= dest[1] < battle_map.size[1])
    ):
        _timing_log(
            f"path:early_exit=out_of_bounds source=({entity_x},{entity_y}) "
            f"dest=({dest[0]},{dest[1]}) total={(time.perf_counter()-_t0)*1000:.1f}ms"
        )
        return jsonify({
            'path': None,
            'cost': Movement.empty().to_dict(),
            'placeable': False,
            'terrain_info': [],
            'path_colors': [],
            'dash_movement': 0,
            'reachable': False,
        })

    accumulated_path = request.args.get('accumulatedPath')
    if accumulated_path:
        accumulated_path = json.loads(accumulated_path)
        accumulated_path = [tuple(coord) for coord in accumulated_path]
        # Preserve legitimate loops and repeated squares. Only the shared pivot
        # between the accumulated route and the new A* segment is removed when
        # the client joins them.
        if len(accumulated_path) > 0:
            entity_x, entity_y = accumulated_path[0]
            entity_x = int(entity_x)
            entity_y = int(entity_y)
    else:
        accumulated_path = []

    # Step 1: Entity resolution
    _t_entity = time.perf_counter()
    entity = battle_map.entity_at(entity_x, entity_y)
    if entity is None:
        entity, entity_x, entity_y = _resolve_path_source(
            battle_map,
            battle,
            session.get('username') or 'anonymous',
            entity_x,
            entity_y,
        )
    if entity is None:
        return jsonify(error='No entity at source'), 400
    _timing_log(f"path:entity_resolve={(time.perf_counter()-_t_entity)*1000:.1f}ms entity={getattr(entity,'name','?')} pos=({entity_x},{entity_y})")

    # A new A* segment starts at the actual last accumulated square, including
    # when a route loops back to an earlier coordinate.
    path_start_x, path_start_y = entity_x, entity_y
    if accumulated_path:
        path_start_x, path_start_y = (
            int(accumulated_path[-1][0]), int(accumulated_path[-1][1]))

    # Step 2: Movement budget and Dash availability. This is deliberately
    # before the cache lookup: spending an action or taking Dash must change
    # both the executable budget and the colors in a cached preview.
    _t_movement = time.perf_counter()
    _step_budget = _step_window_budget(entity, battle)
    dash_movement = _path_dash_movement(entity, battle)
    if battle and entity in getattr(battle, 'entities', {}):
        available_movement = entity.available_movement(battle)
        if _step_budget is not None:
            # MoveAction uses the reaction window's feet directly, even when
            # ordinary movement remains.  Reaction steps also bypass the
            # ordinary grappled zero-movement gate (may_step permits them).
            # A zero-foot window is still a window: it cannot fall back to the
            # ordinary pool, and Speed 0 remains immobile.
            available_movement = _step_budget
            try:
                can_move = (
                    not entity.unconscious()
                    and _step_budget > 0
                    and entity.speed() > 0
                )
            except Exception:
                can_move = not entity.unconscious() and _step_budget > 0
        else:
            # With no ordinary movement left, an available Dash still makes a
            # preview useful: its movement is shown in yellow.
            can_move = not entity.unconscious() and not entity.grappled() and (
                (available_movement or 0) > 0 or dash_movement > 0
            )
    else:
        # Exploration: uncapped path budget when able to move, but speed 0
        # (shell defense, restrained, etc.) must still forbid movement.
        speed = entity.speed() if hasattr(entity, 'speed') else 0
        can_move = not entity.unconscious() and speed > 0
        available_movement = None if can_move else 0
        dash_movement = 0
    _timing_log(f"path:movement={(time.perf_counter()-_t_movement)*1000:.1f}ms")

    # Step 3: Cache lookup
    _t_cache = time.perf_counter()
    render_epoch = _path_render_epoch(
        current_game, session.get('username') or 'anonymous',
    )
    cache_namespace = (
        render_epoch,
        id(battle) if battle else None,
        getattr(battle, 'turn_seq', None),
        getattr(battle, 'round', None),
        getattr(battle, 'legendary_phase', None) or '',
    )
    cache_key = (
        id(battle_map),
        getattr(entity, 'entity_uid', lambda: None)()
        if callable(getattr(entity, 'entity_uid', None))
        else getattr(entity, 'entity_uid', None),
        int(source['x']), int(source['y']),
        dest[0], dest[1],
        tuple(accumulated_path),
        bool(allow_stack_descent),
        dest_map_name or '',
        getattr(battle, 'legendary_phase', None) or '',
        _step_budget,
        available_movement,
        dash_movement,
        bool(can_move),
        render_epoch,
        id(battle) if battle else None,
        getattr(battle, 'turn_seq', None),
        getattr(battle, 'round', None),
    )
    user_key = session.get('username') or 'anonymous'
    proc_cache = _PATH_RESPONSE_CACHE.setdefault(user_key, OrderedDict())
    cached = proc_cache.get(cache_key)
    if cached is not None:
        proc_cache.move_to_end(cache_key)
        _timing_log(f"path:cache_hit={(time.perf_counter()-_t0)*1000:.1f}ms")
        return jsonify(cached)
    _timing_log(f"path:cache_miss={(time.perf_counter()-_t_cache)*1000:.1f}ms")

    # Step 4: PathCompute construction
    _t_pc = time.perf_counter()
    path_compute = PathCompute(battle, battle_map, entity)
    _timing_log(f"path:pathcompute={(time.perf_counter()-_t_pc)*1000:.1f}ms")

    # Step 5: Target map resolution (stack descent / cross-map)
    _t_target = time.perf_counter()
    target_map = battle_map
    if dest_map_name and dest_map_name != battle_map.name:
        target_map = current_game.session.maps.get(dest_map_name)
    elif allow_stack_descent:
        stack = getattr(battle_map, 'map_stack', None)
        if stack is not None:
            base_floor = next((f for f in stack.floors if f.is_base), None)
            if base_floor and base_floor.map_name != battle_map.name:
                blx, bly = stack.world_to_local(dest[0], dest[1], base_floor.map_name)
                if blx is not None and base_floor.map.passable(entity, blx, bly, battle, True):
                    target_map = base_floor.map
    _timing_log(f"path:target_map={(time.perf_counter()-_t_target)*1000:.1f}ms target={target_map.name if target_map else 'None'}")

    # Step 6: Stack descent plan
    if allow_stack_descent and target_map is not battle_map:
        _t_stack = time.perf_counter()
        from natural20.map_stack_descent import plan_voluntary_stack_route
        stack_plan = plan_voluntary_stack_route(
            path_compute,
            current_game.session,
            battle,
            entity,
            battle_map,
            path_start_x,
            path_start_y,
            target_map,
            dest[0],
            dest[1],
            available_movement_cost=available_movement,
            accumulated_path=accumulated_path,
        )
        if stack_plan:
            exploration = not (battle and entity in getattr(battle, 'entities', {}))
            stack_plan.update(_stack_path_preview_metadata(
                battle_map,
                target_map,
                entity,
                battle,
                stack_plan,
                accumulated_path,
                available_movement=available_movement,
                dash_movement=dash_movement,
                can_move=can_move,
                exploration=exploration,
                cache_namespace=cache_namespace,
            ))
            stack_plan['feet_per_grid'] = (
                getattr(battle_map, 'feet_per_grid', 5) or 5
            )
            proc_cache[cache_key] = stack_plan
            if len(proc_cache) > _PATH_RESPONSE_CACHE_LIMIT:
                proc_cache.popitem(last=False)
            _timing_log(f"path:stack_plan={(time.perf_counter()-_t_stack)*1000:.1f}ms total={(time.perf_counter()-_t0)*1000:.1f}ms")
            return jsonify(stack_plan)

    # Step 7: A* pathfinding (first attempt)
    # With waypoints (accumulatedPath), pathfind from the last accumulated
    # square so the response is the new segment starting at the pivot —
    # matching the client-side PathCompute used by the 2D movement preview.
    # The accumulated route still counts against the movement budget.
    _t_path1 = time.perf_counter()
    path = path_compute.compute_path(
        path_start_x,
        path_start_y,
        dest[0], dest[1],
        accumulated_path=accumulated_path,
        # Preview the whole route. The renderer colors the part beyond the
        # current budget instead of truncating the arrow at that boundary.
        available_movement_cost=None,
    )
    _timing_log(f"path:a_star_pass1={(time.perf_counter()-_t_path1)*1000:.1f}ms found={'yes' if path else 'no'}")

    # Step 8: A* pathfinding (second attempt with door navigation)
    # Skip if first pass was interrupted by cap/timeout — the second pass would
    # explore the same nodes and hit the same cap. Also skip if dest was
    # out-of-bounds (already handled by early-exit in compute_path).
    # Optimization: if first pass already found a path reaching the destination,
    # and it's not a cross-map / stack-descent scenario, skip the door pass
    # because the entity already reached the target.
    skip_pass2 = (
        path_compute._last_interrupted
        or not (0 <= dest[0] < battle_map.size[0] and 0 <= dest[1] < battle_map.size[1])
        or (path is not None and dest in path)
    )
    if not path or (dest not in path if path else False):
        if skip_pass2:
            _timing_log("path:a_star_pass2=skipped reason=pass1_interrupted_or_oob_or_reached")
        else:
            _t_path2 = time.perf_counter()
            path = path_compute.compute_path(
                path_start_x,
                path_start_y,
                dest[0], dest[1],
                accumulated_path=accumulated_path,
                available_movement_cost=None,
                door_navigation=True,
            )
            _timing_log(f"path:a_star_pass2={(time.perf_counter()-_t_path2)*1000:.1f}ms found={'yes' if path else 'no'}")

    if accumulated_path:
        full_path = list(accumulated_path)
        if path:
            full_path.extend(path[1:])
    else:
        full_path = path

    # Step 9: Cost, placeable, terrain and movement-budget colors
    _t_post = time.perf_counter()
    exploration = not (battle and entity in getattr(battle, 'entities', {}))
    cost = _path_response_movement_cost(
        battle_map,
        entity,
        full_path,
        battle,
        can_move=can_move,
        exploration=exploration,
        available_movement=available_movement,
    )
    path_colors = _path_preview_colors(
        battle_map,
        entity,
        full_path,
        battle,
        available_movement=available_movement,
        dash_movement=dash_movement,
        exploration=exploration,
        can_move=can_move,
        # Reuse the cost walk already performed for the response. This keeps
        # exploration colors and reachability on exactly the same impediment.
        movement_result=cost,
    )
    reached = bool(full_path) and len(full_path) > 1 and (
        int(full_path[-1][0]), int(full_path[-1][1])
    ) == dest
    # MoveAction's final placement check allows a large creature to end
    # squeezed; use the same rule here instead of rejecting that destination.
    placeable = battle_map.placeable(entity, dest[0], dest[1], battle, True)
    reachable = bool(
        can_move and reached and placeable and cost.impediment is None
    )

    # Colors and terrain metadata both describe the complete rendered route,
    # including any accumulated waypoints; ``path`` remains only the new A*
    # segment for clients that append it to their existing route.
    terrain_info = _path_terrain_info(
        battle_map, entity, battle, full_path, cache_namespace=cache_namespace,
    )
    _timing_log(f"path:post_process={(time.perf_counter()-_t_post)*1000:.1f}ms path_len={len(path) if path else 0} total={(time.perf_counter()-_t0)*1000:.1f}ms")

    path_data = {
        "path": path,
        "cost": cost.to_dict(),
        "placeable": placeable,
        "terrain_info": terrain_info,
        "can_move": can_move,
        # Grid-to-feet display conversion for clients; cost budgets remain
        # denominated in whole grid units.
        "feet_per_grid": getattr(battle_map, 'feet_per_grid', 5) or 5,
        # One status per segment, aligned with full_path (including any
        # accumulated waypoints): normal, dash, or unreachable.
        "path_colors": path_colors,
        "dash_movement": dash_movement,
        "reachable": reachable,
    }

    # Elevation hints (additive; only present on maps with elevation data).
    if getattr(battle_map, 'has_elevation', lambda: False)():
        dest_elev = _path_destination_elevation(battle_map, dest)
        if dest_elev:
            path_data['destination_elevation_ft'] = dest_elev['elevation_ft']
        # Hovered square is adjacent to the path start but a cliff face blocks
        # the direct step (A* came back empty or short): tell the client so it
        # can show "Cliff — cannot climb" instead of a generic block marker.
        reached = bool(path) and (int(path[-1][0]), int(path[-1][1])) == dest
        ddx = abs(dest[0] - int(path_start_x))
        ddy = abs(dest[1] - int(path_start_y))
        if (
            not reached
            and ddx <= 1 and ddy <= 1 and (ddx + ddy) > 0
            and hasattr(battle_map, 'elevation_traverse')
        ):
            try:
                if battle_map.elevation_traverse(
                    (int(path_start_x), int(path_start_y)), dest, entity
                ) == 'blocked':
                    path_data['elevation_blocked'] = True
            except Exception:
                pass

    proc_cache[cache_key] = path_data
    if len(proc_cache) > _PATH_RESPONSE_CACHE_LIMIT:
        proc_cache.popitem(last=False)
    return jsonify(path_data)


@navigation_bp.route('/path/cost_map', methods=['GET'], endpoint='path_cost_map')
def path_cost_map():
    """Return a pathfinding snapshot for client-side A*."""
    _t0 = time.perf_counter()
    current_game = get_current_game()
    username = session.get('username') or 'anonymous'
    battle_map = current_game.get_map_for_user(session['username'])
    battle = current_game.get_current_battle()

    try:
        source_x = int(request.args.get('from[x]'))
        source_y = int(request.args.get('from[y]'))
    except (TypeError, ValueError):
        return jsonify(error='from[x] and from[y] are required'), 400

    _t_resolve = time.perf_counter()
    entity = battle_map.entity_at(source_x, source_y)
    if entity is None:
        entity, source_x, source_y = _resolve_path_source(
            battle_map,
            battle,
            session.get('username') or 'anonymous',
            source_x,
            source_y,
        )
    resolve_ms = (time.perf_counter() - _t_resolve) * 1000.0
    if entity is None:
        return jsonify(error='No entity at source'), 400

    _step_budget = _step_window_budget(entity, battle)
    dash_movement = _path_dash_movement(entity, battle)
    if battle and entity in getattr(battle, 'entities', {}):
        available_movement = entity.available_movement(battle)
        if _step_budget is not None:
            available_movement = _step_budget
            try:
                can_move = (
                    not entity.unconscious()
                    and _step_budget > 0
                    and entity.speed() > 0
                )
            except Exception:
                can_move = not entity.unconscious() and _step_budget > 0
        else:
            can_move = not entity.unconscious() and not entity.grappled() and (
                (available_movement or 0) > 0 or dash_movement > 0
            )
    else:
        speed = entity.speed() if hasattr(entity, 'speed') else 0
        can_move = not entity.unconscious() and speed > 0
        available_movement = None if can_move else 0
        dash_movement = 0

    try:
        render_epoch = int(current_game.render_epoch_for_user(username))
    except Exception:
        render_epoch = 0

    cache_key = (
        username,
        render_epoch,
        battle_map.name,
        bool(battle),
        id(battle) if battle else None,
        getattr(battle, 'turn_seq', None),
        getattr(battle, 'round', None),
        str(getattr(entity, 'entity_uid', None) or ''),
        int(source_x),
        int(source_y),
        getattr(battle, 'legendary_phase', None) or '',
        _step_budget,
        available_movement,
        dash_movement,
        bool(can_move),
    )

    _t_cache = time.perf_counter()
    with _COST_MAP_CACHE_LOCK:
        cached_payload = _COST_MAP_SNAPSHOT_CACHE.get(cache_key)
        if cached_payload is not None:
            _COST_MAP_SNAPSHOT_CACHE.move_to_end(cache_key)
    if cached_payload is not None:
        cache_ms = (time.perf_counter() - _t_cache) * 1000.0
        total_ms = (time.perf_counter() - _t0) * 1000.0
        _timing_log(
            "path:cost_map "
            f"cache=hit cache_lookup={cache_ms:.1f}ms total={total_ms:.1f}ms "
            f"map={battle_map.name} battle={'yes' if battle else 'no'}"
        )
        try:
            request._perf_meta = {
                **(getattr(request, '_perf_meta', {}) or {}),
                'map': battle_map.name,
                'battle': 'yes' if battle else 'no',
                'entity_uid': getattr(entity, 'entity_uid', None),
                'map_w': battle_map.size[0],
                'map_h': battle_map.size[1],
                'resolve_ms': round(resolve_ms, 1),
                'snapshot_ms': 0.0,
                'cost_map_cache': 'hit',
                'cost_map_cache_lookup_ms': round(cache_ms, 1),
                'render_epoch': render_epoch,
            }
        except Exception:
            pass
        resp = jsonify(cached_payload)
        resp.headers['Server-Timing'] = (
            f"cost_resolve;dur={resolve_ms:.1f}, "
            f"cost_cache;dur={cache_ms:.1f}, "
            f"cost_total;dur={total_ms:.1f}"
        )
        return resp

    inflight_key = ('path_cost_map', cache_key)
    with _COST_MAP_CACHE_LOCK:
        wait_event = _COST_MAP_INFLIGHT.get(inflight_key)
        if wait_event is None:
            wait_event = threading.Event()
            _COST_MAP_INFLIGHT[inflight_key] = wait_event
            is_leader = True
        else:
            is_leader = False
    owns_inflight = is_leader

    if not is_leader:
        _t_wait = time.perf_counter()
        wait_event.wait(timeout=15.0)
        wait_ms = (time.perf_counter() - _t_wait) * 1000.0
        with _COST_MAP_CACHE_LOCK:
            cached_payload = _COST_MAP_SNAPSHOT_CACHE.get(cache_key)
            if cached_payload is not None:
                _COST_MAP_SNAPSHOT_CACHE.move_to_end(cache_key)
        if cached_payload is not None:
            total_ms = (time.perf_counter() - _t0) * 1000.0
            _timing_log(
                "path:cost_map "
                f"cache=coalesced_hit wait={wait_ms:.1f}ms total={total_ms:.1f}ms "
                f"map={battle_map.name} battle={'yes' if battle else 'no'}"
            )
            try:
                request._perf_meta = {
                    **(getattr(request, '_perf_meta', {}) or {}),
                    'map': battle_map.name,
                    'battle': 'yes' if battle else 'no',
                    'entity_uid': getattr(entity, 'entity_uid', None),
                    'map_w': battle_map.size[0],
                    'map_h': battle_map.size[1],
                    'resolve_ms': round(resolve_ms, 1),
                    'snapshot_ms': 0.0,
                    'cost_map_cache': 'coalesced_hit',
                    'cost_map_wait_ms': round(wait_ms, 1),
                    'render_epoch': render_epoch,
                }
            except Exception:
                pass
            resp = jsonify(cached_payload)
            resp.headers['Server-Timing'] = (
                f"cost_resolve;dur={resolve_ms:.1f}, "
                f"cost_wait;dur={wait_ms:.1f}, "
                f"cost_total;dur={total_ms:.1f}"
            )
            return resp

    _t_snapshot = time.perf_counter()
    try:
        snapshot = build_pathfinding_snapshot(
            battle_map,
            entity,
            battle,
            ignore_opposing=False,
        )
        snapshot_ms = (time.perf_counter() - _t_snapshot) * 1000.0
        total_ms = (time.perf_counter() - _t0) * 1000.0
        payload = {
            'snapshot': snapshot,
            'available_movement': available_movement,
            'dash_movement': dash_movement,
            'feet_per_grid': battle_map.feet_per_grid,
            'can_move': can_move,
        }
        with _COST_MAP_CACHE_LOCK:
            _COST_MAP_SNAPSHOT_CACHE[cache_key] = payload
            _COST_MAP_SNAPSHOT_CACHE.move_to_end(cache_key)
            if len(_COST_MAP_SNAPSHOT_CACHE) > _COST_MAP_SNAPSHOT_CACHE_LIMIT:
                _COST_MAP_SNAPSHOT_CACHE.popitem(last=False)
    finally:
        if owns_inflight:
            with _COST_MAP_CACHE_LOCK:
                event = _COST_MAP_INFLIGHT.pop(inflight_key, None)
                if event is not None:
                    event.set()

    _timing_log(
        "path:cost_map "
        f"resolve={resolve_ms:.1f}ms snapshot={snapshot_ms:.1f}ms total={total_ms:.1f}ms "
        f"map={battle_map.name} battle={'yes' if battle else 'no'}"
    )

    try:
        request._perf_meta = {
            **(getattr(request, '_perf_meta', {}) or {}),
            'map': battle_map.name,
            'battle': 'yes' if battle else 'no',
            'entity_uid': getattr(entity, 'entity_uid', None),
            'map_w': battle_map.size[0],
            'map_h': battle_map.size[1],
            'resolve_ms': round(resolve_ms, 1),
            'snapshot_ms': round(snapshot_ms, 1),
            'cost_map_cache': 'miss',
            'render_epoch': render_epoch,
        }
    except Exception:
        pass

    resp = jsonify(payload)
    resp.headers['Server-Timing'] = (
        f"cost_resolve;dur={resolve_ms:.1f}, "
        f"cost_snapshot;dur={snapshot_ms:.1f}, "
        f"cost_total;dur={total_ms:.1f}"
    )
    return resp


@navigation_bp.route('/jump_info', methods=['GET'], endpoint='jump_info')
def jump_info():
    """Return jump distance information for an entity."""
    logger = get_logger()
    current_game = get_current_game()
    try:
        entity_id = request.args.get('id') or request.args.get('entity_id')
        if not entity_id:
            return jsonify(error='Missing entity id'), 400
        entity = current_game.get_entity_by_uid(entity_id)
        if not entity:
            return jsonify(error='Entity not found'), 404

        battle_map = current_game.get_map_for_entity(entity)
        feet_per_grid = getattr(battle_map, 'feet_per_grid', 5)
        try:
            standing_grids = int(entity.standing_jump_distance() / feet_per_grid)
        except Exception:
            standing_grids = 0
        try:
            running_grids = int(entity.long_jump_distance() / feet_per_grid)
        except Exception:
            running_grids = standing_grids

        running_flag = request.args.get('running')
        if running_flag is not None:
            running_flag = running_flag in ('1', 'true', 'True')
            grids = running_grids if running_flag else standing_grids
        else:
            grids = running_grids

        return jsonify({
            'feet_per_grid': feet_per_grid,
            'standing_grids': standing_grids,
            'running_grids': running_grids,
            'grids': grids,
        })
    except Exception as e:
        logger.exception('Failed to compute jump info')
        return jsonify(error=str(e)), 500


@navigation_bp.route('/switch_pov', methods=['POST'], endpoint='switch_pov')
def switch_pov():
    from webapp.pov_utils import user_may_set_pov_entity

    current_game = get_current_game()
    tile_px = get_tile_px()
    active_effects = get_active_effects()
    active_effects_map = get_active_effects_map()
    battle_map = current_game.get_map_for_user(session['username'])
    if request.is_json:
        entity_id = (request.get_json(silent=True) or {}).get('entity_uid')
    else:
        entity_id = request.form.get('entity_uid')

    # DM-only "show everything" reset (VTT 3D ctrl+click on an empty square).
    # Clearing the POV entity makes render_pov_entities() return None, which
    # renders the map unmasked for the DM again.
    if entity_id is None or str(entity_id).strip().lower() in ('', 'all', 'none', 'clear'):
        if 'dm' not in user_role():
            return jsonify(error='Forbidden'), 403
        current_game.set_pov_entity_for_user(session['username'], None)
        return jsonify(status='ok', pov=None)

    entity = current_game.get_entity_by_uid(entity_id)
    if entity is None:
        return jsonify(error='Entity not found'), 404
    if not user_may_set_pov_entity(
        current_game,
        session['username'],
        user_role(),
        entity,
        battle_map=battle_map,
    ):
        return jsonify(error='Forbidden'), 403

    entity_battle_map = current_game.get_map_for_entity(entity)
    if entity_battle_map is None:
        return jsonify(error='Entity is not currently on a map'), 409

    current_game.set_pov_entity_for_user(session['username'], entity)
    map_changed = battle_map != entity_battle_map
    if map_changed:
        current_game.switch_map_for_user(session['username'], entity_battle_map.name)
    background = current_game.get_background_image_for_user(session['username'])
    map_width, map_height = entity_battle_map.size
    tiles_dimension_height = map_height * tile_px
    tiles_dimension_width = map_width * tile_px
    dm_active = False
    map_default = None
    map_defaults = []
    if map_changed:
        try:
            map_defaults = map_default_effect_payloads(entity_battle_map)
            map_default = map_defaults[0] if map_defaults else None
        except Exception:
            map_default = None
        try:
            game_key = (
                getattr(current_game.game_session, 'root_path', None)
                or get_level()
            )
            dm_active = has_enabled_effect_payloads(active_effects.get(game_key, {}).values())
            try:
                dm_active = dm_active or has_enabled_effect_payloads(
                    active_effects_map.get(game_key, {}).get(entity_battle_map.name, {}).values()
                )
            except Exception:
                pass
        except Exception:
            dm_active = False
    return jsonify(
        background=f"assets/{background}",
        name=entity_battle_map.name,
        pov_entity=entity_id,
        image_offset_px=entity_battle_map.image_offset_px,
        stretch=entity_battle_map.background_stretch(),
        height=tiles_dimension_height,
        width=tiles_dimension_width,
        map_default_effect=map_default,
        map_default_effects=map_defaults,
        dm_active=dm_active,
        special_effects_enabled=special_effects_enabled(),
    )


@navigation_bp.route('/refresh-portraits', methods=['GET'], endpoint='refresh_portraits')
def refresh_portraits():
    """Endpoint to refresh the floating entity portraits."""
    current_game = get_current_game()
    username = session.get('username')
    if not username:
        return "", 200
    portrait_ctx = build_portrait_render_context(current_game, username, user_role())
    return render_template(
        'floating_portraits.html',
        **portrait_ctx,
    )


@navigation_bp.route('/update', endpoint='update')
def update():
    _t0 = time.perf_counter()
    username = session_username()
    if not username:
        return make_response('', 401)
    logger = get_logger()
    current_game = get_current_game()
    map_padding = get_map_padding()
    tile_px = get_tile_px()

    x = int(request.args.get('x'))
    y = int(request.args.get('y'))
    entity_uid = request.args.get('entity_uid')
    is_pov = request.args.get('pov', 'false') == 'true'
    battle_map = _battle_map_for_render(current_game, username)
    battle = current_game.get_current_battle()

    # Step 1: Entity lookup
    _t_entity = time.perf_counter()
    entity = battle_map.entity_by_uid(entity_uid) if entity_uid else battle_map.entity_at(x, y)
    pov_entity = current_game.get_pov_entity_for_user(username)
    _timing_log(f"update:entity_lookup={(time.perf_counter()-_t_entity)*1000:.1f}ms")

    # Step 2: POV entity resolution
    _t_pov = time.perf_counter()
    is_setup = request.args.get('is_setup') == 'true'
    if is_setup:
        # Battle setup must reveal every party PC on this map, not only the DM's
        # current POV camera (which would hide off-screen allies from initiative UI).
        if 'dm' in user_role():
            _pov_entities = [
                e for e in battle_map.entities
                if isinstance(e, PlayerCharacter)
            ]
        else:
            _pov_entities = entities_controlled_by(username, battle_map) or []
        if not _pov_entities:
            _pov_entities = render_pov_entities()
    else:
        _pov_entities = entities_controlled_by(username, battle_map)
        if not _pov_entities:
            _pov_entities = render_pov_entities()

    if entity and ('dm' in user_role() or entity in entities_controlled_by(username, battle_map)):
        current_game.set_pov_entity_for_user(username, entity)
        pov_entity = entity
        _pov_entities = entities_controlled_by(username, battle_map) or [entity]
    elif is_pov and not entity:
        current_game.set_pov_entity_for_user(username, None)
        pov_entity = None
        _pov_entities = entities_controlled_by(username, battle_map) or render_pov_entities()

    if 'dm' not in user_role() and pov_entity is None and (_pov_entities is None or len(_pov_entities) == 0):
        user_entities = entities_controlled_by(username, battle_map)
        _pov_entities = user_entities if user_entities else []
    _timing_log(f"update:pov_resolve={(time.perf_counter()-_t_pov)*1000:.1f}ms entity_count={len(_pov_entities) if _pov_entities else 0}")

    logger.debug(f"entity: {entity}, pov_entity: {pov_entity}, _pov_entities: {_pov_entities}")

    # Step 2.5: short-circuit unchanged renders using a versioned cache.
    # The epoch is bumped by GameManagement on commits/map switches/POV changes.
    _t_cache = time.perf_counter()
    try:
        render_epoch = int(current_game.render_epoch_for_user(username))
    except Exception:
        render_epoch = 0
    pov_uids = []
    for _pov in (_pov_entities or []):
        uid = getattr(_pov, 'entity_uid', None)
        pov_uids.append(str(uid) if uid is not None else str(id(_pov)))
    cache_key = (
        render_epoch,
        battle_map.name,
        bool(is_setup),
        bool(is_pov),
        tuple(sorted(pov_uids)),
        str(getattr(pov_entity, 'entity_uid', None)) if pov_entity is not None else '',
    )
    with _UPDATE_CACHE_LOCK:
        user_cache = _UPDATE_RESPONSE_CACHE.setdefault(username, OrderedDict())
        cached_html = user_cache.get(cache_key)
    if cached_html is not None:
        with _UPDATE_CACHE_LOCK:
            user_cache = _UPDATE_RESPONSE_CACHE.setdefault(username, OrderedDict())
            user_cache.move_to_end(cache_key)
        cache_ms = (time.perf_counter() - _t_cache) * 1000.0
        try:
            request._perf_meta = {
                **(getattr(request, '_perf_meta', {}) or {}),
                'route': 'update',
                'render_cache': 'hit',
                'render_cache_lookup_ms': round(cache_ms, 1),
                'render_epoch': render_epoch,
                'map': battle_map.name,
                'battle': 'yes' if battle else 'no',
            }
        except Exception:
            pass
        resp = make_response(cached_html)
        total_ms = (time.perf_counter() - _t0) * 1000.0
        resp.headers['Server-Timing'] = (
            f"cache;dur={cache_ms:.1f}, "
            f"total;dur={total_ms:.1f}"
        )
        _timing_log(f"update:cache_hit={cache_ms:.1f}ms total={total_ms:.1f}ms epoch={render_epoch}")
        return resp
    cache_miss_ms = (time.perf_counter() - _t_cache) * 1000.0
    _timing_log(f"update:cache_miss={cache_miss_ms:.1f}ms epoch={render_epoch}")

    inflight_key = ('update', username, cache_key)
    with _UPDATE_CACHE_LOCK:
        wait_event = _UPDATE_INFLIGHT.get(inflight_key)
        if wait_event is None:
            wait_event = threading.Event()
            _UPDATE_INFLIGHT[inflight_key] = wait_event
            is_leader = True
        else:
            is_leader = False
    owns_inflight = is_leader

    if not is_leader:
        _t_wait = time.perf_counter()
        wait_event.wait(timeout=30.0)
        wait_ms = (time.perf_counter() - _t_wait) * 1000.0
        with _UPDATE_CACHE_LOCK:
            user_cache = _UPDATE_RESPONSE_CACHE.setdefault(username, OrderedDict())
            cached_html = user_cache.get(cache_key)
            if cached_html is not None:
                user_cache.move_to_end(cache_key)
        if cached_html is not None:
            try:
                request._perf_meta = {
                    **(getattr(request, '_perf_meta', {}) or {}),
                    'route': 'update',
                    'render_cache': 'coalesced_hit',
                    'render_cache_lookup_ms': round(cache_miss_ms, 1),
                    'render_wait_ms': round(wait_ms, 1),
                    'render_epoch': render_epoch,
                    'map': battle_map.name,
                    'battle': 'yes' if battle else 'no',
                }
            except Exception:
                pass
            resp = make_response(cached_html)
            total_ms = (time.perf_counter() - _t0) * 1000.0
            resp.headers['Server-Timing'] = (
                f"cache_wait;dur={wait_ms:.1f}, "
                f"total;dur={total_ms:.1f}"
            )
            _timing_log(f"update:coalesced_hit wait={wait_ms:.1f}ms total={total_ms:.1f}ms epoch={render_epoch}")
            return resp
    
    try:
        # Step 3: Stack sync + render
        _t_render = time.perf_counter()
        _sync_stack_pov_to_view_map(current_game, battle_map, _pov_entities)
        render_metrics = {}
        stack_layers, my_2d_array = _render_tiles_for_user(
            current_game,
            battle_map,
            battle,
            map_padding,
            _pov_entities,
            logger=logger,
            metrics=render_metrics,
        )
        _t_after_render = time.perf_counter()
        _timing_log(f"update:render={(time.perf_counter()-_t_render)*1000:.1f}ms")

        stack_underlay_mode = _stack_underlay_mode(stack_layers)
        stack_floors = _stack_floors_for_user(current_game.game_session, battle_map)

        # Step 4: Template rendering
        _t_tpl = time.perf_counter()
        response = render_template(
            'map.html',
            pov_entity=pov_entity,
            tiles=my_2d_array,
            stack_layers=stack_layers,
            stack_underlay_mode=stack_underlay_mode,
            stack_floors=stack_floors,
            tile_size_px=tile_px,
            random=random,
            is_setup=is_setup,
            current_map_name=battle_map.name,
            feet_per_grid=getattr(battle_map, 'feet_per_grid', 5) or 5,
            read_notes=current_game.read_notes,
        )
        _t_after_tpl = time.perf_counter()
        _timing_log(f"update:template={(time.perf_counter()-_t_tpl)*1000:.1f}ms")

        with _UPDATE_CACHE_LOCK:
            user_cache = _UPDATE_RESPONSE_CACHE.setdefault(username, OrderedDict())
            user_cache[cache_key] = response
            if len(user_cache) > _UPDATE_RESPONSE_CACHE_LIMIT:
                user_cache.popitem(last=False)
    finally:
        if owns_inflight:
            with _UPDATE_CACHE_LOCK:
                event = _UPDATE_INFLIGHT.pop(inflight_key, None)
                if event is not None:
                    event.set()

    try:
        request._perf_meta = {
            **(getattr(request, '_perf_meta', {}) or {}),
            'map': battle_map.name,
            'battle': 'yes' if battle else 'no',
            'map_w': battle_map.size[0],
            'map_h': battle_map.size[1],
            'entities': len(getattr(battle_map, 'entities', {}) or {}),
            'pov_entities': len(_pov_entities) if _pov_entities else 0,
            'render_mode': render_metrics.get('render_mode'),
            'tiles_rendered': render_metrics.get('tiles_rendered'),
            'json_render_ms': round(render_metrics.get('json_render_ms', 0.0), 1),
            'stack_layers_ms': round(render_metrics.get('stack_layers_ms', 0.0), 1),
            'annotate_overlay_ms': round(render_metrics.get('annotate_overlay_ms', 0.0), 1),
            'render_cache': 'miss',
            'render_cache_lookup_ms': round(cache_miss_ms, 1),
            'render_epoch': render_epoch,
        }
    except Exception:
        pass
    
    resp = make_response(response)
    render_dur = (time.perf_counter() - _t0) * 1000
    render_ms = (_t_after_render - _t_render) * 1000.0
    template_ms = (_t_after_tpl - _t_after_render) * 1000.0
    resp.headers['Server-Timing'] = (
        f"render;dur={render_ms:.1f}, "
        f"template;dur={template_ms:.1f}, "
        f"json_render;dur={render_metrics.get('json_render_ms', 0.0):.1f}, "
        f"stack_layers;dur={render_metrics.get('stack_layers_ms', 0.0):.1f}, "
        f"annotate_overlay;dur={render_metrics.get('annotate_overlay_ms', 0.0):.1f}, "
        f"total;dur={render_dur:.1f}"
    )
    _timing_log(f"update:total={render_dur:.1f}ms battle={'yes' if battle else 'no'}")
    return resp


def _pov_entities_for_user(username, battle_map):
    """POV list used by /update and /map_state (controlled entities, then DM camera)."""
    _pov_entities = entities_controlled_by(username, battle_map)
    if not _pov_entities:
        _pov_entities = render_pov_entities()
    return _pov_entities


@navigation_bp.route('/map_state', endpoint='map_state')
def map_state():
    """JSON twin of GET /update for the Three.js VTT client."""
    username = session_username()
    if not username:
        return jsonify({'error': 'unauthorized'}), 401
    logger = get_logger()
    current_game = get_current_game()
    battle_map = _battle_map_for_render(current_game, username)
    battle = current_game.get_current_battle()
    _pov_entities = _pov_entities_for_user(username, battle_map)
    renderer = JsonRenderer(
        battle_map,
        battle,
        padding=None,
        logger=logger,
        reveal_all_notes=bool(get_edit_mode()),
    )
    tiles = renderer.render(entity_pov=_pov_entities)
    display_map = _stack_display_map(current_game, battle_map)
    background = _background_for_stack_view(
        current_game, username, battle_map, display_map, False,
    )
    payload = build_map_state(
        battle_map,
        tiles,
        background=background,
        display_name=getattr(battle_map, 'name', None),
    )
    # hover-move quick action mirrors the 2D gating: initiative-based movement
    # during battle disables the hover "Move here" chip
    payload['battle_in_progress'] = bool(battle)
    # cosmetic 3D token facing (degrees) set via socket `token:rotate`
    rotations = (getattr(battle_map, 'session', None)
                 and getattr(battle_map.session, 'session_state', {})
                 or {}).get('token_rotations') or {}
    if rotations:
        for ent in payload.get('entities', []):
            rot = rotations.get(str(ent.get('uid')))
            if rot is not None:
                ent['rotation'] = rot
    return jsonify(payload)


@navigation_bp.route('/mark_note_read', methods=['POST'], endpoint='mark_note_read')
def mark_note_read():
    note_id = request.json.get('note_id') if request.is_json else request.form.get('note_id')
    if not note_id:
        return jsonify(error="No note_id provided"), 400
    get_current_game().read_notes.add(note_id)
    return jsonify(ok=True)


@navigation_bp.route('/party/invite', methods=['POST'], endpoint='party_invite')
def party_invite():
    """Invite an adjacent NPC to join the party (LLM accept) or DM-force join."""
    if not logged_in():
        return jsonify(error='Not logged in'), 401
    data = request.get_json(silent=True) or {}
    entity_uid = data.get('entity_uid') or data.get('entity_id')
    force = bool(data.get('force'))
    if not entity_uid:
        return jsonify(error='entity_uid is required'), 400
    current_game = get_current_game()
    game_session = get_game_session()
    username = session.get('username')
    entity = current_game.get_entity_by_uid(entity_uid)
    if entity is None:
        return jsonify(error='Entity not found'), 404
    from webapp.blueprints.helpers.sidekick_control import can_invite_entity, join_party_and_control
    from webapp.blueprints.helpers.template_globals import within_talking_distance
    if not can_invite_entity(game_session, entity):
        return jsonify(error='That creature cannot join the party'), 400
    is_dm = 'dm' in user_role()
    if not is_dm and not within_talking_distance(entity_uid):
        return jsonify(error='You must be nearby to invite them'), 400
    if force and not is_dm:
        return jsonify(error='Only the DM can force a join'), 403
    if force:
        join_party_and_control(entity, [username] if username else [])
        try:
            current_game.bump_render_epoch(username=username)
            get_socketio().emit('message', {'type': 'refresh_map'})
        except Exception:
            pass
        return jsonify(success=True, joined=True, entity_uid=entity_uid)
    speaker = current_game.get_pov_entity_for_user(username)
    if speaker is None:
        return jsonify(error='Select a character first'), 400
    from .helpers.runtime_state import get_conversation_service
    svc = get_conversation_service()
    if svc is None:
        join_party_and_control(entity, [username] if username else [])
        return jsonify(success=True, joined=True, entity_uid=entity_uid, note='joined without LLM')
    payload, status = svc.talk_response(
        {
            'entity_id': speaker.entity_uid,
            'targets': [entity_uid],
            'message': (
                '*invites you to join the adventuring party as a companion. '
                'If you accept, include [JOIN_PARTY] in your reply. '
                'If you decline, refuse in character without that tag.*'
            ),
            'volume': 'normal',
        },
        '',
        requesting_username=username,
    )
    return jsonify(payload), status


@navigation_bp.route('/party/sidekick_follow', methods=['POST'], endpoint='party_sidekick_follow')
def party_sidekick_follow():
    """Toggle auto-follow for an in-party sidekick (owner or DM).

    Backs the follow toggle shown on hover in the lower-left portrait dock.
    Only the sidekick's assigned owners (or the DM) may change it.
    """
    if not logged_in():
        return jsonify(error='Not logged in'), 401
    data = request.get_json(silent=True) or request.form or {}
    entity_uid = data.get('entity_uid') or data.get('entity_id')
    if not entity_uid:
        return jsonify(error='entity_uid is required'), 400
    current_game = get_current_game()
    game_session = get_game_session()
    username = session.get('username')
    entity = current_game.get_entity_by_uid(entity_uid) if entity_uid else None
    if entity is None:
        return jsonify(error='Entity not found'), 404
    from natural20.sidekick import (
        is_auto_follow_sidekick,
        is_in_party_sidekick,
        sidekick_owners,
    )
    from webapp.blueprints.helpers.sidekick_control import set_auto_follow_and_control
    if not is_in_party_sidekick(game_session, entity):
        return jsonify(error='entity is not an in-party sidekick'), 400
    is_dm = 'dm' in user_role()
    owners = sidekick_owners(game_session, entity)
    name = str(username or '').strip().lower()
    if not is_dm and name not in owners:
        return jsonify(error='You do not control this companion'), 403
    enabled = not is_auto_follow_sidekick(game_session, entity) if 'enabled' not in data else bool(data.get('enabled'))
    try:
        rec = set_auto_follow_and_control(entity, enabled)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    try:
        current_game.bump_render_epoch(username=username)
        get_socketio().emit('message', {'type': 'refresh_map'})
    except Exception:
        pass
    return jsonify(
        success=True,
        entity_uid=entity_uid,
        auto_follow=bool(rec.get('auto_follow')),
        record=rec,
    )
