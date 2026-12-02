"""DM blueprint — admin, entity management, inventory, and rest endpoints.

Extracted from webapp/app.py.
"""
import math
import os
import re
import uuid

from flask import Blueprint, request, jsonify, session, redirect, url_for, render_template

from natural20.actions.use_item_action import UseItemAction
from natural20.generic_controller import GenericController
from natural20.llm_controller import LlmMcpController
from natural20.player_character import PlayerCharacter
from natural20.progression import (
    adjusted_encounter_xp,
    award_xp_to_character,
    encounter_difficulty,
    encounter_xp,
    split_xp,
)
from natural20.web.web_controller import WebController

from .ai import DM_AI_CHAT_SESSION_KEY
from .helpers.auth_utils import user_role
from .helpers.entity_delete_undo import remove_entity_with_undo, undo_entity_delete
from .helpers.undo_tx import as_undo_step
from .helpers.npc_spawner_utils import (
    build_available_npc_entry,
    enrich_npc_spawner_entries,
)
from .helpers import campaign_library
from .helpers.object_spawner_utils import SPAWNER_CATEGORIES, build_available_objects_list
from .helpers.special_effects import special_effects_enabled, is_heavy_special_effect
from .helpers.template_globals import controller_of
from .helpers.runtime_state import (
    get_app,
    get_current_game,
    get_game_session,
    set_game_session,
    get_socketio,
    get_output_logger,
    get_llm_handler,
    get_logger,
    get_level,
    get_active_effects,
    get_game_context_provider,
    get_active_effects_map,
    get_perf_lock,
    get_perf_stats,
)

dm_bp = Blueprint('dm', __name__)


def _all_player_characters():
    seen = set()
    players = []
    current_game = get_current_game()
    for battle_map in (getattr(current_game, 'maps', {}) or {}).values():
        for entity in list(getattr(battle_map, 'entities', []) or []):
            if isinstance(entity, PlayerCharacter) and entity.entity_uid not in seen:
                seen.add(entity.entity_uid)
                players.append(entity)
    return players


def _party_size_for_encounter():
    """Count PCs plus in-party sidekicks (each sidekick counts as a character)."""
    try:
        from natural20.sidekick import iter_party_members
        members = iter_party_members(get_game_session())
        if members:
            return len(members)
    except Exception:
        pass
    return len(_all_player_characters())


def _resolve_player_characters(entity_uids=None):
    if not entity_uids:
        return _all_player_characters()
    players = []
    for entity_uid in entity_uids:
        entity = get_current_game().get_entity_by_uid(entity_uid)
        if not isinstance(entity, PlayerCharacter):
            continue
        players.append(entity)
    return players


def _serialize_xp_award(character, award):
    levels_available = character.pending_level_ups()
    return {
        'entity_uid': character.entity_uid,
        'name': character.label(),
        'amount': award.amount,
        'old_xp': award.old_xp,
        'new_xp': award.new_xp,
        'old_level': award.old_level,
        'eligible_level': character.eligible_level(),
        'levels_available': levels_available,
        'progress': character.xp_progress(),
    }


def _emit_xp_events(awards):
    payloads = []
    for character, award in awards:
        payload = _serialize_xp_award(character, award)
        payloads.append(payload)
        get_socketio().emit('message', {'type': 'xp_awarded', 'message': payload})
        if payload.get('levels_available', 0) > 0:
            get_socketio().emit('message', {'type': 'level_up_available', 'message': payload})
    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})
    return payloads


@dm_bp.route('/admin/saves', methods=['GET'])
def list_saves():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    saves = []
    try:
        save_dir = getattr(get_current_game(), 'save_dir', os.getcwd())
        for fname in get_current_game().list_states():
            try:
                path = fname if os.path.isabs(fname) else os.path.join(save_dir, fname)
                mtime = os.path.getmtime(path)
                size = os.path.getsize(path)
            except Exception:
                mtime = None
                size = None
            saves.append({
                'filename': fname,
                'mtime': mtime,
                'size': size,
            })
        # Include any additional save_* files not in list_states, for named saves
        try:
            for f in os.listdir(save_dir):
                if f.startswith('save_') and (f.endswith('.yml') or f.endswith('.yml.gz')) and f not in [s['filename'] for s in saves]:
                    try:
                        mtime = os.path.getmtime(os.path.join(save_dir, f))
                        size = os.path.getsize(os.path.join(save_dir, f))
                    except Exception:
                        mtime = None
                        size = None
                    saves.append({'filename': f, 'mtime': mtime, 'size': size})
        except Exception:
            pass

        # Sort by mtime desc if available
        saves.sort(key=lambda x: (x['mtime'] is not None, x['mtime']), reverse=True)
        return jsonify(saves=saves)
    except Exception as e:
        return jsonify(error=str(e)), 500


@dm_bp.route('/admin/save', methods=['POST'])
def admin_save():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    payload = request.get_json(silent=True) or {}
    name = payload.get('name')
    try:
        # Queue async save to avoid blocking request handler
        get_current_game().save_game_async(name=name)
        return jsonify(status='queued')
    except Exception as e:
        return jsonify(error=str(e)), 500


@dm_bp.route('/admin/load', methods=['POST'])
def admin_load():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    payload = request.get_json(silent=True) or {}
    filename = payload.get('filename')
    index = payload.get('index')
    try:
        # Load under lock to avoid race with in-flight actions
        with get_current_game().game_state_lock:
            if filename:
                # Pass through as relative; GameManagement.resolve will join with save_dir
                get_current_game().load_save(filename=filename)
            elif index is not None:
                try:
                    idx = int(index)
                except Exception:
                    return jsonify(error='index must be integer'), 400
                get_current_game().load_save(index=idx)
            else:
                # Load latest
                get_current_game().load_save()

        # Notify clients to refresh
        try:
            # Ensure all users reference the newly loaded battle map instance
            get_current_game().set_current_battle_map(get_current_game().get_current_battle_map())
        except Exception:
            pass
        # Update module-level session reference used by many routes
        try:
            set_game_session(get_current_game().game_session)
            from webapp.tts.preferences import refresh_campaign_delivery_mode

            refresh_campaign_delivery_mode(get_current_game().game_session.game_properties)
            try:
                import os
                from webapp.tts.vllm_campaign_voices import register_campaign_voices_if_needed

                register_campaign_voices_if_needed(
                    get_current_game().game_session.root_path,
                    provider_name=os.environ.get("TTS_PROVIDER", ""),
                )
            except Exception:
                pass
        except Exception:
            pass
        try:
            get_current_game().refresh_client_map()
        except Exception:
            pass
        # Ensure any tile/object overlays are rebuilt
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        get_socketio().emit('message', {'type': 'turn', 'message': {'game_time': get_current_game().game_session.game_time}})
        return jsonify(status='ok')
    except Exception as e:
        return jsonify(error=str(e)), 500


@dm_bp.route('/admin/manage_saves', methods=['GET'])
def admin_manage_saves():
    if not session.get('username'):
        return redirect(url_for('auth.login'))
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    return render_template('manage_saves.html', title='Manage Saves')


@dm_bp.route('/admin/manage_users', methods=['GET'])
def admin_manage_users():
    """DM-only: page to manage campaign logins, roles, and PC assignments."""
    if not session.get('username'):
        return redirect(url_for('auth.login'))
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    return render_template('manage_users.html', title='Manage Users')


@dm_bp.route('/admin/effect', methods=['POST'])
def admin_effect():
    """DM-only endpoint to broadcast visual effects to connected clients.
    Expects JSON: { effect: 'fog'|'rain'|'snow', action: 'start'|'stop'|'update', config: {...} }
    """
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    payload = request.get_json(silent=True) or {}
    effect = payload.get('effect')
    action = payload.get('action')
    config = payload.get('config') or {}
    scope = (payload.get('scope') or 'global').lower()  # 'global' or 'map'
    target_map_name = payload.get('map')  # optional explicit map name
    if not effect or not action:
        return jsonify(error='effect and action required'), 400
    if not special_effects_enabled() and action != 'stop' and (effect == 'map_default' or is_heavy_special_effect(effect)):
        return jsonify(error='Special effects are disabled by configuration'), 409
    try:
        # Validate and sanitize config per effect type
        def _hex_color(c):
            try:
                return bool(re.match(r'^#[0-9a-fA-F]{6}$', str(c)))
            except Exception:
                return False

        def _clamp(v, lo, hi, cast=float):
            try:
                vv = cast(v)
            except Exception:
                vv = lo
            return max(lo, min(hi, vv))

        def validate_effect_config(name, cfg):
            cfg = dict(cfg or {})
            if name == 'snow':
                cfg['intensity'] = _clamp(cfg.get('intensity', 0.6), 0.0, 1.0)
                cfg['wind'] = _clamp(cfg.get('wind', 0.0), -1.0, 1.0)
                cfg['speed'] = _clamp(cfg.get('speed', 1.0), 0.0, 3.0)
                cfg['flakeSize'] = _clamp(cfg.get('flakeSize', 1.0), 0.2, 3.0)
                cfg['turbulence'] = _clamp(cfg.get('turbulence', 0.35), 0.0, 1.0)
                cfg['gusts'] = bool(cfg.get('gusts', False))
                cfg['gustFreq'] = _clamp(cfg.get('gustFreq', 0.04), 0.0, 2.0)
                cfg['gustStrength'] = _clamp(cfg.get('gustStrength', 0.5), 0.0, 1.0)
                cfg['gustDuration'] = _clamp(cfg.get('gustDuration', 1.8), 0.0, 10.0)
                cfg['dof'] = _clamp(cfg.get('dof', 0.35), 0.0, 1.0)
                cfg['accumulationEnabled'] = bool(cfg.get('accumulationEnabled', False))
                cfg['accumulationRate'] = _clamp(cfg.get('accumulationRate', 0.02), 0.0, 1.0)
                cfg['accumulationMax'] = _clamp(cfg.get('accumulationMax', 0.35), 0.0, 1.0)
                if not _hex_color(cfg.get('accumulationColor', '#ffffff')):
                    cfg['accumulationColor'] = '#ffffff'
                if not _hex_color(cfg.get('color', '#ffffff')):
                    cfg['color'] = '#ffffff'
            elif name == 'rain':
                cfg['intensity'] = _clamp(cfg.get('intensity', 0.6), 0.0, 1.0)
                cfg['wind'] = _clamp(cfg.get('wind', 0.0), -1.0, 1.0)
                cfg['speed'] = _clamp(cfg.get('speed', 1.0), 0.0, 3.0)
                cfg['lightning'] = bool(cfg.get('lightning', False))
                cfg['lightningFreq'] = _clamp(cfg.get('lightningFreq', 0.01), 0.0, 1.0)
                cfg['lightningIntensity'] = _clamp(cfg.get('lightningIntensity', 1.0), 0.0, 3.0)
                if not _hex_color(cfg.get('color', '#a8c0e6')):
                    cfg['color'] = '#a8c0e6'
            elif name == 'fog':
                cfg['density'] = _clamp(cfg.get('density', 0.45), 0.0, 2.0)
                cfg['speed'] = _clamp(cfg.get('speed', 0.7), 0.0, 3.0)
                cfg['contrast'] = _clamp(cfg.get('contrast', 1.0), 0.2, 3.0)
                cfg['grain'] = _clamp(cfg.get('grain', 0.15), 0.0, 0.5)
                cfg['falloff'] = _clamp(cfg.get('falloff', 1.0), 0.0, 3.0)
                if not _hex_color(cfg.get('color', '#cfcfd6')):
                    cfg['color'] = '#cfcfd6'
            else:
                # unknown effect: keep as-is to avoid breaking custom effects
                cfg = cfg
            return cfg

        config = validate_effect_config(effect, config)

        # Broadcast to all connected clients
        payload = {'effect': effect, 'action': action, 'config': config}
        get_socketio().emit('effect:set', payload)
        # persist effect state per game so new clients or refreshed pages will re-apply the effect
        try:
            game_key = getattr(get_current_game().game_session, 'root_path', None) or getattr(get_game_session(), 'root_path', None) or get_level()
            if scope == 'map':
                # Determine target map name
                try:
                    if not target_map_name:
                        cur_map = get_current_game().get_map_for_user(session['username'])
                        target_map_name = getattr(cur_map, 'name', None)
                except Exception:
                    target_map_name = None

                if effect == 'map_default' and action == 'start':
                    # Clear per-map overrides and broadcast map default
                    try:
                        if game_key in get_active_effects_map() and target_map_name in get_active_effects_map()[game_key]:
                            prev = get_active_effects_map()[game_key].pop(target_map_name, {})
                        else:
                            prev = {}
                        for ef_name in list(prev.keys()):
                            try:
                                get_socketio().emit('effect:set', {'effect': ef_name, 'action': 'stop'})
                            except Exception:
                                pass
                        # emit map default
                        try:
                            cur_map = get_current_game().get_map_for_user(session['username'])
                            props = getattr(cur_map, 'properties', {}) or {}
                            map_def = props.get('default_effect')
                            if map_def:
                                get_socketio().emit('effect:set', map_def)
                        except Exception:
                            pass
                    except Exception:
                        pass
                else:
                    # Persist per-map override
                    get_active_effects_map().setdefault(game_key, {}).setdefault(target_map_name, {})
                    if action == 'stop':
                        # Remove this effect from the map overrides
                        try:
                            get_active_effects_map()[game_key][target_map_name].pop(effect, None)
                        except Exception:
                            pass
                    else:
                        get_active_effects_map()[game_key][target_map_name][effect] = {'effect': effect, 'action': 'start', 'config': config}
            else:
                # Global scope (existing behavior)
                if effect == 'map_default' and action == 'start':
                    # remove any DM-persisted effects for this game
                    prev = get_active_effects().pop(game_key, {})
                    for ef_name in list(prev.keys()):
                        try:
                            get_socketio().emit('effect:set', {'effect': ef_name, 'action': 'stop'})
                        except Exception:
                            pass
                    try:
                        cur_map = get_current_game().get_map_for_user(session['username'])
                        props = getattr(cur_map, 'properties', {}) or {}
                        map_def = props.get('default_effect')
                        if map_def:
                            get_socketio().emit('effect:set', map_def)
                    except Exception:
                        pass
                else:
                    if action == 'stop':
                        if game_key in get_active_effects() and effect in get_active_effects()[game_key]:
                            del get_active_effects()[game_key][effect]
                    else:
                        get_active_effects().setdefault(game_key, {})[effect] = {'effect': effect, 'action': 'start', 'config': config}
        except Exception:
            # non-fatal; proceed
            pass
        return jsonify(status='ok')
    except Exception as e:
        return jsonify(error=str(e)), 500


def _resolve_named_map(map_name=None):
    current_game = get_current_game()
    name = str(map_name or '').strip()
    maps = getattr(current_game, 'maps', None) or {}
    session_obj = get_game_session()
    sess_maps = getattr(session_obj, 'maps', None) or {}

    def _lookup(key):
        if not key:
            return None
        if key in maps:
            return maps[key]
        if key in sess_maps:
            return sess_maps[key]
        for collection in (maps, sess_maps):
            for map_key, battle_map in (collection or {}).items():
                if str(map_key) == key or str(getattr(battle_map, 'name', '') or '') == key:
                    return battle_map
        return None

    if name:
        found = _lookup(name)
        if found is not None:
            return found
    username = session.get('username')
    getter = getattr(current_game, 'get_map_for_user', None)
    if getter and username:
        return getter(username)
    return maps.get('index') or (next(iter(maps.values()), None) if maps else None)


def _emit_vtt3d_illumination(payload):
    event = {'type': 'vtt3d_illumination'}
    event.update(payload)
    get_socketio().emit('message', event)


@dm_bp.route('/admin/illumination', methods=['POST'])
def admin_illumination():
    """DM-only: set 3D global ambient illumination for the current (or named) map."""
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    payload = request.get_json(silent=True) or {}
    battle_map = _resolve_named_map(payload.get('map_name') or payload.get('map'))
    if battle_map is None:
        return jsonify(error='No map resolved'), 400
    reset = bool(payload.get('reset'))
    raw = payload.get('illumination')
    if reset or raw is None:
        value = None
    else:
        value = raw
    try:
        from natural20.web.vtt3d_illumination import apply_illumination

        game_session = get_game_session()
        if game_session is None:
            return jsonify(error='No game session'), 400
        lighting = apply_illumination(game_session, battle_map, value)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    _emit_vtt3d_illumination(lighting)
    return jsonify(status='ok', **lighting)


@dm_bp.route('/admin/perf', methods=['GET'])
def admin_perf():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    with get_perf_lock():
        routes = []
        for ep, b in get_perf_stats()['routes'].items():
            routes.append({
                'endpoint': ep,
                'count': b['count'],
                'avg_ms': round(b['total_ms'] / b['count'], 2) if b['count'] else 0,
                'max_ms': round(b['max_ms'], 2),
                'last_ms': round(b['last_ms'], 2),
                'slow': b['slow'],
            })
        routes.sort(key=lambda r: r['avg_ms'] * r['count'], reverse=True)
        snapshot = {
            'slow_threshold_ms': get_perf_stats()['slow_threshold_ms'],
            'routes': routes,
            'socket_emits': dict(get_perf_stats()['socket_emits']),
            'recent_slow': list(get_perf_stats()['recent_slow']),
        }
    return jsonify(snapshot)


@dm_bp.route('/admin/perf/reset', methods=['POST'])
def admin_perf_reset():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    with get_perf_lock():
        get_perf_stats()['routes'].clear()
        get_perf_stats()['socket_emits'].clear()
        get_perf_stats()['recent_slow'].clear()
    return jsonify(status='ok')
@dm_bp.route('/available_npcs', methods=['GET'])
def get_available_npcs():
    """Get list of available NPCs for spawning"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can access NPC list'), 403

    try:
        cached = getattr(get_app(), '_available_npcs_cache', None)
        if cached is None:
            # Use session.load_npcs() to get actual NPC instances with full data
            npcs = get_game_session().load_npcs()

            npc_list = [build_available_npc_entry(npc) for npc in npcs]
            npc_list.sort(key=lambda x: x['name'].lower())
            get_app()._available_npcs_cache = npc_list
            cached = npc_list

        battle_map = None
        try:
            battle_map = get_current_game().get_map_for_user(session['username'])
        except Exception:
            battle_map = None
        npc_list = enrich_npc_spawner_entries(get_game_session(), cached, battle_map)
        # Spawner UI: which types live in the campaign folder (deletable).
        owned = campaign_library.campaign_npc_stems(get_game_session())
        for item in npc_list:
            item['campaign_owned'] = item.get('id') in owned
        return jsonify(npcs=npc_list)

    except Exception as e:
        get_logger().error(f"Error getting available NPCs: {str(e)}")
        return jsonify(error='Failed to load NPCs'), 500

@dm_bp.route('/available_objects', methods=['GET'])
def get_available_objects():
    """Get list of available objects for spawning"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can access object list'), 403

    try:
        cached = getattr(get_app(), '_available_objects_cache', None)
        if cached is None:
            all_objects = get_game_session().load_yaml_file('items', 'objects')
            object_list = build_available_objects_list(all_objects)
            # Spawner UI: which entries the campaign file itself defines.
            defined = campaign_library.campaign_object_stems(get_game_session())
            for item in object_list:
                item['campaign_defined'] = item.get('id') in defined
            cached = {
                'objects': object_list,
                'categories': list(SPAWNER_CATEGORIES),
            }
            get_app()._available_objects_cache = cached

        return jsonify(cached)

    except Exception as e:
        get_logger().error(f"Error loading objects: {str(e)}")
        return jsonify(error=f'Failed to load objects: {str(e)}'), 500

@dm_bp.route('/spawn_npc', methods=['POST'])
@as_undo_step('dm_spawn_npc')
def spawn_npc():
    """Spawn an NPC at the specified coordinates"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can spawn NPCs'), 403
    
    if not request.json:
        return jsonify(error='No data provided'), 400
    
    npc_type = request.json.get('npc_type')
    x = request.json.get('x')
    y = request.json.get('y')
    duplicate = bool(request.json.get('duplicate'))

    if not npc_type or ((x is None or y is None) and not duplicate):
        return jsonify(error='Missing required parameters'), 400
    
    try:
        from natural20.map_set import spawn_or_move_npc

        battle_map = get_current_game().get_map_for_user(session['username'])

        try:
            result = spawn_or_move_npc(
                get_game_session(), npc_type, battle_map, x, y, group='b',
                duplicate=duplicate,
            )
        except FileNotFoundError:
            return jsonify(error=f'NPC type "{npc_type}" not found'), 400
        except ValueError as e:
            return jsonify(error=str(e)), 400

        placed_at = result.get('position') or [x, y]
        get_logger().info(
            f"DM {session['username']} {'moved' if result.get('moved') else 'spawned'} "
            f"{npc_type} at ({placed_at[0]}, {placed_at[1]})"
        )

        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})

        return jsonify(status='ok', **result)

    except Exception as e:
        get_logger().error(f"Error spawning NPC: {str(e)}")
        return jsonify(error=f'Failed to spawn NPC: {str(e)}'), 500

@dm_bp.route('/dm/library', methods=['POST'])
def campaign_library_admin():
    """Campaign-level spawner library edits (NPC / object types).

    Ops: ``create_npc``, ``delete_npc``, ``set_unique_npc``, ``create_object``,
    ``delete_object``. Adds/removes the corresponding YAML at the campaign
    level (see ``webapp/blueprints/helpers/campaign_library.py``).
    """
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can edit the campaign spawner library'), 403

    data = request.get_json(silent=True) or {}
    op = str(data.get('op') or '').strip()
    game_session = get_game_session()

    try:
        if op == 'create_npc':
            result = campaign_library.create_npc_type(
                game_session,
                name=data.get('name', ''),
                base_type=data.get('base_type'),
                unique=bool(data.get('unique')),
                fields={k: data.get(k) for k in
                        ('description', 'max_hp', 'default_ac', 'speed')
                        if k in data},
            )
        elif op == 'delete_npc':
            result = campaign_library.delete_npc_type(game_session, data.get('npc_type', ''))
        elif op == 'set_unique_npc':
            result = campaign_library.set_npc_unique(
                game_session, data.get('npc_type', ''), bool(data.get('unique', True)))
        elif op == 'create_object':
            result = campaign_library.create_object_type(
                game_session,
                name=data.get('name', ''),
                fields={k: data.get(k) for k in
                        ('id', 'description', 'category', 'color', 'passable',
                         'opaque', 'interactable', 'default_ac', 'max_hp',
                         'item_class', 'token')
                        if k in data},
            )
        elif op == 'delete_object':
            result = campaign_library.delete_object_type(game_session, data.get('object_id', ''))
        else:
            return jsonify(error=f'Unknown library op: {op or "(missing)"}'), 400
    except campaign_library.SpawnerLibraryError as e:
        return jsonify(error=str(e)), e.status
    except Exception as e:
        get_logger().error(f"Error in /dm/library op={op}: {str(e)}")
        return jsonify(error=f'Failed to update campaign library: {str(e)}'), 500

    campaign_library.invalidate_spawner_caches(get_app(), game_session)
    get_logger().info(f"DM {session['username']} campaign library {op}: {result}")
    return jsonify(status='ok', **result)

@dm_bp.route('/spawn_object', methods=['POST'])
@as_undo_step('dm_spawn_object')
def spawn_object():
    """Spawn an object at the specified coordinates"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can spawn objects'), 403
    
    if not request.json:
        return jsonify(error='No data provided'), 400
    
    object_type = request.json.get('object_type')
    x = request.json.get('x')
    y = request.json.get('y')
    
    if not object_type or x is None or y is None:
        return jsonify(error='Missing required parameters'), 400
    
    try:
        battle_map = get_current_game().get_map_for_user(session['username'])
        
        # Check if the position is within map bounds
        if (x < 0 or y < 0 or x >= battle_map.size[0] or y >= battle_map.size[1]):
            return jsonify(error='Position is outside map bounds'), 400
        
        # For objects, we allow placement on occupied squares (unlike NPCs)
        # Objects can be placed on top of terrain or other non-entity objects
        
        try:
            object_properties = get_game_session().load_object(object_type)
            if not object_properties:
                return jsonify(error=f'Object type "{object_type}" not found'), 400

            if not object_properties.get('placeable', True):
                return jsonify(error=f'Object type "{object_type}" is not placeable'), 400

            object_instance = battle_map.place_object(
                {**object_properties, 'type': object_type, 'entity_uid': str(uuid.uuid4())},
                x,
                y,
            )
            if object_instance is None:
                return jsonify(error=f'Failed to create object: {object_type}'), 400
        except Exception as e:
            return jsonify(error=f'Failed to create object: {str(e)}'), 400
        
        get_logger().info(f"DM {session['username']} spawned {object_type} at ({x}, {y})")
        
        # Notify all clients of the map update
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify(status='ok', entity_uid=object_instance.entity_uid)
        
    except Exception as e:
        get_logger().error(f"Error spawning object: {str(e)}")
        return jsonify(error=f'Failed to spawn object: {str(e)}'), 500

def _emit_delete_undo_notifications(game):
    """SocketIO refreshes after a delete / undo (shared by both routes)."""
    battle = game.get_current_battle()
    get_socketio().emit('message', {'type': 'initiative',
                                    'message': {'index': battle.current_turn_index if battle else None}})
    get_socketio().emit('message', {'type': 'turn', 'message': {}})
    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})


@dm_bp.route('/delete_entity', methods=['POST'])
def delete_entity():
    """Delete an entity from the battlefield"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can delete entities'), 403
    
    if not request.json:
        return jsonify(error='No data provided'), 400
    
    entity_uid = request.json.get('entity_uid')
    
    if not entity_uid:
        return jsonify(error='Missing entity_uid parameter'), 400
    
    try:
        # Find the entity across all maps
        entity = get_current_game().get_entity_by_uid(entity_uid)
        if not entity:
            return jsonify(error='Entity not found'), 404
        
        # Prefer the instance on the DM's viewed map, then the active set.
        view_map = get_current_game().get_map_for_user(session['username'])
        battle_map = None
        if view_map is not None and entity in getattr(view_map, 'entities', {}):
            battle_map = view_map
        else:
            battle_map = get_current_game().get_map_for_entity(entity)
        
        if not battle_map:
            return jsonify(error='Entity not found on any map'), 404
        # Capture undo state (position, battle membership, POV) and remove.
        remove_entity_with_undo(get_current_game(), entity, battle_map, session['username'])

        
        
        get_logger().info(f"DM {session['username']} deleted entity {entity.label()} ({entity_uid})")
        
        # Notify all clients of the map update
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify(status='ok', entity_uid=entity_uid)
        
    except Exception as e:
        get_logger().error(f"Error deleting entity: {str(e)}")
        return jsonify(error=f'Failed to delete entity: {str(e)}'), 500


@dm_bp.route('/undo_delete_entity', methods=['POST'])
def undo_delete_entity():
    """DM-only: restore the most recently deleted entity (Ctrl+Z).

    Re-places the token on its map (nearest free square if occupied),
    re-adds it to the active battle when it was removed mid-battle, and
    restores the DM's POV if it had been pointing at the deleted entity.
    """
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can undo entity deletions'), 403

    username = session['username']
    data = request.get_json(silent=True) or {}
    try:
        payload, status = undo_entity_delete(
            get_current_game(), get_game_session(), username, data.get('entity_uid'))
    except Exception as e:
        get_logger().error(f"Error undoing entity delete: {str(e)}")
        return jsonify(error=f'Failed to undo delete: {str(e)}'), 500

    if status == 200 and payload.get('status') == 'ok':
        get_logger().info(f"DM {username} undid deletion of {payload['name']} ({payload['entity_uid']})")
        _emit_delete_undo_notifications(get_current_game())
    return jsonify(payload), status


def _validated_pc_sheet_ref(game_session, sheet):
    """Guard against path traversal in client-supplied sheet refs."""
    if not sheet:
        return None
    ref = str(sheet)
    if ref.startswith(('/', '\\')) or '..' in ref.replace('\\', '/').split('/'):
        return None
    return ref


def spawn_pc_token(current_game, game_session, target_map, entity_uid, x, y, sheet=None):
    """Create a token for a PC that has no entity on any map yet.

    Used when the DM drags a character from the PC tray onto the map: the tray
    lists every campaign character sheet, but sheets that were never placed
    (via Place Party or edit mode) have no registered entity. Materializes
    the sheet and places it on ``target_map``. Returns the entity, or None
    when no entity/sheet can be resolved.
    """
    entity = None
    # Selectable / assigned characters (and map-declared player entries).
    try:
        from .helpers.pvp import ensure_character_entity_loaded

        entity = ensure_character_entity_loaded(entity_uid)
    except Exception:
        get_logger().exception(f"Failed to materialize character {entity_uid}")

    if entity is None and game_session is not None:
        try:
            from natural20.map_editor import find_character_sheet
            from natural20.player_character import PlayerCharacter

            sheet_ref = _validated_pc_sheet_ref(game_session, sheet) or \
                find_character_sheet(game_session, entity_uid)
            if sheet_ref:
                entity = PlayerCharacter.load(
                    game_session, sheet_ref, override={'entity_uid': str(entity_uid)}
                )
                game_session.register_entity(entity)
        except Exception:
            get_logger().exception(f"Failed to load character sheet for {entity_uid}")

    if entity is None:
        return None

    # Do not stack a new token on top of one that appeared meanwhile.
    if target_map.entity_at(int(x), int(y)):
        return None

    from natural20.map_set import place_entity_instance

    try:
        place_entity_instance(
            game_session, entity, target_map, int(x), int(y),
            group=getattr(entity, 'group', None) or 'a',
        )
    except Exception:
        get_logger().exception(f"Failed to place {entity_uid} on {getattr(target_map, 'name', '?')}")
        return None
    return entity


@dm_bp.route('/move_entity', methods=['POST'])
@as_undo_step('dm_move_entity_step')
def move_entity():
    """Move an existing entity, or spawn a PC token from its sheet when dragging
    a not-yet-placed PC from the DM tray onto the map."""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can move entities'), 403
    
    if not request.json:
        return jsonify(error='No data provided'), 400
    
    entity_uid = request.json.get('entity_uid')
    x = request.json.get('x')
    y = request.json.get('y')
    
    if not entity_uid or x is None or y is None:
        return jsonify(error='Missing required parameters'), 400
    
    try:
        # Find the entity across all maps
        entity = get_current_game().get_entity_by_uid(entity_uid)
        
        # Get the target map (current map for user)
        target_map = get_current_game().get_map_for_user(session['username'])
        
        # Check if the position is within map bounds
        if (x < 0 or y < 0 or x >= target_map.size[1] or y >= target_map.size[0]):
            return jsonify(error='Position is outside map bounds'), 400
        
        # Check if the position is occupied by another entity
        if target_map.entity_at(x, y):
            return jsonify(error='Position is occupied'), 400
        
        # PC tray drag: materialize + place a token for sheets that have no
        # entity on any map yet (never placed via Place Party or edit mode).
        if entity is None:
            entity = spawn_pc_token(
                get_current_game(), get_game_session(), target_map,
                entity_uid, x, y, request.json.get('sheet'),
            )
            if entity is None:
                return jsonify(error=(
                    f'Entity "{entity_uid}" not found: it is not on any map and no '
                    'character sheet matches this uid. Re-open the PC tray, or use '
                    'Place Party / edit mode to place it.'
                )), 400
            get_logger().info(
                f"DM {session['username']} spawned PC {entity.label()} at ({x}, {y}) "
                f"on map {getattr(target_map, 'name', '?')}"
            )
            get_current_game().bump_render_epoch()
            get_socketio().emit('message', {'type': 'refresh_map'})
            return jsonify(status='ok', entity_uid=entity_uid, spawned=True)
        
        # Operate on the instance in the destination map's set, never a twin elsewhere.
        session_obj = get_game_session()
        current_map = None
        if session_obj is not None:
            current_map = session_obj.map_for_entity(
                entity, map_set=session_obj.map_set_for(getattr(target_map, 'name', None))
            )
        if current_map is None and entity in getattr(target_map, 'entities', {}):
            current_map = target_map
        if current_map is None:
            return jsonify(error='Entity has no token on this map set; use Place Party'), 400
        
        # Remove from current map if it's on a different map in the same set
        if current_map and current_map != target_map:
            if session_obj is not None and not session_obj.same_map_set(current_map.name, target_map.name):
                return jsonify(error='Cannot move tokens across map sets; use Place Party or Activate Map Set'), 400
            current_map.remove(entity)
        elif current_map == target_map:
            # Just move within the same map
            current_map.remove(entity)
        
        # Add to target map at new position
        target_map.add(entity, x, y, entity.group)
        
        get_logger().info(f"DM {session['username']} moved entity {entity.label()} to ({x}, {y})")
        get_current_game().bump_render_epoch()
        
        # Notify all clients of the map update
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify(status='ok', entity_uid=entity_uid)
        
    except Exception as e:
        get_logger().error(f"Error moving entity: {str(e)}")
        return jsonify(error=f'Failed to move entity: {str(e)}'), 500

@dm_bp.route('/available_pcs', methods=['GET'])
def available_pcs():
    """Get available player characters for spawning"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can access player characters'), 403
    
    try:
        from natural20.map_editor import character_sheet_ref

        game_session = get_game_session()
        characters = game_session.load_characters_with_paths()

        pc_list = []
        for sheet_path, char in characters:
            # Sheets without an explicit entity_uid get a random uid per load;
            # use the file stem so edit-mode placements stay stable.
            pc_list.append({
                'entity_uid': str(char.properties.get('entity_uid') or sheet_path.stem),
                'sheet': character_sheet_ref(game_session, sheet_path),
                'name': char.name,
                'label': char.label(),
                'token_image': char.token_image(),
                'class_and_level': char.class_and_level() if hasattr(char, 'class_and_level') else [],
                'race': char.race() if hasattr(char, 'race') else 'Unknown'
            })
        
        # Sort alphabetically by name
        pc_list.sort(key=lambda x: x['name'])
        
        return jsonify(status='ok', pcs=pc_list)
        
    except Exception as e:
        get_logger().error(f"Error loading player characters: {str(e)}")
        return jsonify(error=f'Failed to load player characters: {str(e)}'), 500

@dm_bp.route('/update_npc', methods=['POST'])
def update_npc():
    """Update NPC properties (name, group, description, backstory)"""
    # Check if user is DM
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can update NPCs'), 403
    
    if not request.json:
        return jsonify(error='No data provided'), 400
    
    entity_id = request.json.get('entity_id')
    name = request.json.get('name')
    group = request.json.get('group')
    description = request.json.get('description')
    backstory = request.json.get('backstory')
    outward_appearance = request.json.get('outward_appearance')
    
    if not entity_id:
        return jsonify(error='Missing entity_id parameter'), 400
    
    try:
        battle_map = get_current_game().get_map_for_user(session['username'])
        entity = battle_map.entity_by_uid(entity_id)
        
        if not entity:
            return jsonify(error='Entity not found'), 404
        
        if not entity.is_npc():
            return jsonify(error='Can only update NPCs'), 400
        
        # Update properties
        if name is not None:
            if name.strip():
                entity.properties['label'] = name.strip()
            elif 'label' in entity.properties:
                del entity.properties['label']  # Remove custom label to fall back to original name
        
        if group is not None and group in ['a', 'b', 'c']:
            entity.group = group
            entity.properties['group'] = group
        
        if description is not None:
            entity.properties['description'] = description.strip()
        
        if backstory is not None:
            entity.properties['backstory'] = backstory.strip()

        if outward_appearance is not None:
            cleaned = outward_appearance.strip()
            if cleaned:
                entity.properties['outward_appearance'] = cleaned
            else:
                entity.properties.pop('outward_appearance', None)
                entity.properties.pop('appearance', None)
        
        get_logger().info(f"DM {session['username']} updated NPC {entity_id}: name='{name}', group='{group}'")
        
        # Notify all clients of the entity update (in case name/group affects display)
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify(success=True)
        
    except Exception as e:
        get_logger().error(f"Error updating NPC: {str(e)}")
        return jsonify(error=f'Failed to update NPC: {str(e)}'), 500

@dm_bp.route('/update_npc_default_controller', methods=['POST'])
def update_npc_default_controller():
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    try:
        data = request.get_json() if request.is_json else request.form
        new_value = data.get('value')
        from webapp.ai_config import is_controller_spec
        if not is_controller_spec(new_value):
            return jsonify({'success': False, 'error': 'Invalid controller value'}), 400
        get_current_game().npc_controller = new_value
        return jsonify({'success': True, 'npc_default_controller': get_current_game().npc_controller})
    except Exception as e:
        get_logger().error(f"Failed to update npc_default_controller: {e}")
        return jsonify({'success': False, 'error': str(e)}), 500



@dm_bp.route('/add', methods=['GET'])
@as_undo_step('dm_add_combatant')
def add():
    battle_map = get_current_game().get_map_for_user(session['username'])
    battle = get_current_game().get_current_battle()
    entity_uid = request.args.get('id')
    entity = battle_map.entity_by_uid(entity_uid)
    if entity is None:
        return jsonify(error='Entity not found'), 404

    if battle:
        # Mid-battle add: actually roll initiative for the new entity, build
        # a controller for it, and slot it in to act NEXT (i.e. at the "top"
        # of the remaining round) without disturbing the current turn.
        if 'dm' not in user_role():
            return jsonify(error='Only DMs can add entities to an active battle'), 403

        # If already in the battle, no-op (idempotent), but still return the
        # rendered turn-order row so the caller doesn't break.
        already_in_battle = entity in battle.entities

        default_group = (getattr(entity, 'group', None)
                         or ('a' if isinstance(entity, PlayerCharacter) else 'b'))

        if not already_in_battle:
            controller = get_current_game().build_combat_controller_for_entity(entity)
            if controller is None:
                controller = GenericController(get_game_session())
            try:
                controller.register_handlers_on(entity)
            except Exception:
                pass

            with get_current_game().game_state_lock:
                # Add to the battle (don't auto-add to initiative; we want to
                # control placement so the new entity acts next this round).
                battle.add(entity, default_group, controller=controller)
                # Roll initiative for the new entity and insert it directly
                # after the current turn so it acts on this round at the
                # "top" relative to whoever still has to go.
                state = battle.entities.get(entity)
                if state is not None:
                    try:
                        state['initiative'] = entity.initiative(battle)
                    except Exception:
                        state['initiative'] = 0
                    # Make sure it's not already in combat_order, then insert
                    # right after the current actor.
                    if entity not in battle.combat_order:
                        insert_at = (battle.current_turn_index + 1) if battle.combat_order else 0
                        battle.combat_order.insert(insert_at, entity)

        get_socketio().emit('message', {'type': 'initiative', 'message': {'index': battle.current_turn_index}})
        get_socketio().emit('message', {'type': 'turn', 'message': {}})
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        # Return the rendered turn-order row so the existing client code
        # (which appends the response to #turn-order) keeps working.
        return render_template('add.html', entity=entity, is_pc=isinstance(entity, PlayerCharacter),
                               entity_group=default_group,
                               default_controller=('manual' if isinstance(entity, PlayerCharacter)
                                                   else get_current_game().effective_npc_combat_controller()))
    else:
        is_pc = isinstance(entity, PlayerCharacter)
        default_controller = 'manual' if is_pc else get_current_game().effective_npc_combat_controller()
        return render_template('add.html', entity=entity, is_pc=is_pc,
                               entity_group=(getattr(entity, 'group', None)
                                             or ('a' if is_pc else 'b')),
                               default_controller=default_controller)


@dm_bp.route('/remove_from_battle', methods=['POST'])
@as_undo_step('dm_remove_combatant')
def remove_from_battle():
    """DM-only: remove an entity from the active battle's initiative without
    removing it from the map. The entity becomes a non-participant again and
    can act/move freely (subject to lazy-add rules)."""
    if 'dm' not in user_role():
        return jsonify(error='Only DMs can modify the initiative'), 403
    battle = get_current_game().get_current_battle()
    if not battle:
        return jsonify(error='No active battle'), 400
    data = request.get_json(silent=True) or request.form
    entity_uid = data.get('entity_uid') or data.get('id')
    if not entity_uid:
        return jsonify(error='Missing entity_uid'), 400
    entity = get_current_game().get_entity_by_uid(entity_uid)
    if entity is None:
        return jsonify(error='Entity not found'), 404
    with get_current_game().game_state_lock:
        if entity in battle.entities or entity in battle.combat_order:
            battle.remove(entity, from_map=False)
        # If we just removed the last combatant on one side the battle may
        # be over; check and clean up so non-participants can act freely.
        try:
            if battle.battle_ends():
                get_current_game().end_current_battle()
        except Exception:
            pass
    get_socketio().emit('message', {'type': 'initiative',
                              'message': {'index': battle.current_turn_index if get_current_game().get_current_battle() else None}})
    get_socketio().emit('message', {'type': 'turn', 'message': {}})
    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})
    return jsonify(status='ok')


@dm_bp.route('/tracks', methods=['GET'])
def get_tracks():
    try:
        from webapp.app import SOUNDTRACKS
    except ImportError:
        SOUNDTRACKS = []
    current_soundtrack = get_current_game().current_soundtrack
    tracks = []
    for index, track in enumerate(SOUNDTRACKS):
        track_data = {
            'id': track['name'],
            'url': track['file'],
            'name': track['name'],
        }
        tracks.append(track_data)
    if current_soundtrack:
        current_soundtrack_name = current_soundtrack['name']
    else:
        current_soundtrack_name = None
    print(f"current soundtrack {current_soundtrack_name}")
    return render_template('soundtrack.jinja', tracks=tracks, current_soundtrack=current_soundtrack, current_soundtrack_name=current_soundtrack_name)

@dm_bp.route('/sound', methods=['POST'])
def sound():
    track_id = request.json.get('track_id', 'background')

    get_current_game().play_soundtrack(track_id)
    return jsonify(status='ok')

@dm_bp.route('/volume', methods=['POST'])
def set_volume():
    volume = int(request.json['volume'])
    get_current_game().set_volume(volume)
   
    return jsonify(status='ok')

@dm_bp.route('/seek', methods=['POST'])
def seek():
    time_s = int(request.json['time'])
    get_current_game().seek_soundtrack(time_s)
    return jsonify(status='ok')



@dm_bp.route('/unequip', methods=['POST'])
@as_undo_step('dm_unequip')
def unequip():
    game = get_current_game()
    battle_map = game.get_map_for_user(session['username'])
    entity_id = request.form['id']
    item_id = request.form['item_id']
    entity = battle_map.entity_by_uid(entity_id)
    if entity:
        entity.unequip(item_id)
        # Invalidate the /update render cache so the client re-renders the map
        # with the new lighting state (e.g. removing a torch in a dark room).
        game.recalc_lights_for_user(session['username'])
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        return jsonify(status='ok')
    return jsonify(error="Entity not found"), 404

@dm_bp.route('/equip', methods=['POST'])
@as_undo_step('dm_equip')
def equip():
    game = get_current_game()
    battle_map = game.get_map_for_user(session['username'])
    entity_id = request.form['id']
    item_id = request.form['item_id']
    container_name = (request.form.get('container_name') or '').strip()
    entity = battle_map.entity_by_uid(entity_id)
    if entity:
        if container_name and hasattr(entity, 'retrieve_item'):
            ok, reason = entity.retrieve_item(container_name, item_id, 1, getattr(entity, 'session', None))
            if not ok:
                return jsonify(error=reason or 'Item is not in that container'), 400
        entity.equip(item_id)
        # Invalidate the /update render cache so the client re-renders the map
        # with the new lighting state (e.g. equipping a torch in a dark room).
        game.recalc_lights_for_user(session['username'])
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        return jsonify(status='ok')

    return jsonify(error="Entity not found"), 404


@dm_bp.route('/attunement', methods=['POST'])
@as_undo_step('dm_attunement')
def attunement():
    """Attune to / end attunement to / cancel a pending change for a magic item.

    Form or JSON: ``id``, ``item_id``, ``op`` (attune|end|cancel), optional
    ``force`` (DM only: apply immediately, waiving the rest and prerequisites)."""
    from natural20.utils.attunement import (
        AttunementError, attunement_status, cancel_pending, request_attunement, request_end,
    )
    data = request.get_json(silent=True) or request.form
    entity_id = data.get('id') or data.get('entity_id')
    item_id = (data.get('item_id') or '').strip()
    op = (data.get('op') or 'attune').strip().lower()
    force = str(data.get('force') or '').lower() in ('1', 'true', 'yes', 'on')
    if not entity_id or not item_id:
        return jsonify(success=False, error='Missing id or item_id'), 400
    if op not in ('attune', 'end', 'cancel'):
        return jsonify(success=False, error="op must be 'attune', 'end' or 'cancel'"), 400
    if not _can_act_for_entity(entity_id):
        return jsonify(success=False, error='Forbidden'), 403
    if force and 'dm' not in user_role():
        return jsonify(success=False, error='Only the DM may change attunement immediately'), 403

    game = get_current_game()
    battle_map = game.get_map_for_user(session['username'])
    entity = battle_map.entity_by_uid(entity_id) if battle_map is not None else None
    if entity is None:
        entity = game.get_entity_by_uid(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    battle = game.get_current_battle()
    try:
        if op == 'attune':
            result = request_attunement(entity, item_id, battle=battle, force=force)
        elif op == 'end':
            result = request_end(entity, item_id, battle=battle, force=force)
        else:
            result = cancel_pending(entity, item_id)
    except AttunementError as exc:
        return jsonify(success=False, error=str(exc)), 400

    if result.get('status') in ('attuned', 'ended'):
        game.recalc_lights_for_user(session['username'])
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
    status = attunement_status(entity)
    return jsonify(success=True, op=op, result=result,
                   attuned=[r['item'] for r in status['items'] if r['attuned']],
                   pending=status['pending'], limit=status['limit'], count=status['count'])


@dm_bp.route('/dm/teleport_destinations', methods=['GET', 'POST'])
def teleport_destinations():
    """DM panel + MCP for per-entity Teleport destination databases.

    GET  ?entity_uid=  → caster options, maps, anchors and that entity's list
    POST (JSON)        → op=list|add|update|delete|set_familiarity plus the
                         destination fields (see helpers/teleport_destinations.py).
    """
    from .helpers.teleport_destinations import (
        anchor_options, apply_op, caster_options, destination_view, map_options,
    )
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    game_session = get_game_session()
    entity_uid = (request.args.get('entity_uid') or '').strip()
    if request.method == 'GET':
        entity = game_session.entity_by_uid(entity_uid) if entity_uid else None
        return jsonify(
            casters=caster_options(game_session),
            maps=map_options(game_session),
            anchors=(anchor_options(game_session) if entity is None else
                     anchor_options(game_session, exclude_uid=entity.entity_uid)),
            destinations=(destination_view(entity) if entity is not None else []),
            familiarity_options=[
                {'value': value, 'label': label}
                for value, label in [
                    ('permanent_circle', 'Permanent circle'),
                    ('linked_object', 'Linked object'),
                    ('very_familiar', 'Very familiar'),
                    ('seen_casually', 'Seen casually'),
                    ('viewed_once', 'Viewed once or described'),
                    ('false', 'False destination'),
                ]
            ],
        )
    data = request.get_json(silent=True) or request.form.to_dict()
    try:
        result = apply_op(game_session, data)
    except ValueError as exc:
        return jsonify(status='error', error=str(exc)), 400
    return jsonify(result)


@dm_bp.route('/dm/battle_script', methods=['GET', 'POST'])
def battle_script():
    """DM panel + MCP for map battle scripts (docs/BATTLE_SCRIPTS.md).

    GET               → one row per map carrying a ``battle_script:``
    POST (JSON)       → op=list|run|reset, optional map / id / force.
    Runs are allowed even while edit mode is on: the auto-arm is what edit
    mode suppresses, the DM may always start a scripted battle manually.
    """
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    from webapp.scripted_battles import battle_script_status, run_battle_script
    game = get_current_game()
    if request.method == 'GET':
        return jsonify(scripts=battle_script_status(game))
    data = request.get_json(silent=True) or request.form.to_dict()
    op = str(data.get('op') or 'list').lower()
    try:
        if op == 'list':
            return jsonify(scripts=battle_script_status(game))
        if op == 'run':
            battle = run_battle_script(
                game,
                map_name=(data.get('map') or None),
                sid=(data.get('id') or None),
                force=bool(data.get('force', True)),
            )
            return jsonify(status='ok',
                           started=battle is not None,
                           scripts=battle_script_status(game))
        if op == 'reset':
            from natural20.scripting import reset_script_run
            from natural20.scripting.battle_script import (
                battle_script_for_map, script_id as _compute_script_id)
            session_state = game.game_session
            target = str(data.get('id') or data.get('map') or '')
            reset_uids = []
            for name, battle_map in (getattr(game, 'maps', None) or {}).items():
                script = battle_script_for_map(session_state, battle_map)
                if not script:
                    continue
                sid = _compute_script_id(script, battle_map)
                if target and target not in (sid, name):
                    continue
                reset_script_run(session_state, sid)
                reset_uids.append(sid)
            game._battle_scripts_armed = False
            return jsonify(status='ok', reset=reset_uids,
                           scripts=battle_script_status(game))
    except ValueError as exc:
        return jsonify(status='error', error=str(exc)), 400
    return jsonify(status='error', error=f'unknown op {op!r}'), 400


@dm_bp.route('/dm/items_catalog', methods=['GET'])
def dm_items_catalog():
    """Return the full catalog of items (weapons + equipment + objects) for DM autocomplete."""
    if 'dm' not in user_role():
        return jsonify(error='DM access required'), 403

    query = (request.args.get('q') or '').strip().lower()
    catalog = []

    def _push(name, payload, category):
        if not isinstance(payload, dict):
            return
        label = payload.get('label') or payload.get('name') or str(name)
        entry = {
            'name': str(name),
            'label': str(label),
            'category': category,
            'type': payload.get('type') or payload.get('subtype') or category,
            'image': payload.get('image') or str(name),
            'weight': payload.get('weight'),
            'cost': payload.get('cost'),
        }
        if query and query not in entry['name'].lower() and query not in entry['label'].lower():
            return
        catalog.append(entry)

    try:
        for name, payload in (get_game_session().load_weapons() or {}).items():
            _push(name, payload, 'weapon')
    except Exception:
        pass
    try:
        for name, payload in (get_game_session().load_all_equipments() or {}).items():
            _push(name, payload, 'equipment')
    except Exception:
        pass
    try:
        objects = get_game_session().load_yaml_file('items', 'objects') or {}
        for name, payload in objects.items():
            _push(name, payload, 'object')
    except Exception:
        pass

    catalog.sort(key=lambda e: (e['category'], e['label'].lower()))
    return jsonify(items=catalog)


def _dm_resolve_entity(entity_id):
    """Locate an entity (or object with inventory) by uid for DM operations."""
    entity = get_current_game().get_entity_by_uid(entity_id)
    if entity is not None:
        return entity
    maps_attr = getattr(get_current_game(), 'maps', None)
    if maps_attr:
        for battle_map in maps_attr.values():
            try:
                ent = battle_map.object_by_uid(entity_id)
            except Exception:
                ent = None
            if ent is not None:
                return ent
    return None


@dm_bp.route('/dm/inventory', methods=['GET'])
def dm_inventory_get():
    """Return current inventory of an entity for DM editing."""
    if 'dm' not in user_role():
        return jsonify(error='DM access required'), 403
    entity_id = request.args.get('id')
    if not entity_id:
        return jsonify(error='Missing id'), 400
    entity = _dm_resolve_entity(entity_id)
    if entity is None:
        return jsonify(error='Entity not found'), 404

    items = []
    for name, info in (getattr(entity, 'inventory', {}) or {}).items():
        try:
            details = get_game_session().load_thing(name) or {}
        except Exception:
            details = {}
        items.append({
            'name': str(name),
            'label': details.get('label') or details.get('name') or str(name),
            'qty': int(info.get('qty', 0)) if isinstance(info, dict) else 0,
            'type': details.get('type') or info.get('type') if isinstance(info, dict) else None,
            'image': details.get('image') or str(name),
        })
    items.sort(key=lambda e: e['label'].lower())
    return jsonify(entity_id=entity_id, items=items)


@dm_bp.route('/dm/inventory/add', methods=['POST'])
@as_undo_step('dm_inventory_add')
def dm_inventory_add():
    """DM: add an item (by catalog name) to an entity's inventory."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403
    data = request.get_json(silent=True) or request.form
    entity_id = (data.get('entity_id') or '').strip()
    item_name = (data.get('item_name') or '').strip()
    try:
        qty = int(data.get('qty', 1))
    except (TypeError, ValueError):
        qty = 1
    if not entity_id or not item_name:
        return jsonify(success=False, error='entity_id and item_name are required'), 400
    if qty <= 0:
        return jsonify(success=False, error='qty must be positive'), 400

    entity = _dm_resolve_entity(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    try:
        source_item = get_game_session().load_thing(item_name)
    except Exception:
        source_item = None
    if source_item is None:
        return jsonify(success=False, error=f'Unknown item: {item_name}'), 404

    try:
        entity.add_item(item_name, amount=qty)
    except Exception as exc:
        return jsonify(success=False, error=f'Failed to add item: {exc}'), 500

    try:
        get_output_logger().log(
            f"DM gave {qty} x {source_item.get('label') or source_item.get('name') or item_name} to {entity.label()}",
            visibility='dm_only',
        )
    except Exception:
        pass

    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})
    new_qty = int((entity.inventory.get(item_name) or {}).get('qty', 0))
    return jsonify(success=True, item_name=item_name, qty=new_qty)


@dm_bp.route('/dm/inventory/remove', methods=['POST'])
@as_undo_step('dm_inventory_remove')
def dm_inventory_remove():
    """DM: remove (or decrement) an item from an entity's inventory."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403
    data = request.get_json(silent=True) or request.form
    entity_id = (data.get('entity_id') or '').strip()
    item_name = (data.get('item_name') or '').strip()
    all_flag = bool(data.get('all'))
    try:
        qty = int(data.get('qty', 1))
    except (TypeError, ValueError):
        qty = 1
    if not entity_id or not item_name:
        return jsonify(success=False, error='entity_id and item_name are required'), 400

    entity = _dm_resolve_entity(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    inventory = getattr(entity, 'inventory', None) or {}
    if item_name not in inventory:
        # Allow removing equipped items as well.
        try:
            equipped = list(entity.properties.get('equipped', []) or [])
        except Exception:
            equipped = []
        if item_name in equipped:
            try:
                entity.unequip(item_name, transfer_inventory=False)
            except Exception as exc:
                return jsonify(success=False, error=f'Failed to unequip: {exc}'), 500
            get_current_game().bump_render_epoch()
            get_socketio().emit('message', {'type': 'refresh_map'})
            return jsonify(success=True, item_name=item_name, qty=0)
        return jsonify(success=False, error='Entity does not have that item'), 404

    current_qty = int((inventory.get(item_name) or {}).get('qty', 0))
    drop = current_qty if all_flag else max(1, qty)
    try:
        entity.remove_item(item_name, amount=drop)
    except Exception as exc:
        return jsonify(success=False, error=f'Failed to remove item: {exc}'), 500

    try:
        get_output_logger().log(
            f"DM removed {drop} x {item_name} from {entity.label()}",
            visibility='dm_only',
        )
    except Exception:
        pass

    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})
    new_qty = int((entity.inventory.get(item_name) or {}).get('qty', 0))
    return jsonify(success=True, item_name=item_name, qty=new_qty)


@dm_bp.route('/dm/container/contents', methods=['GET'])
def dm_container_contents():
    """DM: get contents of a container item."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403

    entity_id = request.args.get('entity_id', '').strip()
    container_name = request.args.get('container_name', '').strip()

    if not entity_id or not container_name:
        return jsonify(success=False, error='entity_id and container_name are required'), 400

    entity = _dm_resolve_entity(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    game_session = getattr(entity, 'session', None) or get_game_session()
    if not hasattr(entity, 'is_container') or not entity.is_container(container_name, game_session):
        return jsonify(success=False, error='Item is not a container'), 404

    status = entity.container_status(container_name, game_session)
    status['stowable_items'] = entity.stowable_inventory_items(container_name, game_session)
    return jsonify(success=True, contents=status.get('contents', []), status=status)


@dm_bp.route('/dm/container/add', methods=['POST'])
@as_undo_step('dm_container_add')
def dm_container_add():
    """DM: add an item to a container."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403

    data = request.get_json(silent=True) or request.form
    entity_id = (data.get('entity_id') or '').strip()
    container_name = (data.get('container_name') or '').strip()
    item_name = (data.get('item_name') or '').strip()
    try:
        qty = int(data.get('qty', 1))
    except (TypeError, ValueError):
        qty = 1

    if not entity_id or not container_name or not item_name:
        return jsonify(success=False, error='entity_id, container_name, and item_name are required'), 400

    entity = _dm_resolve_entity(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    game_session = getattr(entity, 'session', None) or get_game_session()
    inv_entry = (getattr(entity, 'inventory', None) or {}).get(item_name)
    try:
        available_qty = int((inv_entry or {}).get('qty', 0) or 0)
    except (TypeError, ValueError):
        available_qty = 0

    if inv_entry and available_qty >= qty:
        ok, reason = entity.stow_item(container_name, item_name, qty, session=game_session)
    else:
        ok, reason = entity.add_to_container_checked(
            container_name, item_name, qty, session=game_session
        )
    if not ok:
        return jsonify(success=False, error=reason or 'Failed to add item to container'), 400

    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})
    status = entity.container_status(container_name, game_session)
    return jsonify(success=True, status=status)


@dm_bp.route('/dm/container/remove', methods=['POST'])
@as_undo_step('dm_container_remove')
def dm_container_remove():
    """DM: remove an item from a container."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403

    data = request.get_json(silent=True) or request.form
    entity_id = (data.get('entity_id') or '').strip()
    container_name = (data.get('container_name') or '').strip()
    item_name = (data.get('item_name') or '').strip()
    try:
        qty = int(data.get('qty', 1))
    except (TypeError, ValueError):
        qty = 1

    if not entity_id or not container_name or not item_name:
        return jsonify(success=False, error='entity_id, container_name, and item_name are required'), 400

    entity = _dm_resolve_entity(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    game_session = getattr(entity, 'session', None) or get_game_session()
    if not entity.remove_from_container(container_name, item_name, qty):
        return jsonify(success=False, error='Failed to remove item from container'), 400

    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})
    status = entity.container_status(container_name, game_session)
    return jsonify(success=True, status=status)


@dm_bp.route('/equipment', methods=['GET'])
def get_equipment():
    battle_map = get_current_game().get_map_for_user(session['username'])
    entity_id = request.args.get('id')
    entity = battle_map.entity_by_uid(entity_id)
    if entity:
        return render_template('equipment.html', entity=entity, role=user_role())
    return jsonify(error="Entity not found"), 404


@dm_bp.route('/item_card', methods=['GET'])
def get_item_card():
    """Render the character-sheet item card for an inventory or equipped item."""
    entity_id = request.args.get('id')
    item_name = request.args.get('item')
    container_name = (request.args.get('container') or '').strip() or None
    if not entity_id or not item_name:
        return jsonify(error="Missing required id or item"), 400

    battle_map = get_current_game().get_map_for_user(session['username'])
    entity = battle_map.entity_by_uid(entity_id) if battle_map is not None else None
    if entity is None:
        entity = get_current_game().get_entity_by_uid(entity_id)
    if not entity:
        return jsonify(error="Entity not found"), 404

    card = entity.item_card(item_name, container_name=container_name)
    if not card:
        return jsonify(error="Item not found"), 404
    return render_template('_item_card.html', entity=entity, item=card, role=user_role())

@dm_bp.route('/usable_items', methods=['GET'])
def usable_items():
    battle_map = get_current_game().get_map_for_user(session['username'])
    entity_id = request.args.get('id', None)
    if not entity_id:
        return jsonify({"error": "entity_id parameter is required"}), 400
    entity = battle_map.entity_by_uid(entity_id) if battle_map is not None else None
    if entity is None:
        entity = get_current_game().get_entity_by_uid(entity_id)

    if not entity:
        return jsonify({"error": f"Entity with id {entity_id} not found"}), 404
    available_items = entity.usable_items()
    available_items.sort(key=lambda item: item['name'])
    action = UseItemAction(get_game_session(), entity, 'use_item')
    return render_template('usable_items.html', entity=entity, usable_items=available_items, action=action)

 

    return jsonify({
        'volume': volume,
        'distance_ft': range_ft,
        'entities': response
    })

@dm_bp.route('/update_group', methods=['POST'])
@as_undo_step('dm_update_group')
def update_group():
    if not request.is_json:
        return jsonify(error='Request must be JSON'), 400
    
    data = request.get_json()
    if not data or 'entity_uid' not in data or 'group' not in data:
        return jsonify(error='Missing required parameters'), 400

    entity_uid = data['entity_uid']
    new_group = data['group']
    
    battle = get_current_game().get_current_battle()
    if not battle:
        return jsonify(error='No active battle'), 400

    entity = get_current_game().get_entity_by_uid(entity_uid)
    if not entity:
        return jsonify(error='Entity not found'), 404

    # Update the entity's group in the battle
    if entity in battle.entities:
        old_group = battle.entities[entity]['group']
        battle.entities[entity]['group'] = new_group
        
        # Update the groups dictionary
        if old_group in battle.groups:
            battle.groups[old_group].discard(entity)
        battle.groups.setdefault(new_group, set()).add(entity)
        
        return jsonify(status='ok')
    else:
        return jsonify(error='Entity not in battle'), 400

@dm_bp.route('/update_controller', methods=['POST'])
def update_controller():
    if not request.is_json:
        return jsonify(error='Request must be JSON'), 400
    
    data = request.get_json()
    if not data or 'entity_uid' not in data or 'controller' not in data:
        return jsonify(error='Missing required parameters'), 400

    entity_uid = data['entity_uid']
    new_controller = data['controller']
    action = data.get('action', 'add')  # Default to add if not specified
    
    battle = get_current_game().get_current_battle()
    if not battle:
        return jsonify(error='No active battle'), 400

    entity = get_current_game().get_entity_by_uid(entity_uid)
    if not entity:
        return jsonify(error='Entity not found'), 404

    battle = get_current_game().get_current_battle()

    # Handle setting engine-side controller kinds
    if action == 'set':
        engine_controller = None
        if new_controller == 'manual':
            engine_controller = WebController(get_game_session(), None)
            engine_controller.add_user("dm")
            get_current_game().web_controllers[entity] = engine_controller
        else:
            # 'ai' | 'llm' | 'hybrid' | 'agent:<name>' (named .ai.yaml bundle)
            from webapp.ai_config import (build_combat_controller_for_spec,
                                          is_controller_spec)
            if not is_controller_spec(new_controller):
                return jsonify(error=f"Unknown controller {new_controller!r}"), 400
            engine_controller = build_combat_controller_for_spec(
                get_game_session(), get_llm_handler(), entity, new_controller)
            if engine_controller is None:  # manual-style agent bundle
                engine_controller = WebController(get_game_session(), None)
                engine_controller.add_user("dm")
                get_current_game().web_controllers[entity] = engine_controller

        if engine_controller and battle:
            engine_controller.register_handlers_on(entity)
            battle.set_controller_for(entity, engine_controller)
        return jsonify(status='ok')

    # Backward-compatible: maintain web controller user sets
    controller = get_current_game().get_controller_for_entity(entity)
    if not controller:
        controller = WebController(get_game_session(), None)
        controller.add_user("dm")
        get_current_game().web_controllers[entity] = controller

    if action == 'add':
        controller.add_user(new_controller)
    elif action == 'remove':
        controller.users.discard(new_controller)

    return jsonify(status='ok')


@dm_bp.route('/xp_summary', methods=['GET'])
def xp_summary():
    """Summarize party XP and optional active encounter XP for the DM."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    players = _all_player_characters()
    battle = get_current_game().get_current_battle()
    monsters = []
    if battle:
        from natural20.sidekick import is_in_party_sidekick
        session = get_game_session()
        monsters = [
            entity for entity in getattr(battle, 'entities', [])
            if not isinstance(entity, PlayerCharacter) and not is_in_party_sidekick(session, entity)
        ]
    party_size = _party_size_for_encounter()
    adjusted = adjusted_encounter_xp(monsters, party_size=party_size) if monsters else 0
    return jsonify({
        'success': True,
        'players': [
            {
                'entity_uid': player.entity_uid,
                'name': player.label(),
                'xp': player.experience(),
                'level': player.level(),
                'eligible_level': player.xp_progress()['eligible_level'],
                'pending_level_ups': player.pending_level_ups(),
                'xp_to_next_level': player.xp_progress()['xp_to_next_level'],
            }
            for player in players
        ],
        'encounter': {
            'base_xp': encounter_xp(monsters),
            'adjusted_xp': adjusted,
            'difficulty': encounter_difficulty(adjusted, [player.level() for player in players]) if players and monsters else 'trivial',
            'monster_count': len(monsters),
        },
    })


@dm_bp.route('/award_xp', methods=['POST'])
@as_undo_step('dm_award_xp')
def award_xp():
    """Award campaign XP to one, many, or all player characters."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400
    data = request.get_json() or {}
    try:
        amount = int(data.get('amount', 0))
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'XP amount must be a number'}), 400
    if amount < 0:
        return jsonify({'success': False, 'error': 'XP amount cannot be negative'}), 400
    entity_uids = data.get('entity_uids') or data.get('recipients')
    if isinstance(entity_uids, str):
        entity_uids = [entity_uids]
    players = _resolve_player_characters(entity_uids)
    if not players:
        return jsonify({'success': False, 'error': 'No player characters found'}), 404
    split = bool(data.get('split', False))
    source = data.get('source') or 'manual'
    reason = data.get('reason')

    with get_current_game().game_state_lock:
        allocations = split_xp(amount, players, split=split)
        awards = []
        for player in players:
            award = award_xp_to_character(player, allocations[player.entity_uid], source=source, reason=reason)
            awards.append((player, award))
            get_output_logger().log(
                f"DM awarded {award.amount} XP to {player.label()} ({award.old_xp} -> {award.new_xp})",
                visibility='dm_only',
            )
        payloads = _emit_xp_events(awards)
        get_current_game().save_game_async()
    return jsonify({'success': True, 'awards': payloads})


@dm_bp.route('/award_encounter_xp', methods=['POST'])
@as_undo_step('dm_award_encounter_xp')
def award_encounter_xp():
    """Award XP from defeated NPCs, split across selected/all PCs by default."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    data = request.get_json(silent=True) or {}
    monster_uids = data.get('monster_uids') or data.get('entity_uids')
    monsters = []
    from natural20.sidekick import is_in_party_sidekick
    session = get_game_session()
    if monster_uids:
        for entity_uid in monster_uids:
            entity = get_current_game().get_entity_by_uid(entity_uid)
            if entity and not isinstance(entity, PlayerCharacter) and not is_in_party_sidekick(session, entity):
                monsters.append(entity)
    else:
        battle = get_current_game().get_current_battle()
        if battle:
            monsters = [
                entity for entity in getattr(battle, 'entities', [])
                if not isinstance(entity, PlayerCharacter) and not is_in_party_sidekick(session, entity)
            ]
    if not monsters:
        return jsonify({'success': False, 'error': 'No encounter NPCs found'}), 404

    recipient_uids = data.get('recipient_uids')
    players = _resolve_player_characters(recipient_uids)
    if not players:
        return jsonify({'success': False, 'error': 'No player characters found'}), 404

    total_xp = encounter_xp(monsters)
    with get_current_game().game_state_lock:
        allocations = split_xp(total_xp, players, split=True)
        awards = []
        for player in players:
            award = award_xp_to_character(player, allocations[player.entity_uid], source='encounter', reason=data.get('reason'))
            awards.append((player, award))
            get_output_logger().log(
                f"DM awarded encounter XP {award.amount} to {player.label()}",
                visibility='dm_only',
            )
        payloads = _emit_xp_events(awards)
        get_current_game().save_game_async()

    adjusted = adjusted_encounter_xp(monsters, party_size=_party_size_for_encounter())
    return jsonify({
        'success': True,
        'base_xp': total_xp,
        'adjusted_xp': adjusted,
        'difficulty': encounter_difficulty(adjusted, [player.level() for player in players]),
        'awards': payloads,
    })


@dm_bp.route('/grant_level_up', methods=['POST'])
@as_undo_step('dm_grant_level_up')
def grant_level_up():
    """DM-gated progression: grant level-up permissions to PCs."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    data = request.get_json(silent=True) or {}
    entity_uids = data.get('entity_uids') or data.get('recipients')
    if isinstance(entity_uids, str):
        entity_uids = [entity_uids]
    players = _resolve_player_characters(entity_uids)
    if not players:
        return jsonify({'success': False, 'error': 'No player characters found'}), 404
    try:
        levels = int(data.get('levels', 1) or 1)
    except (TypeError, ValueError):
        return jsonify({'success': False, 'error': 'levels must be a number'}), 400
    if levels < 1:
        return jsonify({'success': False, 'error': 'levels must be at least 1'}), 400

    payloads = []
    with get_current_game().game_state_lock:
        for player in players:
            grants = player.grant_level_up(
                source='dm',
                levels=levels,
                reason=data.get('reason'),
                target_level=data.get('target_level'),
            )
            payload = {
                'entity_uid': player.entity_uid,
                'name': player.label(),
                'grants': grants,
                'eligible_level': player.eligible_level(),
                'levels_available': player.pending_level_ups(),
                'progress': player.xp_progress(),
            }
            payloads.append(payload)
            get_output_logger().log(
                f"DM granted {len(grants)} level-up permission(s) to {player.label()}",
                visibility='dm_only',
            )
            if player.pending_level_ups() > 0:
                get_socketio().emit('message', {'type': 'level_up_available', 'message': payload})
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        get_current_game().save_game_async()
    return jsonify({'success': True, 'grants': payloads})


@dm_bp.route('/grant_event_level_up', methods=['POST'])
@as_undo_step('dm_grant_event_level_up')
def grant_event_level_up():
    """Event-gated progression: trigger a configured campaign level-up event."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    data = request.get_json(silent=True) or {}
    event = data.get('event')
    if not event:
        return jsonify({'success': False, 'error': 'event is required'}), 400
    entity_uids = data.get('entity_uids') or data.get('recipients')
    if isinstance(entity_uids, str):
        entity_uids = [entity_uids]
    players = _resolve_player_characters(entity_uids)
    if not players:
        return jsonify({'success': False, 'error': 'No player characters found'}), 404

    payloads = []
    with get_current_game().game_state_lock:
        try:
            for player in players:
                grants = player.grant_event_level_up(event, reason=data.get('reason'))
                payload = {
                    'entity_uid': player.entity_uid,
                    'name': player.label(),
                    'event': event,
                    'grants': grants,
                    'eligible_level': player.eligible_level(),
                    'levels_available': player.pending_level_ups(),
                    'progress': player.xp_progress(),
                }
                payloads.append(payload)
                get_output_logger().log(
                    f"DM triggered level-up event {event} for {player.label()}",
                    visibility='dm_only',
                )
                if player.pending_level_ups() > 0:
                    get_socketio().emit('message', {'type': 'level_up_available', 'message': payload})
        except ValueError as exc:
            return jsonify({'success': False, 'error': str(exc)}), 400
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        get_current_game().save_game_async()
    return jsonify({'success': True, 'event': event, 'grants': payloads})


@dm_bp.route('/update_hp', methods=['POST'])
@as_undo_step('dm_update_hp')
def update_hp():
    """Update HP values for an entity (DM only)."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    
    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400
    
    data = request.get_json()
    if not data or 'entity_id' not in data or 'hp_type' not in data or 'value' not in data:
        return jsonify({'success': False, 'error': 'Missing required parameters'}), 400

    entity_id = data['entity_id']
    hp_type = data['hp_type']
    value = data['value']
    
    # Validate hp_type
    if hp_type not in ['max_hp', 'current_hp', 'temp_hp']:
        return jsonify({'success': False, 'error': 'Invalid HP type'}), 400
    
    # Validate value
    try:
        value = int(value)
        if value < 0:
            return jsonify({'success': False, 'error': 'HP value cannot be negative'}), 400
        if hp_type == 'max_hp' and value < 1:
            return jsonify({'success': False, 'error': 'Max HP must be at least 1'}), 400
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'HP value must be a number'}), 400

    # Find the entity
    battle_map = get_current_game().get_map_for_user(session['username'])
    entity = battle_map.entity_by_uid(entity_id)
    if not entity:
        return jsonify({'success': False, 'error': 'Entity not found'}), 404

    try:
        if hp_type == 'max_hp':
            # Update max HP - need to handle player characters properly
            if hasattr(entity, 'properties') and isinstance(entity.properties, dict):
                # For player characters, we need to set the base max_hp in properties
                # The max_hp() method will add class features like dwarven_toughness
                if hasattr(entity, 'class_feature') and entity.class_feature('dwarven_toughness'):
                    # If they have dwarven toughness, the base max_hp should exclude the level bonus
                    entity.properties['max_hp'] = value - entity.level()
                else:
                    # Normal case - set the max_hp directly
                    entity.properties['max_hp'] = value
                
                # Adjust current HP if it exceeds new max
                if entity.hp() > value:
                    entity.attributes['hp'] = value
            else:
                # For NPCs or other entities without properties
                entity.attributes['max_hp'] = value
                if entity.hp() > value:
                    entity.attributes['hp'] = value
                    
        elif hp_type == 'current_hp':
            # Validate current HP doesn't exceed max HP
            max_hp = entity.max_hp()
            if value > max_hp:
                return jsonify({'success': False, 'error': f'Current HP cannot exceed Max HP ({max_hp})'}), 400
            entity.attributes['hp'] = value
            
        elif hp_type == 'temp_hp':
            entity._temp_hp = value

        # Emit update to refresh the UI for all connected clients
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify({'success': True})
        
    except Exception as e:
        return jsonify({'success': False, 'error': f'Failed to update HP: {str(e)}'}), 500


@dm_bp.route('/update_inspiration', methods=['POST'])
@as_undo_step('dm_update_inspiration')
def update_inspiration():
    """Grant or spend Inspiration / Heroic Inspiration (DM only)."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403

    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400

    data = request.get_json() or {}
    entity_id = data.get('entity_id')
    if not entity_id or 'value' not in data:
        return jsonify({'success': False, 'error': 'Missing required parameters'}), 400

    entity = get_current_game().get_entity_by_uid(entity_id)
    if not entity:
        battle_map = get_current_game().get_map_for_user(session['username'])
        entity = battle_map.entity_by_uid(entity_id) if battle_map else None
    if not entity:
        return jsonify({'success': False, 'error': 'Entity not found'}), 404

    if not hasattr(entity, 'set_inspiration'):
        return jsonify({'success': False, 'error': 'Entity cannot hold inspiration'}), 400

    try:
        granted = entity.set_inspiration(bool(data.get('value')))
        label = entity.inspiration_label() if hasattr(entity, 'inspiration_label') else 'Inspiration'
        get_output_logger().log(
            f"DM {'granted' if granted else 'cleared'} {label} on {entity.label()}",
            visibility='dm_only',
        )
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        return jsonify({
            'success': True,
            'inspiration': granted,
            'label': label,
        })
    except Exception as e:
        return jsonify({'success': False, 'error': f'Failed to update inspiration: {str(e)}'}), 500

@dm_bp.route('/update_action_resources', methods=['POST'])
@as_undo_step('dm_update_action_resources')
def update_action_resources():
    """Update action resources for an entity during battle (DM only)."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    
    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400
    
    data = request.get_json()
    if not data or 'entity_id' not in data or 'resource_type' not in data or 'value' not in data:
        return jsonify({'success': False, 'error': 'Missing required parameters'}), 400

    entity_id = data['entity_id']
    resource_type = data['resource_type']
    value = data['value']
    operation = data.get('operation', 'set')  # 'set', 'add', or 'subtract'
    
    # Validate resource_type
    valid_resources = ['action', 'bonus_action', 'reaction']
    if resource_type not in valid_resources:
        return jsonify({'success': False, 'error': 'Invalid resource type'}), 400
    
    # Validate value
    try:
        value = int(value)
        if value < 0:
            return jsonify({'success': False, 'error': 'Resource value cannot be negative'}), 400
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Resource value must be a number'}), 400

    # Check if there's an active battle
    battle = get_current_game().get_current_battle()
    if not battle:
        return jsonify({'success': False, 'error': 'No active battle found'}), 400

    # Find the entity
    entity = get_current_game().get_entity_by_uid(entity_id)
    if not entity:
        return jsonify({'success': False, 'error': 'Entity not found'}), 404

    # Check if entity is in the battle
    entity_state = battle.entity_state_for(entity)
    if not entity_state:
        return jsonify({'success': False, 'error': 'Entity is not in the current battle'}), 400

    try:
        current_value = entity_state.get(resource_type, 0)
        
        if operation == 'set':
            new_value = value
        elif operation == 'add':
            new_value = current_value + value
        elif operation == 'subtract':
            new_value = max(0, current_value - value)  # Don't allow negative values
        else:
            return jsonify({'success': False, 'error': 'Invalid operation. Use set, add, or subtract'}), 400
        
        # Cap values at reasonable maximums
        max_values = {'action': 10, 'bonus_action': 10, 'reaction': 10}  # Arbitrary but reasonable limits
        new_value = min(new_value, max_values[resource_type])
        
        # Update the resource
        entity_state[resource_type] = new_value
        
        # Log the change for tracking
        get_output_logger().log(
            f"DM updated {entity.label()}'s {resource_type.replace('_', ' ')} from {current_value} to {new_value}",
            visibility='dm_only',
        )
        
        # Emit update to refresh the UI for all connected clients
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify({
            'success': True,
            'resource_type': resource_type,
            'old_value': current_value,
            'new_value': new_value
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': f'Failed to update resource: {str(e)}'}), 500


@dm_bp.route('/update_resource_pool', methods=['POST'])
@as_undo_step('dm_update_resource_pool')
def update_resource_pool():
    """Update an entity ResourcePool (DM only), e.g. superiority dice."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403

    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400

    data = request.get_json()
    if not data or 'entity_id' not in data or 'resource_name' not in data or 'value' not in data:
        return jsonify({'success': False, 'error': 'Missing required parameters'}), 400

    entity_id = data['entity_id']
    resource_name = str(data['resource_name'])
    operation = data.get('operation', 'set')
    try:
        value = int(data['value'])
        if value < 0:
            return jsonify({'success': False, 'error': 'Resource value cannot be negative'}), 400
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Resource value must be a number'}), 400

    entity = get_current_game().get_entity_by_uid(entity_id)
    if not entity:
        return jsonify({'success': False, 'error': 'Entity not found'}), 404

    pool = entity.get_resource(resource_name) if hasattr(entity, 'get_resource') else None
    if not pool:
        return jsonify({'success': False, 'error': 'Resource pool not found'}), 404

    current_value = pool.current
    if operation == 'set':
        new_value = value
    elif operation == 'add':
        new_value = current_value + value
    elif operation == 'subtract':
        new_value = current_value - value
    else:
        return jsonify({'success': False, 'error': 'Invalid operation. Use set, add, or subtract'}), 400

    pool.current = max(0, min(pool.max_value, new_value))
    get_output_logger().log(
        f"DM updated {entity.label()}'s {resource_name.replace('_', ' ')} from {current_value} to {pool.current}",
        visibility='dm_only',
    )
    get_current_game().bump_render_epoch()
    get_socketio().emit('message', {'type': 'refresh_map'})

    return jsonify({
        'success': True,
        'resource_name': resource_name,
        'old_value': current_value,
        'new_value': pool.current,
        'max_value': pool.max_value,
    })


@dm_bp.route('/update_spell_slots', methods=['POST'])
@as_undo_step('dm_update_spell_slots')
def update_spell_slots():
    """Update spell slots for an entity (DM only)."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    
    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400
    
    data = request.get_json()
    if not data or 'entity_id' not in data or 'character_class' not in data or 'level' not in data or 'value' not in data:
        return jsonify({'success': False, 'error': 'Missing required parameters'}), 400

    entity_id = data['entity_id']
    character_class = data['character_class']
    level = data['level']
    value = data['value']
    operation = data.get('operation', 'set')  # 'set', 'add', or 'subtract'
    
    # Validate level
    try:
        level = int(level)
        if level < 1 or level > 9:
            return jsonify({'success': False, 'error': 'Spell level must be between 1 and 9'}), 400
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Level must be a number'}), 400
    
    # Validate value
    try:
        value = int(value)
        if value < 0:
            return jsonify({'success': False, 'error': 'Spell slot value cannot be negative'}), 400
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Spell slot value must be a number'}), 400

    # Find the entity
    battle_map = get_current_game().get_map_for_user(session['username'])
    entity = battle_map.entity_by_uid(entity_id)
    if not entity:
        return jsonify({'success': False, 'error': 'Entity not found'}), 404

    # Check if entity has spells
    if not hasattr(entity, 'spell_slots') or not entity.spell_slots:
        return jsonify({'success': False, 'error': 'Entity does not have spell slots'}), 400

    # Check if character class exists for this entity
    if character_class not in entity.spell_slots:
        return jsonify({'success': False, 'error': f'Character class {character_class} not found for entity'}), 400

    try:
        current_value = entity.spell_slots[character_class].get(level, 0)
        max_value = entity.max_spell_slots(level, character_class)
        
        if operation == 'set':
            new_value = value
        elif operation == 'add':
            new_value = current_value + value
        elif operation == 'subtract':
            new_value = max(0, current_value - value)  # Don't allow negative values
        else:
            return jsonify({'success': False, 'error': 'Invalid operation. Use set, add, or subtract'}), 400
        
        # Cap values at maximum spell slots
        new_value = min(new_value, max_value)
        
        # Update the spell slot
        entity.spell_slots[character_class][level] = new_value
        
        # Log the change for tracking
        get_output_logger().log(
            f"DM updated {entity.label()}'s {character_class} level {level} spell slots from {current_value} to {new_value}",
            visibility='dm_only',
        )
        
        # Emit update to refresh the UI for all connected clients
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify({
            'success': True,
            'character_class': character_class,
            'level': level,
            'old_value': current_value,
            'new_value': new_value,
            'max_value': max_value
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': f'Failed to update spell slots: {str(e)}'}), 500


def _can_act_for_entity(entity_uid):
    """True if the current session may issue rest commands for this entity."""
    if 'dm' in user_role():
        return True
    return controller_of(entity_uid, session.get('username'))


def _wizard_arcane_recovery_state(entity):
    """Return (budget, available_levels) for a wizard's arcane recovery, or None."""
    if not hasattr(entity, 'wizard_level'):
        return None
    if int(getattr(entity, 'arcane_recovery', 0) or 0) <= 0:
        return None
    import math as _math
    budget = _math.ceil(entity.wizard_level / 2)
    slots = entity.spell_slots.get('wizard', {}) or {}
    avail = []
    for level in sorted(slots.keys()):
        try:
            lvl_i = int(level)
        except (TypeError, ValueError):
            continue
        if lvl_i < 1 or lvl_i > 5:
            continue
        if lvl_i > budget:
            continue
        if slots.get(level, 0) < entity.max_spell_slots(lvl_i, 'wizard'):
            avail.append(lvl_i)
    return budget, avail


class _WebRestController:
    """Inline controller used to drive the engine's rest hooks from a request."""

    def __init__(self, arcane_picks=None, hit_die_picks=None):
        self._arcane_picks = list(arcane_picks or [])
        # Queue of integer die types (e.g. 8 for d8) the entity should spend
        # during the short rest. ``prompt_hit_die_roll`` returns each in order
        # and yields 'skip' when the queue is empty so the engine stops
        # spending dice.
        self._hit_die_picks = list(hit_die_picks or [])
        self.consumed_picks = []
        self.consumed_hit_die = []

    def arcane_recovery_ui(self, entity, available_levels):
        while self._arcane_picks:
            level = self._arcane_picks.pop(0)
            if level in available_levels:
                self.consumed_picks.append(level)
                return level
        return None

    def prompt_hit_die_roll(self, entity, available_die_types):
        """Pull the next die type the player wants to spend, or 'skip'."""
        while self._hit_die_picks:
            die_type = self._hit_die_picks.pop(0)
            if die_type in available_die_types:
                self.consumed_hit_die.append(die_type)
                return die_type
        return 'skip'


def _entity_rest_snapshot(entity):
    """JSON-friendly snapshot of mutable rest-related state."""
    snapshot = {
        'hp': entity.hp(),
        'max_hp': entity.max_hp(),
        'hit_die': dict(entity.hit_die()) if hasattr(entity, 'hit_die') else {},
        'spell_slots': {
            klass: dict(slots) for klass, slots in (getattr(entity, 'spell_slots', {}) or {}).items()
        },
        'resources': {
            name: pool.to_dict() for name, pool in (getattr(entity, 'resources', None) or {}).items()
        },
        'statuses': list(entity.statuses) if hasattr(entity, 'statuses') else [],
    }
    for attr in ('arcane_recovery', 'second_wind_count', 'lay_on_hands_count', 'ki_count', 'max_ki', 'bardic_inspiration_count', 'bardic_inspiration_max', 'wild_shape_count', 'wild_shape_max', 'rage_count', 'rage_max', 'raging', 'rage_rounds_remaining', 'reckless_attack_active'):
        if hasattr(entity, attr):
            snapshot[attr] = getattr(entity, attr)
    return snapshot


@dm_bp.route('/rest/preview', methods=['GET'])
def rest_preview():
    """Return current state and rest options for an entity."""
    if not session.get('username'):
        return jsonify(success=False, error='Unauthorized'), 401
    entity_id = request.args.get('entity_id')
    rest_type = (request.args.get('type') or 'short').lower()
    if rest_type not in ('short', 'long'):
        return jsonify(success=False, error='Invalid rest type'), 400
    if not entity_id:
        return jsonify(success=False, error='Missing entity_id'), 400
    if not _can_act_for_entity(entity_id):
        return jsonify(success=False, error='Forbidden'), 403

    battle_map = get_current_game().get_map_for_user(session['username'])
    entity = battle_map.entity_by_uid(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    battle = get_current_game().get_current_battle()
    in_combat = bool(battle and getattr(battle, 'started', False))
    try:
        availability = entity.rest_status(battle=battle, battle_map=battle_map,
                                          require_rations=True)
    except Exception:
        availability = None
    payload = {
        'success': True,
        'entity_id': entity_id,
        'entity_name': entity.label() if hasattr(entity, 'label') else getattr(entity, 'name', entity_id),
        'type': rest_type,
        'in_combat': in_combat,
        'requires_force': in_combat,
        'is_dm': 'dm' in user_role(),
        'state': _entity_rest_snapshot(entity),
        'availability': availability,
    }
    if availability is not None:
        this_kind = availability.get(rest_type) or {}
        payload['allowed'] = bool(this_kind.get('allowed'))
        payload['blocking_reasons'] = list(this_kind.get('reasons') or [])
        payload['force_overrides'] = bool(this_kind.get('force_overrides'))
        if rest_type == 'long':
            payload['requires_rations'] = bool(this_kind.get('requires_rations'))
            payload['rations_available'] = int(this_kind.get('rations_available') or 0)
    arcane = _wizard_arcane_recovery_state(entity)
    if rest_type == 'short' and arcane is not None:
        budget, levels = arcane
        payload['arcane_recovery'] = {
            'budget': budget,
            'available_levels': levels,
        }
    return jsonify(payload)


@dm_bp.route('/rest', methods=['POST'])
@as_undo_step('dm_rest')
def take_rest():
    """Run a short or long rest for an entity."""
    if not session.get('username'):
        return jsonify(success=False, error='Unauthorized'), 401
    data = request.get_json(silent=True) or request.form
    entity_id = data.get('entity_id')
    rest_type = (data.get('type') or 'short').lower()
    force = bool(data.get('force'))
    arcane_picks = data.get('arcane_picks') or []
    if isinstance(arcane_picks, str):
        try:
            arcane_picks = [int(x) for x in arcane_picks.split(',') if x.strip()]
        except ValueError:
            return jsonify(success=False, error='arcane_picks must be integers'), 400
    try:
        arcane_picks = [int(x) for x in arcane_picks]
    except (TypeError, ValueError):
        return jsonify(success=False, error='arcane_picks must be integers'), 400

    hit_die_picks = data.get('hit_die_picks') or []
    if isinstance(hit_die_picks, str):
        try:
            hit_die_picks = [int(x) for x in hit_die_picks.split(',') if x.strip()]
        except ValueError:
            return jsonify(success=False, error='hit_die_picks must be integers'), 400
    try:
        hit_die_picks = [int(x) for x in hit_die_picks]
    except (TypeError, ValueError):
        return jsonify(success=False, error='hit_die_picks must be integers'), 400

    if rest_type not in ('short', 'long'):
        return jsonify(success=False, error='Invalid rest type'), 400
    if not entity_id:
        return jsonify(success=False, error='Missing entity_id'), 400
    if not _can_act_for_entity(entity_id):
        return jsonify(success=False, error='Forbidden'), 403
    if force and 'dm' not in user_role():
        return jsonify(success=False, error='Only the DM may force a rest during combat'), 403

    battle_map = get_current_game().get_map_for_user(session['username'])
    entity = battle_map.entity_by_uid(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404

    battle = get_current_game().get_current_battle()
    before = _entity_rest_snapshot(entity)

    # Validate arcane picks against budget and availability before running the rest.
    if rest_type == 'short' and arcane_picks:
        arcane = _wizard_arcane_recovery_state(entity)
        if arcane is None:
            return jsonify(success=False, error='Entity cannot use arcane recovery'), 400
        budget, _avail = arcane
        if sum(arcane_picks) > budget:
            return jsonify(
                success=False,
                error=f'Arcane recovery picks total {sum(arcane_picks)} exceed budget {budget}'
            ), 400

    # Validate hit-die picks against the entity's currently available hit dice.
    if rest_type == 'short' and hit_die_picks:
        if not hasattr(entity, 'hit_die'):
            return jsonify(success=False, error='Entity has no hit dice to spend'), 400
        available = dict(entity.hit_die() or {})
        remaining = {int(k): int(v) for k, v in available.items()}
        for die_type in hit_die_picks:
            if remaining.get(die_type, 0) <= 0:
                return jsonify(
                    success=False,
                    error=f'No d{die_type} hit dice available to spend'
                ), 400
            remaining[die_type] -= 1

    from webapp.rest_execution import execute_entity_rest

    # Inject a controller so wizard arcane recovery can pick slots from request.
    try:
        outcome = execute_entity_rest(
            get_current_game(),
            entity,
            rest_type,
            force=force,
            arcane_picks=arcane_picks,
            hit_die_picks=hit_die_picks,
        )
        if not outcome.get('success'):
            status = 409 if outcome.get('error') else 500
            return jsonify(success=False, error=outcome.get('error', 'Rest failed')), status

        try:
            get_output_logger().log(
                f"{entity.label() if hasattr(entity, 'label') else entity.name} took a {rest_type} rest"
                + (' (DM forced)' if force else '')
            )
        except Exception:
            pass

        return jsonify({
            'success': True,
            'entity_id': entity_id,
            'type': rest_type,
            'forced': force,
            'before': outcome.get('before', before),
            'after': outcome.get('after', _entity_rest_snapshot(entity)),
            'arcane_picks_consumed': outcome.get('arcane_picks_consumed', []),
            'hit_die_consumed': outcome.get('hit_die_consumed', []),
            'game_time': outcome.get('game_time'),
            'npc_simulation_scheduled': outcome.get('npc_simulation_scheduled', False),
        })
    except Exception as e:
        get_logger().exception('Failed to run rest')
        return jsonify(success=False, error=str(e)), 500


@dm_bp.route('/admin/time_of_day', methods=['GET', 'POST'])
def admin_time_of_day():
    """Read or override campaign day/night phase (DM only)."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403

    from webapp.blueprints.helpers.time_of_day import (
        get_time_of_day_config,
        get_time_of_day_state,
        set_time_of_day_override,
    )

    game = get_current_game()
    if request.method == 'GET':
        return jsonify({
            'success': True,
            'config': get_time_of_day_config(game),
            'state': get_time_of_day_state(game).to_dict(),
        })

    data = request.get_json(silent=True) or {}
    if data.get('clear_override'):
        state = set_time_of_day_override(game, phase_id=None)
    elif data.get('override_phase_id'):
        state = set_time_of_day_override(game, phase_id=str(data['override_phase_id']))
    else:
        state = get_time_of_day_state(game).to_dict()

    try:
        game.socketio.emit(
            'message',
            {
                'type': 'turn',
                'message': {
                    'game_time': game.game_session.game_time,
                    'time_of_day': state,
                },
            },
        )
        game.socketio.emit('message', {'type': 'refresh_map'})
    except Exception:
        get_logger().exception('Failed to emit time-of-day update')

    return jsonify({'success': True, 'state': state})


@dm_bp.route('/admin/npc_long_rest_simulation', methods=['GET', 'POST'])
def admin_npc_long_rest_simulation():
    """Start or inspect background NPC long-rest simulation (DM only)."""
    if 'dm' not in user_role():
        return jsonify(success=False, error='DM access required'), 403

    from webapp.long_rest_npc_simulation import (
        load_long_rest_sim_config,
        npc_long_rest_simulation_running,
    )

    game = get_current_game()
    config = load_long_rest_sim_config(game.game_session)

    if request.method == 'GET':
        return jsonify({
            'success': True,
            'running': npc_long_rest_simulation_running(),
            'enabled': bool(config.get('enabled')),
            'config': config,
            'game_time': game.game_session.game_time,
        })

    data = request.get_json(silent=True) or {}
    force = bool(data.get('force', True))
    provider = get_game_context_provider()
    if provider is None:
        return jsonify(success=False, error='Game context unavailable'), 500

    result = provider.run_npc_long_rest_simulation(force=force)
    status = 200 if result.get('success') else 409
    try:
        get_output_logger().log(
            'DM started NPC long rest simulation'
            + (' (forced)' if force else '')
            + ('' if result.get('success') else f" — failed: {result.get('error')}")
        )
    except Exception:
        pass
    return jsonify(result), status


@dm_bp.route('/dm_move_entity', methods=['POST'])
@as_undo_step('dm_drag_move_entity')
def dm_move_entity():
    """Move an entity to a specific position (DM only)."""
    if 'dm' not in user_role():
        return jsonify({'success': False, 'error': 'DM access required'}), 403
    
    if not request.is_json:
        return jsonify({'success': False, 'error': 'Request must be JSON'}), 400
    
    data = request.get_json()
    if not data or 'entity_id' not in data or 'x' not in data or 'y' not in data:
        return jsonify({'success': False, 'error': 'Missing required parameters'}), 400

    entity_id = data['entity_id']
    target_x = data['x']
    target_y = data['y']
    
    # Validate coordinates
    try:
        target_x = int(target_x)
        target_y = int(target_y)
        if target_x < 0 or target_y < 0:
            return jsonify({'success': False, 'error': 'Coordinates must be non-negative'}), 400
    except (ValueError, TypeError):
        return jsonify({'success': False, 'error': 'Coordinates must be numbers'}), 400

    # Find the entity
    entity = get_current_game().get_entity_by_uid(entity_id)
    if not entity:
        return jsonify({'success': False, 'error': 'Entity not found'}), 404

    # Get the entity's current map
    battle_map = get_current_game().get_map_for_entity(entity)
    if not battle_map:
        return jsonify({'success': False, 'error': 'Entity map not found'}), 404

    # Validate target coordinates are within map bounds
    if target_x >= battle_map.size[0] or target_y >= battle_map.size[1]:
        return jsonify({'success': False, 'error': f'Coordinates out of bounds. Map size is {battle_map.size[0]}x{battle_map.size[1]}'}), 400

    try:
        # Get current position for logging
        current_x, current_y = battle_map.entity_or_object_pos(entity)
        
        # Check if the target position is placeable for this entity
        battle = get_current_game().get_current_battle()
        if not battle_map.placeable(entity, target_x, target_y, battle):
            return jsonify({'success': False, 'error': 'Target position is not placeable for this entity'}), 400
        
        # Perform the move
        battle_map.move_to(entity, target_x, target_y, battle)
        get_current_game().bump_render_epoch()
        
        # Log the move for tracking
        get_output_logger().log(
            f"DM moved {entity.label()} from ({current_x}, {current_y}) to ({target_x}, {target_y})",
            visibility='dm_only',
        )
        
        # Emit update to refresh the UI for all connected clients
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
        
        return jsonify({
            'success': True,
            'entity_id': entity_id,
            'from': {'x': current_x, 'y': current_y},
            'to': {'x': target_x, 'y': target_y}
        })
        
    except Exception as e:
        return jsonify({'success': False, 'error': f'Failed to move entity: {str(e)}'}), 500

@dm_bp.route('/get_users')
def get_users():
    query = request.args.get('query', '').lower()
    if not query:
        return jsonify([])
    
    # Get all users from username_to_sid
    users = []
    for username in get_current_game().username_to_sid.keys():
        if query in username.lower():
            users.append(username)
    
    return jsonify(users)

@dm_bp.route('/admin/campaign/reset', methods=['POST'])
def admin_reset_campaign():
    """DM-only: delete save files and reload campaign state from YAML."""
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    payload = request.get_json(silent=True) or {}
    clear_logs = bool(payload.get('clear_campaign_logs'))
    clear_buffers = bool(payload.get('clear_live_conversation_buffers'))
    clear_npc_memories = bool(payload.get('clear_npc_memories'))
    try:
        with get_current_game().game_state_lock:
            result = get_current_game().reset_to_fresh_campaign(
                clear_logs=clear_logs,
                clear_live_conversation_buffers=clear_buffers,
                clear_npc_memories=clear_npc_memories,
            )
        try:
            set_game_session(get_current_game().game_session)
            from webapp.tts.preferences import refresh_campaign_delivery_mode

            refresh_campaign_delivery_mode(get_current_game().game_session.game_properties)
            try:
                import os
                from webapp.tts.vllm_campaign_voices import register_campaign_voices_if_needed

                register_campaign_voices_if_needed(
                    get_current_game().game_session.root_path,
                    provider_name=os.environ.get("TTS_PROVIDER", ""),
                )
            except Exception:
                pass
        except Exception:
            pass
        if clear_logs:
            try:
                get_llm_handler().clear_history()
                session.pop(DM_AI_CHAT_SESSION_KEY, None)
                session.modified = True
            except Exception:
                pass
        try:
            get_current_game().set_current_battle_map(get_current_game().battle_map)
        except Exception:
            pass
        try:
            get_current_game().refresh_client_map()
        except Exception:
            pass
        try:
            get_socketio().emit('message', {'type': 'console', 'messages': []})
            get_current_game().bump_render_epoch()
            get_socketio().emit('message', {'type': 'refresh_map'})
            get_socketio().emit(
                'message',
                {
                    'type': 'turn',
                    'message': {'game_time': get_current_game().game_session.game_time},
                },
            )
        except Exception:
            pass
        return jsonify(success=True, **result)
    except Exception as e:
        get_logger().error(f"Error resetting campaign: {e}")
        return jsonify(success=False, error=str(e)), 500


@dm_bp.route('/admin/campaign-logs/reset', methods=['POST'])
def admin_reset_campaign_logs():
    """DM-only wipe of persisted campaign logs (combat, chat, assistant, journals)."""
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    payload = request.get_json(silent=True) or {}
    clear_buffers = bool(payload.get('clear_live_conversation_buffers'))
    try:
        removed = get_current_game().reset_campaign_logs(
            clear_live_conversation_buffers=clear_buffers,
        )
        get_llm_handler().clear_history()
        session.pop(DM_AI_CHAT_SESSION_KEY, None)
        session.modified = True
        try:
            get_socketio().emit('message', {'type': 'console', 'messages': []})
        except Exception:
            pass
        return jsonify(success=True, removed_counts=removed)
    except Exception as e:
        get_logger().error(f"Error resetting campaign logs: {e}")
        return jsonify(success=False, error=str(e)), 500


@dm_bp.route('/admin/campaign-logs/status', methods=['GET'])
def admin_campaign_logs_status():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    try:
        db = getattr(get_current_game(), 'campaign_log_db', None)
        counts = db.counts_by_category() if db is not None else {}
        return jsonify(
            success=True,
            db_path=getattr(db, 'db_path', None),
            counts=counts,
        )
    except Exception as e:
        return jsonify(success=False, error=str(e)), 500


def _dm_npc_memory_store():
    store = getattr(get_current_game(), 'npc_memory_store', None)
    if store is None:
        raise RuntimeError('NPC memory store is not available')
    return store


@dm_bp.route('/admin/npc_memories', methods=['GET'])
def admin_list_npc_memories():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    entity_uid = (request.args.get('entity_uid') or '').strip()
    memory_id = (request.args.get('memory_id') or '').strip()
    query = (request.args.get('query') or '').strip() or None
    try:
        limit = int(request.args.get('limit') or 20)
    except (TypeError, ValueError):
        limit = 20

    try:
        store = _dm_npc_memory_store()
        if memory_id:
            if not entity_uid:
                item = store.find(memory_id)
            else:
                item = store.get(entity_uid, memory_id)
            if item is None:
                return jsonify(success=False, error='Memory not found'), 404
            return jsonify(success=True, memory=item)

        if not entity_uid:
            entities = []
            for uid in store.list_entity_uids():
                summaries = store.list_summaries(uid, limit=limit, query=query)
                if summaries:
                    entities.append({'entity_uid': uid, 'memories': summaries})
            return jsonify(success=True, entities=entities)

        memories = store.list_summaries(entity_uid, limit=limit, query=query)
        return jsonify(success=True, entity_uid=entity_uid, memories=memories)
    except Exception as exc:
        get_logger().error('Error listing NPC memories: %s', exc)
        return jsonify(success=False, error=str(exc)), 500


@dm_bp.route('/admin/npc_memories', methods=['POST'])
def admin_create_npc_memory():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    payload = request.get_json(silent=True) or {}
    entity_uid = str(payload.get('entity_uid') or '').strip()
    title = str(payload.get('title') or '').strip()
    if not entity_uid or not title:
        return jsonify(success=False, error='entity_uid and title are required'), 400

    try:
        store = _dm_npc_memory_store()
        item = store.create(
            entity_uid,
            title=title,
            summary=payload.get('summary'),
            body=payload.get('body'),
            tags=payload.get('tags'),
            importance=payload.get('importance') or 3,
            game_time=get_game_session().game_time,
            source='dm',
            created_by=session.get('username') or 'dm',
        )
        return jsonify(success=True, memory=item), 201
    except Exception as exc:
        get_logger().error('Error creating NPC memory: %s', exc)
        return jsonify(success=False, error=str(exc)), 500


@dm_bp.route('/admin/npc_memories/<memory_id>', methods=['PUT'])
def admin_update_npc_memory(memory_id):
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    payload = request.get_json(silent=True) or {}
    entity_uid = str(payload.get('entity_uid') or request.args.get('entity_uid') or '').strip()
    if not entity_uid:
        return jsonify(success=False, error='entity_uid is required'), 400

    try:
        store = _dm_npc_memory_store()
        item = store.update(
            entity_uid,
            memory_id,
            title=payload.get('title'),
            summary=payload.get('summary'),
            body=payload.get('body'),
            tags=payload.get('tags'),
            importance=payload.get('importance'),
            game_time=payload.get('game_time'),
            source=payload.get('source'),
            updated_by=session.get('username') or 'dm',
        )
        if item is None:
            return jsonify(success=False, error='Memory not found'), 404
        return jsonify(success=True, memory=item)
    except Exception as exc:
        get_logger().error('Error updating NPC memory: %s', exc)
        return jsonify(success=False, error=str(exc)), 500


@dm_bp.route('/admin/npc_memories/<memory_id>', methods=['DELETE'])
def admin_delete_npc_memory(memory_id):
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    entity_uid = str(request.args.get('entity_uid') or '').strip()
    if not entity_uid:
        return jsonify(success=False, error='entity_uid is required'), 400

    try:
        store = _dm_npc_memory_store()
        deleted = store.delete(entity_uid, memory_id)
        if not deleted:
            return jsonify(success=False, error='Memory not found'), 404
        return jsonify(success=True, entity_uid=entity_uid, memory_id=memory_id, deleted=True)
    except Exception as exc:
        get_logger().error('Error deleting NPC memory: %s', exc)
        return jsonify(success=False, error=str(exc)), 500


def _serialize_conversation_buffer_entry(entry, *, game_time=None):
    """Serialize one in-memory conversation_buffer row for DM inspection."""

    def _entity_ref(entity):
        if entity is None:
            return None
        if isinstance(entity, str):
            return {'uid': entity, 'label': entity}
        uid = getattr(entity, 'entity_uid', None)
        label = None
        try:
            label = entity.label()
        except Exception:
            label = str(uid or entity)
        return {'uid': uid, 'label': label}

    def _target_ref(value):
        if value is None:
            return None
        if isinstance(value, str):
            return {'kind': 'token', 'value': value}
        return {'kind': 'entity', **_entity_ref(value)}

    directed = entry.get('directed_to')
    if directed is None:
        directed = entry.get('targets')
    directed_list = directed if isinstance(directed, list) else ([directed] if directed else [])

    return {
        'time': entry.get('time', game_time),
        'source': _entity_ref(entry.get('source')),
        'target': _target_ref(entry.get('target')),
        'directed_to': [_target_ref(item) for item in directed_list if item is not None],
        'message': entry.get('message', ''),
        'language': entry.get('language'),
        'volume': entry.get('volume'),
        'distance_ft': entry.get('distance_ft'),
        'narrative': list(entry.get('narrative') or []),
        'actions': list(entry.get('actions') or []),
    }


@dm_bp.route('/admin/conversation_buffer', methods=['GET'])
def admin_get_conversation_buffer():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    entity_uid = (request.args.get('entity_uid') or '').strip()
    if not entity_uid:
        return jsonify(success=False, error='entity_uid is required'), 400

    try:
        limit = int(request.args.get('limit') or 100)
    except (TypeError, ValueError):
        limit = 100
    limit = max(1, min(limit, 500))

    try:
        entity = get_current_game().get_entity_by_uid(entity_uid)
        if entity is None:
            return jsonify(success=False, error='Entity not found'), 404

        game_time = get_game_session().game_time
        buffer = list(getattr(entity, 'conversation_buffer', None) or [])
        if len(buffer) > limit:
            buffer = buffer[-limit:]

        entries = [
            _serialize_conversation_buffer_entry(item, game_time=game_time)
            for item in buffer
        ]
        return jsonify(
            success=True,
            entity_uid=entity_uid,
            entity_label=entity.label() if hasattr(entity, 'label') else entity_uid,
            count=len(entries),
            entries=entries,
        )
    except Exception as exc:
        get_logger().error('Error reading conversation buffer: %s', exc)
        return jsonify(success=False, error=str(exc)), 500


@dm_bp.route('/admin/users', methods=['GET', 'POST'])
def admin_user_management():
    """DM-only: list/create/update/delete logins and assign PCs to players."""
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    from webapp.user_management import UserManagementError, user_admin

    if request.method == 'GET':
        try:
            return jsonify(success=True, **user_admin('list'))
        except UserManagementError as exc:
            return jsonify(success=False, error=str(exc)), 400

    payload = request.get_json(silent=True) or {}
    op = payload.get('op')
    if not op:
        return jsonify(success=False, error='op is required'), 400

    try:
        result = user_admin(
            op,
            username=payload.get('username') or payload.get('name'),
            password=payload.get('password'),
            roles=payload.get('roles'),
            character_uid=payload.get('character_uid') or payload.get('character'),
            spawn=bool(payload.get('spawn', True)),
        )
        try:
            get_current_game().refresh_client_map()
        except Exception:
            pass
        return jsonify(success=True, **result)
    except UserManagementError as exc:
        return jsonify(success=False, error=str(exc)), 400
    except Exception as exc:
        get_logger().exception('admin_user_management failed')
        return jsonify(success=False, error=str(exc)), 500


@dm_bp.route('/admin/npc_conversation_mode', methods=['GET', 'POST'])
def admin_npc_conversation_mode():
    """DM-only: read or set per-NPC conversation mode (llm vs manual)."""
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403

    from webapp.npc_conversation_mode import (
        npc_conversation_mode_payload,
        set_npc_conversation_mode,
    )

    current_game = get_current_game()
    game_session = current_game.game_session

    if request.method == 'GET':
        entity_id = (request.args.get('entity_id') or '').strip()
        if not entity_id:
            return jsonify(success=False, error='entity_id is required'), 400
        entity = current_game.get_entity_by_uid(entity_id)
        if entity is None:
            return jsonify(success=False, error='Entity not found'), 404
        if not (callable(getattr(entity, 'is_npc', None)) and entity.is_npc()):
            return jsonify(success=False, error='Conversation mode applies to NPCs only'), 400
        return jsonify(success=True, **npc_conversation_mode_payload(current_game, game_session, entity))

    payload = request.get_json(silent=True) or {}
    entity_id = str(payload.get('entity_id') or '').strip()
    mode = payload.get('mode')
    if not entity_id or not mode:
        return jsonify(success=False, error='entity_id and mode are required'), 400
    entity = current_game.get_entity_by_uid(entity_id)
    if entity is None:
        return jsonify(success=False, error='Entity not found'), 404
    if not (callable(getattr(entity, 'is_npc', None)) and entity.is_npc()):
        return jsonify(success=False, error='Conversation mode applies to NPCs only'), 400
    try:
        set_npc_conversation_mode(game_session, entity_id, mode)
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400
    return jsonify(
        success=True,
        entity_uid=entity_id,
        **npc_conversation_mode_payload(current_game, game_session, entity),
    )


def _require_dm():
    if not session.get('username'):
        return jsonify(error='Unauthorized'), 401
    if 'dm' not in user_role():
        return jsonify(error='Forbidden'), 403
    return None


@dm_bp.route('/admin/map_sets', methods=['GET'])
def admin_list_map_sets():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers.map_sets import map_sets_payload
    current_game = get_current_game()
    try:
        current_map = current_game.get_map_for_user(session['username']).name
    except Exception:
        current_map = None
    return jsonify(success=True, **map_sets_payload(current_game, current_map))


@dm_bp.route('/admin/map_set/activate', methods=['POST'])
def admin_activate_map_set():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers.map_sets import activate_map_set
    payload = request.get_json(silent=True) or request.form or {}
    set_id = payload.get('map_set') or payload.get('id')
    if not set_id:
        return jsonify(error='map_set is required'), 400
    try:
        result = activate_map_set(get_current_game(), set_id)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    try:
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
    except Exception:
        pass
    return jsonify(success=True, **result)


@dm_bp.route('/admin/map_set/create', methods=['POST'])
def admin_create_map_set():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers.map_sets import create_map_set, map_sets_payload
    payload = request.get_json(silent=True) or request.form or {}
    set_id = payload.get('id') or payload.get('map_set')
    label = payload.get('label')
    if not set_id:
        return jsonify(error='id is required'), 400
    try:
        created = create_map_set(get_current_game(), set_id, label=label)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(success=True, **created, **map_sets_payload(get_current_game()))


@dm_bp.route('/admin/map_set/assign_map', methods=['POST'])
def admin_assign_map_set():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers.map_sets import assign_map_to_set, map_sets_payload
    payload = request.get_json(silent=True) or request.form or {}
    map_name = payload.get('map_name') or payload.get('map')
    set_id = payload.get('map_set')
    if not map_name or not set_id:
        return jsonify(error='map_name and map_set are required'), 400
    try:
        result = assign_map_to_set(get_current_game(), map_name, set_id)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    return jsonify(success=True, **result, **map_sets_payload(get_current_game()))


@dm_bp.route('/admin/map_set/place_party', methods=['POST'])
def admin_place_party():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers.map_sets import place_party
    payload = request.get_json(silent=True) or request.form or {}
    map_name = payload.get('map_name') or payload.get('map')
    x = payload.get('x')
    y = payload.get('y')
    if not map_name:
        return jsonify(error='map_name is required'), 400
    try:
        result = place_party(
            get_current_game(),
            map_name,
            x=int(x) if x is not None and x != '' else None,
            y=int(y) if y is not None and y != '' else None,
        )
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    try:
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
    except Exception:
        pass
    return jsonify(success=True, **result)


@dm_bp.route('/admin/sidekick', methods=['POST'])
def admin_sidekick():
    denied = _require_dm()
    if denied:
        return denied
    payload = request.get_json(silent=True) or request.form or {}
    op = str(payload.get('op') or '').strip().lower()
    entity_uid = payload.get('entity_uid') or payload.get('entity_id')
    from natural20.sidekick import (
        is_auto_follow_sidekick,
        is_in_party_sidekick,
        iter_in_party_sidekicks,
        sidekick_owners,
        sidekick_records,
    )
    from webapp.blueprints.helpers.sidekick_control import (
        assign_owners_and_control,
        join_party_and_control,
        leave_party_and_control,
        set_auto_follow_and_control,
    )
    session = get_game_session()
    if op == 'list':
        listed = []
        for entity in iter_in_party_sidekicks(session):
            listed.append({
                'entity_uid': getattr(entity, 'entity_uid', None),
                'name': entity.label() if hasattr(entity, 'label') else str(entity),
                'owners': sidekick_owners(session, entity),
                'auto_follow': is_auto_follow_sidekick(session, entity),
            })
        return jsonify(success=True, sidekicks=listed, records=sidekick_records(session))
    entity = get_current_game().get_entity_by_uid(entity_uid) if entity_uid else None
    if entity is None:
        return jsonify(error='entity_uid is required'), 400
    owners = payload.get('owners') or []
    if isinstance(owners, str):
        owners = [owners]
    owner = payload.get('owner')
    if owner and owner not in owners:
        owners.append(owner)
    try:
        if op == 'join':
            rec = join_party_and_control(
                entity,
                owners,
                sidekick_class=payload.get('sidekick_class'),
                sidekick_level=payload.get('sidekick_level'),
                role=payload.get('role'),
            )
        elif op == 'leave':
            rec = leave_party_and_control(entity, hostile=bool(payload.get('hostile')))
        elif op == 'assign_owner':
            rec = assign_owners_and_control(entity, owners)
        elif op == 'auto_follow':
            if not is_in_party_sidekick(session, entity):
                return jsonify(error='entity is not an in-party sidekick'), 400
            rec = set_auto_follow_and_control(entity, bool(payload.get('enabled', True)))
        else:
            return jsonify(error='op must be list, join, leave, assign_owner, or auto_follow'), 400
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    try:
        get_current_game().bump_render_epoch()
        get_socketio().emit('message', {'type': 'refresh_map'})
    except Exception:
        pass
    return jsonify(success=True, entity_uid=entity_uid, record=rec)


def _emit_dm_notes_changed(map_name):
    """Notify DM clients to refetch notes. Payload has no note text."""
    try:
        get_socketio().emit('message', {'type': 'dm_notes_changed', 'map': map_name})
    except Exception:
        pass


def _resolve_notes_map(current_game, map_name):
    requested = str(map_name or '').strip()
    maps = getattr(current_game, 'maps', None) or {}
    session_maps = getattr(getattr(current_game, 'game_session', None), 'maps', None) or {}
    known = set(maps) | set(session_maps)
    if requested:
        if known and requested not in known:
            raise ValueError(f'Unknown map: {requested}')
        return requested
    username = session.get('username')
    getter = getattr(current_game, 'get_map_for_user', None)
    if callable(getter) and username:
        battle_map = getter(username)
        if battle_map is not None:
            return battle_map.name
    if maps:
        return next(iter(maps))
    raise ValueError('map_name is required')


@dm_bp.route('/dm/notes', methods=['GET'])
def dm_notes_list():
    denied = _require_dm()
    if denied:
        return denied
    from natural20.dm_notes import list_notes

    current_game = get_current_game()
    try:
        map_name = _resolve_notes_map(current_game, request.args.get('map_name'))
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400
    notes = list_notes(current_game.game_session, map_name)
    return jsonify(success=True, map=map_name, notes=notes)


@dm_bp.route('/dm/notes', methods=['POST'])
def dm_notes_upsert():
    denied = _require_dm()
    if denied:
        return denied
    from natural20.dm_notes import upsert_note

    payload = request.get_json(silent=True) or {}
    current_game = get_current_game()
    try:
        map_name = _resolve_notes_map(
            current_game,
            payload.get('map_name') or payload.get('map'),
        )
        saved = upsert_note(
            current_game.game_session,
            map_name,
            x=payload.get('x'),
            y=payload.get('y'),
            text=payload.get('text'),
            title=payload.get('title'),
            note_id=payload.get('id') or payload.get('note_id'),
        )
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400
    _emit_dm_notes_changed(map_name)
    return jsonify(success=True, map=map_name, note=saved)


@dm_bp.route('/dm/notes/move', methods=['POST'])
def dm_notes_move():
    denied = _require_dm()
    if denied:
        return denied
    from natural20.dm_notes import move_note

    payload = request.get_json(silent=True) or {}
    note_id = payload.get('id') or payload.get('note_id')
    current_game = get_current_game()
    try:
        map_name = payload.get('map_name') or payload.get('map')
        if map_name:
            map_name = _resolve_notes_map(current_game, map_name)
        saved = move_note(
            current_game.game_session,
            note_id,
            payload.get('x'),
            payload.get('y'),
            map_name=map_name,
        )
    except ValueError as exc:
        return jsonify(success=False, error=str(exc)), 400
    _emit_dm_notes_changed(saved.get('map'))
    return jsonify(success=True, map=saved.get('map'), note=saved)


@dm_bp.route('/dm/notes/<note_id>', methods=['DELETE'])
def dm_notes_delete(note_id):
    denied = _require_dm()
    if denied:
        return denied
    from natural20.dm_notes import delete_note, find_note

    current_game = get_current_game()
    map_name = request.args.get('map_name') or request.args.get('map')
    payload = request.get_json(silent=True) or {}
    if not map_name:
        map_name = payload.get('map_name') or payload.get('map')
    existing = find_note(current_game.game_session, note_id, map_name)
    if existing is None:
        return jsonify(success=False, error='Note not found'), 404
    delete_note(current_game.game_session, note_id, existing.get('map'))
    _emit_dm_notes_changed(existing.get('map'))
    return jsonify(success=True, map=existing.get('map'), id=note_id)


# ---------------------------------------------------------------------------
# 3D VTT token models (HeroForge-style figures) — see docs/VTT_3D.md
# ---------------------------------------------------------------------------

def _emit_vtt3d_tokens_changed():
    try:
        get_socketio().emit('message', {'type': 'refresh_map'})
    except Exception:
        pass


def _token_model_entities_for_suggestions():
    """Entity identities the DM can bind a token model to."""
    seen = {}
    current_game = get_current_game()
    for battle_map in (getattr(current_game, 'maps', {}) or {}).values():
        for entity in list(getattr(battle_map, 'entities', []) or []):
            uid = str(getattr(entity, 'entity_uid', '') or '')
            if not uid or uid in seen:
                continue
            npc_type = getattr(entity, 'npc_type', None)
            if not npc_type:
                props = getattr(entity, 'properties', None) or {}
                npc_type = props.get('id') if isinstance(props, dict) else None
            seen[uid] = {
                'uid': uid,
                'name': getattr(entity, 'name', None) or uid,
                'type': npc_type,
            }
    return sorted(seen.values(), key=lambda e: str(e['name']).lower())


@dm_bp.route('/dm/token_models', methods=['GET'])
def dm_token_models_list():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers import token_models

    game_session = get_game_session()
    return jsonify(
        success=True,
        library=token_models.list_library(game_session),
        assignments=token_models.get_assignments(game_session),
        entities=_token_model_entities_for_suggestions(),
    )


@dm_bp.route('/dm/token_models/upload', methods=['POST'])
def dm_token_models_upload():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers import token_models

    file = request.files.get('model') or request.files.get('file')
    if file is None:
        return jsonify(success=False, error='No file uploaded'), 400
    result = token_models.save_upload(
        get_game_session(), file, color=request.form.get('color'))
    if result.get('error'):
        return jsonify(success=False, **result), 400

    game_session = get_game_session()
    key = (request.form.get('key') or '').strip()
    if key and result.get('models'):
        token_models.set_assignment(game_session, key, {'src': result['models'][0]})
        _emit_vtt3d_tokens_changed()
    return jsonify(success=True, assignments=token_models.get_assignments(game_session), **result)


@dm_bp.route('/dm/token_models/assign', methods=['POST'])
def dm_token_models_assign():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers import token_models

    payload = request.get_json(silent=True) or {}
    key = str(payload.get('key') or '').strip()
    if not key:
        return jsonify(success=False, error='Missing entity key'), 400
    spec = {
        field: payload.get(field)
        for field in ('src', 'scale', 'y', 'height', 'rotate_y', 'color', 'label')
        if payload.get(field) is not None
    }
    src = str(spec.get('src') or '').strip()
    if src and not src.startswith(('http://', 'https://')):
        from natural20.web.vtt3d_catalog import resolve_token_src

        resolved = resolve_token_src(
            getattr(get_game_session(), 'root_path', None), src)
        if resolved:
            spec['src'] = resolved
    saved = token_models.set_assignment(get_game_session(), key, spec)
    if saved is None:
        return jsonify(success=False, error='Missing or invalid model src'), 400
    _emit_vtt3d_tokens_changed()
    return jsonify(success=True, key=key, spec=saved,
                   assignments=token_models.get_assignments(get_game_session()))


@dm_bp.route('/dm/token_models/unassign', methods=['POST'])
def dm_token_models_unassign():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers import token_models

    payload = request.get_json(silent=True) or {}
    key = str(payload.get('key') or '').strip()
    if not token_models.remove_assignment(get_game_session(), key):
        return jsonify(success=False, error='No assignment for that key'), 404
    _emit_vtt3d_tokens_changed()
    return jsonify(success=True, key=key,
                   assignments=token_models.get_assignments(get_game_session()))


@dm_bp.route('/dm/token_models/delete', methods=['POST'])
def dm_token_models_delete():
    denied = _require_dm()
    if denied:
        return denied
    from .helpers import token_models

    payload = request.get_json(silent=True) or {}
    result = token_models.delete_model(get_game_session(), payload.get('src'))
    if result.get('error'):
        return jsonify(success=False, **result), 404
    _emit_vtt3d_tokens_changed()
    return jsonify(success=True, **result,
                   assignments=token_models.get_assignments(get_game_session()))
