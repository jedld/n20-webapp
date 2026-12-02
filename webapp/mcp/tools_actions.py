"""Action / battle-flow MCP tools.

These tools mirror the operations a DM (or the active player) would
trigger from the webapp UI: list available actions for an entity,
execute a generic action by name (uses :func:`autobuild` to materialise
target / option choices), drive movement along a path, and
start / end / advance battles.
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from natural20.actions.interact_action import InteractAction
from natural20.dm import DungeonMaster

from .context import MCPContext
from .tool_registry import ToolRegistry, tool, tool_error


def _with_dm_mcp_privileges(entity: Any, fn: Callable[[], Any]) -> Any:
    """Temporarily set ``is_admin`` so interactions match DM / backstage checks."""
    old = getattr(entity, 'is_admin', False)
    try:
        entity.is_admin = True
        return fn()
    finally:
        entity.is_admin = old


def _infer_action_type_from_opts(opts: Dict[str, Any]) -> Optional[str]:
    """When models omit ``action_type`` they often put ``open`` / ``use`` in ``opts``."""
    hint = opts.get('object_action') or opts.get('action')
    if not isinstance(hint, str) or not hint.strip():
        return None
    low = hint.strip().lower()
    if low in (
        'open', 'close', 'interact', 'use', 'pick', 'lock', 'unlock',
        'pull', 'push', 'read', 'search',
    ):
        return 'InteractAction'
    return None


def _is_dm_direct_interact_context(entity_uid: Optional[str]) -> bool:
    """When True, DM interacts as DM UI does — no PC uid needed as map anchor."""
    if entity_uid is None:
        return True
    s = str(entity_uid).strip().lower()
    if not s:
        return True
    return s in (DungeonMaster.DM_ENTITY_UID.lower(), 'dm')


def register(registry: ToolRegistry) -> None:
    @tool(
        registry,
        name='actions.list_available',
        description='List the actions an entity can take right now (resource-aware). '
                    'Optional `interact_only=True` to filter to interaction actions. '
                    'Defaults `admin_actions=true` (MCP is DM-facing).',
        input_schema={
            'type': 'object',
            'required': ['entity_uid'],
            'properties': {
                'entity_uid': {'type': 'string'},
                'interact_only': {'type': 'boolean', 'default': False},
                'admin_actions': {'type': 'boolean', 'default': True},
            },
        },
        category='actions',
    )
    def list_available(context: MCPContext, entity_uid: str,
                       interact_only: bool = False,
                       admin_actions: bool = True):
        ent = _resolve(context, entity_uid)
        battle = _safe(lambda: context.current_game.get_current_battle())
        battle_map = context.map_for_entity(ent)
        try:
            actions = _with_dm_mcp_privileges(ent, lambda: ent.available_actions(
                context.game_session, battle, auto_target=False,
                map=battle_map, interact_only=bool(interact_only),
                admin_actions=bool(admin_actions),
            )) or []
        except Exception as exc:
            raise tool_error(f'Failed to list actions: {exc}')
        rows: List[Dict[str, Any]] = []
        for act in actions:
            name = getattr(act, 'name', None)
            if callable(name):
                # some actions expose name as a method (e.g. SpellAction)
                name = _safe(name)
            rows.append({
                'action_type': act.__class__.__name__,
                'name': name,
                'label': _safe(lambda a=act: a.label()),
                'as_action': _safe(lambda a=act: a.as_action),
                'as_bonus_action': _safe(lambda a=act: a.as_bonus_action),
            })
        return {'entity_uid': entity_uid, 'actions': rows}

    @tool(
        registry,
        name='actions.execute',
        description='Execute a non-movement action for an entity. Engine performs '
                    'auto-targeting via autobuild. Pass a target entity uid in `target` '
                    'and free-form options in `opts` (e.g. spell name, at_level, '
                    'knock_unconscious=true for melee knockout, grapple_instead=true for '
                    'NPC attacks with a grapple_instead option, size=<feet> for '
                    'slider-sized spells like wall_of_force). '
                    'For doors and map objects, use action_type "InteractAction" (or omit '
                    'it and set opts.action to "open", "close", etc.). '
                    'InteractAction with `target` uses the DungeonMaster actor (same as '
                    'the DM UI). Omit `entity_uid` or pass "dungeon_master" so the DM '
                    'acts directly; only pass a character uid if you need that token as '
                    'the map anchor.',
        input_schema={
            'type': 'object',
            'properties': {
                'entity_uid': {
                    'type': 'string',
                    'description': 'Required for most actions. For InteractAction with '
                                    '`target` (doors/objects), omit or use '
                                    '"dungeon_master" for DM-direct interaction.',
                },
                'action_type': {'type': 'string',
                                 'description': 'Python action class name, e.g. '
                                                '"InteractAction", "AttackAction", '
                                                '"SpellAction". Optional if opts.action '
                                                'implies an interaction.'},
                'target': {'type': 'string',
                            'description': 'Target entity or map-object uid (optional)'},
                'opts': {'type': 'object', 'default': {}},
            },
        },
        category='actions',
    )
    def execute(context: MCPContext, entity_uid: Optional[str] = None,
                action_type: Optional[str] = None,
                target: Optional[str] = None, opts: Optional[Dict[str, Any]] = None):
        opts = dict(opts or {})
        if not (action_type and str(action_type).strip()):
            inferred = _infer_action_type_from_opts(opts)
            if inferred:
                action_type = inferred
        if not action_type or not str(action_type).strip():
            raise tool_error(
                "Missing action_type for tool 'actions.execute' "
                '(or provide opts.action / opts.object_action, e.g. "open").'
            )
        action_type = str(action_type).strip()
        klass = context.resolve_action_class(action_type)
        if klass is None:
            raise tool_error(f'Unknown action type: {action_type}')

        # Mirror Flask ``select_object`` when DM acts on a map object: use
        # :class:`DungeonMaster` as ``InteractAction.source`` so doors/open work
        # without adjacency to a PC. POV/map anchor uses the target object when
        # ``entity_uid`` is omitted or ``dungeon_master`` so models need not name a PC.
        if klass.__name__ == 'InteractAction' and target is not None:
            target_obj = context.resolve_entity(target)
            if target_obj is None:
                raise tool_error(f'Target not found: {target}')
            verb = opts.get('object_action') or opts.get('action')
            if not isinstance(verb, str) or not verb.strip():
                raise tool_error(
                    'InteractAction with target requires opts.action or '
                    'opts.object_action (e.g. "open").'
                )
            verb = verb.strip()
            if _is_dm_direct_interact_context(entity_uid):
                pov_anchor = target_obj
                dm_direct = True
            else:
                pov_anchor = _resolve(context, str(entity_uid).strip())
                dm_direct = False
            gm = DungeonMaster(context.game_session, name='dm')
            interact = InteractAction(context.game_session, gm, 'interact')
            interact.object_action = verb
            interact.target = target_obj
            try:
                context.current_game.commit_and_update('dm', interact, [pov_anchor])
            except Exception as exc:
                raise tool_error(f'Action failed during commit: {exc}')
            if dm_direct:
                context.log_dm(f'DM InteractAction ({verb}) on {target_obj}')
            else:
                context.log_dm(
                    f'DM InteractAction ({verb}) on {target_obj} '
                    f'(map anchor: {pov_anchor.label()})'
                )
            context.emit_refresh()
            out: Dict[str, Any] = {
                'action_type': action_type,
                'committed': True,
                'actor': 'dungeon_master',
                'target_uid': str(getattr(target_obj, 'entity_uid', '') or ''),
            }
            if not dm_direct:
                out['context_entity_uid'] = str(getattr(pov_anchor, 'entity_uid', '') or '')
            return out

        if entity_uid is None or not str(entity_uid).strip():
            raise tool_error(
                "Missing entity_uid for tool 'actions.execute' "
                '(required for this action type).'
            )
        ent = _resolve(context, str(entity_uid).strip())
        battle = _safe(lambda: context.current_game.get_current_battle())
        battle_map = context.map_for_entity(ent)

        match: List[Any] = []
        if target is not None:
            target_entity = context.resolve_entity(target)
            if target_entity is None:
                raise tool_error(f'Target entity not found: {target}')
            match.append(target_entity)

        if klass.__name__ == 'InteractAction':
            verb = opts.get('object_action') or opts.get('action')
            if isinstance(verb, str) and verb.strip():
                match.append(verb.strip())

        if klass.__name__ == 'SpellAction':
            # autobuild's select_spell / select_choice filters by the same
            # match list as targets: include the spell slug and any menu
            # choice (e.g. Enlarge/Reduce's "enlarge") so the build succeeds.
            spell = opts.get('spell')
            if isinstance(spell, str) and spell.strip():
                match.append(spell.strip())
            spell_choice = opts.get('choice')
            if isinstance(spell_choice, str) and spell_choice.strip():
                match.append(spell_choice.strip())
            # Numeric slider steps (select_slider, e.g. Wall of Force wall
            # length / dome radius / cube side in feet): pass the size number
            # through match; non-numeric entries are ignored by that step.
            size = opts.get('size')
            if isinstance(size, (int, float)) and not isinstance(size, bool):
                match.append(float(size))

        if klass.__name__ == 'FlyAltitudeAction':
            # Hover altitude (docs/ELEVATION.md): stepper-style absolute
            # altitude in feet; no targeting, so build it directly.
            altitude_ft = opts.get('altitude_ft')
            if altitude_ft is None:
                raise tool_error('FlyAltitudeAction requires opts.altitude_ft '
                                 '(feet above the current square floor)')
            try:
                action = klass(context.game_session, ent, 'fly_altitude',
                               {'altitude_ft': float(altitude_ft)})
            except (TypeError, ValueError):
                raise tool_error('opts.altitude_ft must be a number (feet)')
            try:
                _with_dm_mcp_privileges(ent, lambda: context.current_game.commit_and_update('dm', action, [ent]))
            except Exception as exc:
                raise tool_error(f'Action failed during commit: {exc}')
            context.log_dm(f"DM hovered {ent.label()} at {getattr(ent, 'altitude_ft', 0)} ft")
            context.emit_refresh()
            return {
                'entity_uid': entity_uid,
                'action_type': action_type,
                'committed': True,
                'altitude_ft': float(getattr(ent, 'altitude_ft', 0.0) or 0.0),
            }

        if klass.__name__ in ('MountAction', 'DismountAction', 'MountCommandAction'):
            action = klass(context.game_session, ent)
            if klass.__name__ == 'MountAction':
                if target is None:
                    raise tool_error('MountAction requires a target mount uid')
                mode = opts.get('choice', 'controlled')
                if mode not in ('controlled', 'independent'):
                    raise tool_error('MountAction opts.choice must be controlled or independent')
                action.opts['controlled'] = mode == 'controlled'
                action.target = context.resolve_entity(target)
            elif klass.__name__ == 'DismountAction':
                action.target = opts.get('position')
            else:
                action.choice = opts.get('choice')
            if not action.validate(battle_map, battle=battle):
                raise tool_error('; '.join(action.errors))
            try:
                context.current_game.commit_and_update('dm', action, [ent])
            except AsyncReactionHandler as exc:
                return _park_pending_reaction(context, exc)
            except Exception as exc:
                raise tool_error(f'Action failed during commit: {exc}')
            context.emit_refresh()
            return {'entity_uid': entity_uid, 'action_type': action_type, 'committed': True}

        from natural20.utils.action_builder import autobuild

        def _build_action():
            return autobuild(context.game_session, klass, ent, battle,
                             map=battle_map, auto_target=True,
                             match=match if match else None,
                             **opts)

        try:
            built = _with_dm_mcp_privileges(ent, _build_action)
        except Exception as exc:
            raise tool_error(f'Failed to build action: {exc}')
        if not built:
            raise tool_error('No valid action could be built (no legal targets/options)')
        action = built[0]
        from webapp.blueprints.helpers.action_utils import apply_knock_unconscious_opt
        apply_knock_unconscious_opt(action, opts)
        try:
            _with_dm_mcp_privileges(ent, lambda: context.current_game.commit_and_update('dm', action, [ent]))
        except Exception as exc:
            raise tool_error(f'Action failed during commit: {exc}')
        context.log_dm(f"DM executed {action_type} for {ent.label()}")
        context.emit_refresh()
        return {
            'entity_uid': entity_uid,
            'action_type': action_type,
            'committed': True,
            'hp_after': _safe(lambda: ent.hp()),
        }

    @tool(
        registry,
        name='actions.move',
        description='Move an entity along a path of grid coordinates. The first '
                    'coordinate must be the entity\'s current position. In battle, '
                    'movement is enforced against the entity\'s remaining speed.',
        input_schema={
            'type': 'object',
            'required': ['entity_uid', 'path'],
            'properties': {
                'entity_uid': {'type': 'string'},
                'path': {
                    'type': 'array',
                    'items': {'type': 'array', 'items': {'type': 'integer'}, 'minItems': 2, 'maxItems': 2},
                },
                'altitude_ft': {
                    'type': 'number',
                    'description': 'Flyers only: hover altitude (feet above the '
                                   'destination square floor) when the move ends. '
                                   'Costs 1 ft of movement per ft up/down.',
                },
            },
        },
        category='actions',
    )
    def move(context: MCPContext, entity_uid: str, path: List[List[int]],
             altitude_ft: Optional[float] = None):
        ent = _resolve(context, entity_uid)
        battle = _safe(lambda: context.current_game.get_current_battle())
        battle_map = context.map_for_entity(ent)
        if battle_map is None:
            raise tool_error('Entity is not on a map')
        if not path or not isinstance(path, list):
            raise tool_error('path must be a non-empty list of [x,y] pairs')
        clean: List[List[int]] = [[int(p[0]), int(p[1])] for p in path]

        from natural20.actions.move_action import MoveAction
        mover = ent
        if ent.properties.get('mount_uid'):
            if not ent.properties.get('mount_controlled'):
                raise tool_error('An independent mount moves on its own')
            if battle and ent in battle.entities and battle.current_turn() is not ent:
                raise tool_error('The mount can move only on its rider\'s turn')
            mover = battle_map.entity_by_uid(ent.properties['mount_uid'])
            if mover is None:
                raise tool_error('Mount not found')
        action = MoveAction(context.game_session, mover, 'move')
        action.move_path = clean
        if altitude_ft is not None:
            action.target_altitude_ft = float(altitude_ft)
        # Reaction step window (Mantle of Inspiration,
        # natural20/utils/reaction_steps.py): an out-of-turn move by a
        # windowed combatant is paid with its reaction and provokes no
        # opportunity attacks (mirrors the web /action route).
        if battle is not None and ent in getattr(battle, 'entities', {}):
            from natural20.utils import reaction_steps
            if reaction_steps.step_window(ent, battle) \
                    and battle.current_turn() is not ent:
                if not ent.has_reaction(battle):
                    reaction_steps.clear_step_window(battle, ent, notify=True)
                else:
                    action.reaction_move = True
                    action.ignore_opportunity_attacks = True
                    action.as_reaction = True
        try:
            context.current_game.commit_and_update('dm', action, [ent])
        except AsyncReactionHandler as exc:
            return _park_pending_reaction(context, exc)
        except Exception as exc:
            raise tool_error(f'Move failed: {exc}')
        context.emit_refresh()
        result = {
            'entity_uid': entity_uid,
            'from': clean[0],
            'to': clean[-1],
        }
        if altitude_ft is not None:
            result['altitude_ft'] = float(getattr(ent, 'altitude_ft', 0.0) or 0.0)
        return result

    @tool(
        registry,
        name='actions.end_turn',
        description='End the current entity\'s turn (advance battle to the next combatant). '
                    'During a legendary action phase this ends the legendary action instead. '
                    'When an AI turn is held for DM narration (battle pacing), this ends the held turn.',
        input_schema={'type': 'object', 'properties': {}},
        category='actions',
    )
    def end_turn(context: MCPContext):
        battle = _safe(lambda: context.current_game.get_current_battle())
        if battle is None:
            raise tool_error('No active battle')
        if getattr(battle, 'legendary_phase', None):
            ended = battle.legendary_phase
            context.current_game.advance_legendary_phase(battle)
            return {'ended_legendary_phase_uid': ended,
                    'legendary_phase_uid': battle.legendary_phase,
                    'current_uid': _safe(lambda: battle.current_turn().entity_uid),
                    'round': getattr(battle, 'round', None)}
        before = _safe(lambda: battle.current_turn().entity_uid)
        if getattr(context.current_game, 'dm_turn_hold', None):
            # Held AI turn: end it properly and let the game loop continue.
            context.current_game.release_dm_turn_hold()
            return {'released_held_turn_uid': before, 'previous_uid': before,
                    'round': getattr(battle, 'round', None)}
        try:
            battle.next_turn()
        except Exception as exc:
            raise tool_error(f'next_turn failed: {exc}')
        after = _safe(lambda: battle.current_turn().entity_uid)
        context.emit_refresh()
        return {'previous_uid': before, 'current_uid': after,
                'round': getattr(battle, 'round', None)}

    @tool(
        registry,
        name='actions.start_battle',
        description='Start a new battle. If `combatant_uids` is given, those entities '
                    'are added (group "a"/"b" alternating) before initiative is rolled. '
                    'Otherwise this initiates with all entities currently on the active map.',
        input_schema={
            'type': 'object',
            'properties': {
                'combatant_uids': {'type': 'array', 'items': {'type': 'string'}},
                'map_name': {'type': 'string'},
            },
        },
        category='actions',
    )
    def start_battle(context: MCPContext,
                      combatant_uids: Optional[List[str]] = None,
                      map_name: Optional[str] = None):
        from webapp.battle_management import start_battle as _start_battle

        try:
            result = _start_battle(
                context.current_game,
                context.game_session,
                combatant_uids=combatant_uids,
                map_name=map_name,
            )
        except ValueError as exc:
            raise tool_error(str(exc))
        context.log_dm(
            f"DM started battle on {result.get('map')} ({result.get('combatants')} combatants)"
        )
        context.emit_refresh()
        return result

    @tool(
        registry,
        name='actions.end_battle',
        description='End the current battle.',
        input_schema={'type': 'object', 'properties': {}},
        category='actions',
    )
    def end_battle(context: MCPContext):
        from webapp.battle_management import end_battle as _end_battle

        try:
            result = _end_battle(context.current_game)
        except ValueError as exc:
            raise tool_error(str(exc))
        context.log_dm("DM ended the active battle")
        context.emit_refresh()
        return result

    @tool(
        registry,
        name='actions.instruction',
        description='Drive a free-text player instruction executed step by step by '
                    'the System One decision model. op=start begins a run '
                    '(requires `instruction`), op=step advances one step, '
                    'op=stop cancels. Each step result: status=step (action '
                    'committed, call step again), done (finished), end_turn '
                    '(turn advanced), or an error message. Requires a live '
                    'decision (JEV) provider.',
        input_schema={
            'type': 'object',
            'properties': {
                'op': {'type': 'string', 'enum': ['start', 'step', 'stop']},
                'entity_uid': {'type': 'string'},
                'instruction': {'type': 'string'},
            },
            'required': ['op', 'entity_uid'],
        },
        category='actions',
    )
    def instruction(context: MCPContext, op: str = 'step',
                    entity_uid: Optional[str] = None,
                    instruction: Optional[str] = None):
        from webapp.blueprints.helpers.instruction_follow import (
            run_instruction_step,
            start_instruction,
            stop_instruction,
        )

        if not entity_uid:
            raise tool_error('entity_uid is required')
        username = 'dm'

        if op == 'start':
            if not instruction:
                raise tool_error('instruction is required for op=start')
            payload, code = start_instruction(username, entity_uid, instruction)
        elif op == 'stop':
            payload, code = stop_instruction(username, entity_uid)
        else:
            payload, code = run_instruction_step(username, entity_uid)

        if payload.get('status') == 'end_turn':
            # Mirror the Flask endpoint: advance the turn like end_turn does.
            battle = _safe(lambda: context.current_game.get_current_battle())
            if battle is not None:
                try:
                    battle.next_turn()
                except Exception as exc:
                    raise tool_error(f'next_turn failed: {exc}')
            payload['current_uid'] = _safe(
                lambda: battle.current_turn().entity_uid if battle else None)

        context.emit_refresh()
        if code:
            raise tool_error(payload.get('message') or 'instruction failed')
        return payload


def _resolve(context: MCPContext, entity_uid: str):
    ent = context.resolve_entity(entity_uid)
    if ent is None:
        raise tool_error(f'Entity not found: {entity_uid}')
    return ent


def _safe(fn):
    try:
        return fn()
    except Exception:
        return None
