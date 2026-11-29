"""Webapp glue for map battle scripts (webapp/scripted_battles.py).

Uses a real Session/Map with an ``on_map_load`` battle script and a stub
GameManagement (controllers, battle slot and loop scheduling are faked)."""
import json
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from natural20.event_manager import EventManager
from natural20.generic_controller import GenericController
from natural20.map import Map
from natural20.scripting import BattleScriptZone
from natural20.scripting.barriers import ScriptedBarrierZone
from natural20.session import Session

from webapp.scripted_battles import (
    arm_battle_scripts,
    battle_script_status,
    battle_scripts_auto_arm_allowed,
    finish_scripted_battle,
    maybe_start_scripted_battles,
)

SIZE = 12


def _campaign(tmp_path, script):
    (tmp_path / 'maps').mkdir(exist_ok=True)
    rows = ['.'] * SIZE
    base = ['.' * SIZE for _ in range(SIZE)]
    (tmp_path / 'maps' / 'arena.yml').write_text(yaml.safe_dump({
        'name': 'arena',
        'map': {'illumination': 1.0, 'base': base, 'meta': rows},
        'legend': {},
        'npc': [
            {'sub_type': 'goblin', 'name': 'Warren', 'position': [2, 2], 'group': 'a'},
            {'sub_type': 'goblin', 'name': 'Ruror', 'position': [8, 2], 'group': 'b'},
        ],
        'battle_script': script,
    }))
    (tmp_path / 'game.yml').write_text(yaml.safe_dump({
        'name': 'Scripted Fixture', 'ruleset': '5e-2014', 'starting_map': 'maps/arena',
        'groups': {'a': {'enemies': ['b']}, 'b': {'enemies': ['a']}},
    }))
    (tmp_path / 'index.json').write_text(json.dumps({
        'tile_size': 70, 'title': 't', 'logins': [], 'default_controllers': [],
    }))
    session = Session(root_path=str(tmp_path), event_manager=EventManager())
    battle_map = Map(session, 'maps/arena')
    session.register_map('arena', battle_map)
    return session, battle_map


class _StubGame:
    """The slice of GameManagement that scripted_battles uses."""

    def __init__(self, session, maps):
        self.game_session = session
        self.maps = maps
        self.battle = None
        self.loop_starts = 0

    def get_current_battle(self):
        return self.battle

    def set_current_battle(self, battle):
        self.battle = battle

    def schedule_game_loop(self, *, battle_start=False):
        self.loop_starts += 1
        return True

    def build_combat_controller_for_entity(self, entity, controller_kind=None):
        return GenericController(self.game_session)

    def play_battle_music(self, battle):
        pass


SCRIPT = {
    'id': 'arena_trial',
    'trigger': 'on_map_load',
    'once': True,
    'combat': {'controller': 'ai'},
    'on_battle_start': [
        {'barrier': {'around': 'groups', 'duration_rounds': 1}},
        {'hazard': {'id': 'burn', 'when': 'top_of_round',
                    'damage': {'dice': '1d8', 'damage_type': 'fire'},
                    'targets': {'kind': 'all'}}},
    ],
    'on_battle_end': [
        {'message': 'The arena falls silent.'},
    ],
}


def _setup(tmp_path):
    session, battle_map = _campaign(tmp_path, SCRIPT)
    game = _StubGame(session, {'arena': battle_map})
    return session, game


def test_maybe_start_scripted_battles_arms_once(tmp_path):
    session, game = _setup(tmp_path)

    status, = battle_script_status(game)
    assert status['id'] == 'arena_trial' and not status['has_run']

    started = maybe_start_scripted_battles(game)
    assert started == ['arena_trial']
    battle = game.get_current_battle()
    assert battle is not None and battle.started
    assert len(battle.combat_order) == 2
    for entity in battle.combat_order:
        assert battle.entities[entity]['initiative'] is not None
    assert len([z for z in battle.active_zones if isinstance(z, ScriptedBarrierZone)]) == 2
    assert len([z for z in battle.active_zones if isinstance(z, BattleScriptZone)]) == 1
    assert game.loop_starts == 1
    assert session.session_state['battle_scripts']['active']['id'] == 'arena_trial'

    # once: true — a second arming pass does nothing.
    assert maybe_start_scripted_battles(game) == []
    status, = battle_script_status(game)
    assert status['has_run'] and status['active']


def test_finish_scripted_battle_runs_end_steps(tmp_path):
    session, game = _setup(tmp_path)
    notes = []
    session.event_manager.register_event_listener(
        ['console'], lambda event: notes.append(event.get('message')))

    maybe_start_scripted_battles(game)
    battle = game.get_current_battle()

    finish_scripted_battle(game, battle)
    assert any('arena falls silent' in str(m) for m in notes)
    assert session.session_state['battle_scripts']['active'] is None

    # Combat-only zones burn out after demotion (end_current_battle demotes).
    from natural20.environment_zones import demote_battle_zones_to_environment
    demote_battle_zones_to_environment(battle)
    assert all(z.expired() for z in
               [z for z in battle.active_zones if isinstance(z, BattleScriptZone)])


def test_map_without_script_is_ignored(tmp_path):
    session, battle_map = _campaign(tmp_path, script=None)
    game = _StubGame(session, {'arena': battle_map})
    assert battle_script_status(game) == []
    assert maybe_start_scripted_battles(game) == []
    assert game.get_current_battle() is None


def test_edit_mode_suppresses_auto_arm(monkeypatch, tmp_path):
    """While the campaign is being authored the auto-arm must not start the
    scripted battle — but manual/DM-triggered runs stay available."""
    from webapp.blueprints.helpers import runtime_state

    def _fake_app(edit_mode):
        class _App:
            config = {'EDIT_MODE': edit_mode}
        return _App

    # --edit startup: auto-arm suppressed for every session.
    monkeypatch.setattr(runtime_state, 'get_app', _fake_app(True))
    monkeypatch.setattr(runtime_state, 'get_edit_mode', lambda: False)
    assert not battle_scripts_auto_arm_allowed()

    # Per-session edit mode: suppressed for the editing DM session only.
    monkeypatch.setattr(runtime_state, 'get_app', _fake_app(False))
    monkeypatch.setattr(runtime_state, 'get_edit_mode', lambda: True)
    assert not battle_scripts_auto_arm_allowed()

    session, game = _setup(tmp_path)
    # The connect hook skips arming while editing and leaves the one-shot
    # flag unset, so the script can still arm once editing is done.
    if battle_scripts_auto_arm_allowed():
        arm_battle_scripts(game)
    assert game.get_current_battle() is None
    assert not getattr(game, '_battle_scripts_armed', False)

    # Play mode: arm_battle_scripts starts it, exactly once per process.
    monkeypatch.setattr(runtime_state, 'get_edit_mode', lambda: False)
    assert battle_scripts_auto_arm_allowed()
    assert arm_battle_scripts(game) == ['arena_trial']
    assert game.get_current_battle() is not None
    assert arm_battle_scripts(game) == []
    assert game.loop_starts == 1
