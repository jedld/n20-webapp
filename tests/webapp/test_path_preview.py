"""Regression tests for budget-aware movement path previews."""
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from flask import Flask

from natural20.battle import Battle
from natural20.map import Map
from natural20.player_character import PlayerCharacter
from natural20.session import Session
from webapp.blueprints import navigation


ROOT = Path(__file__).resolve().parents[3]


def _combat_fixture(speed=20):
    session = Session(root_path=str(ROOT / 'tests' / 'fixtures'))
    battle_map = Map(session, 'path_finding_test')
    entity = PlayerCharacter.load(session, 'high_elf_fighter.yml')
    # PlayerCharacter has class-specific speed behavior; a simple deterministic
    # speed makes the budget boundaries in these tests explicit.
    entity.speed = lambda: speed
    battle_map.add(entity, 0, 0)
    battle = Battle(session, battle_map)
    battle.add(entity, 'b', add_to_initiative=True)
    state = battle.entity_state_for(entity)
    state.update(action=1, bonus_action=0, movement=5)
    return session, battle_map, battle, entity, state


def _route_client():
    session, battle_map, battle, entity, state = _combat_fixture()

    class Game:
        @staticmethod
        def get_map_for_user(_username):
            return battle_map

        @staticmethod
        def get_current_battle():
            return battle

        @staticmethod
        def render_epoch_for_user(_username):
            return 1

        @staticmethod
        def get_pov_entity_for_user(_username):
            return entity

    Game.game_session = session
    Game.session = session
    app = Flask(__name__)
    app.secret_key = 'path-preview-tests'
    app.config['TESTING'] = True
    app.register_blueprint(navigation.navigation_bp)
    client = app.test_client()
    with client.session_transaction() as flask_session:
        flask_session['username'] = 'dm'
    navigation._PATH_RESPONSE_CACHE.clear()
    navigation._DIFFICULT_TERRAIN_CACHE.clear()
    return client, battle_map, battle, entity, state, Game


def test_dash_movement_counts_remaining_action_slots():
    _, _, battle, entity, state = _combat_fixture(speed=20)
    state.update(action=2, bonus_action=0, movement=0)
    assert navigation._path_dash_movement(entity, battle) == 40

    state.update(action=0, bonus_action=0)
    assert navigation._path_dash_movement(entity, battle) == 0


def test_dash_movement_does_not_advertise_escape_from_grapple():
    _, _, battle, entity, state = _combat_fixture(speed=20)
    state.update(action=1, bonus_action=0, movement=0)
    entity.do_grappled_by(entity)
    assert navigation._path_dash_movement(entity, battle) == 0


def test_path_preview_colors_use_normal_then_dash_then_unreachable():
    _, battle_map, battle, entity, _ = _combat_fixture(speed=20)
    path = [[x, 0] for x in range(8)]
    colors = navigation._path_preview_colors(
        battle_map,
        entity,
        path,
        battle,
        available_movement=5,
        dash_movement=20,
        exploration=False,
        can_move=True,
    )
    assert colors == [
        'normal', 'dash', 'dash', 'dash', 'dash', 'unreachable', 'unreachable',
    ]


def test_route_colors_and_cache_invalidate_after_dash():
    client, _, _, _, state, game = _route_client()
    query = {'from[x]': 0, 'from[y]': 0, 'to[x]': 3, 'to[y]': 0}
    with patch('webapp.blueprints.navigation.get_current_game', return_value=game):
        first = client.get('/path', query_string=query).get_json()
        assert first['path_colors'] == ['normal', 'dash', 'dash']
        assert first['dash_movement'] == 20
        assert first['reachable'] is False

        # Taking Dash spends the action and adds Speed to the movement pool.
        # The same URL must not return the old cached yellow preview.
        state.update(action=0, movement=35)
        second = client.get('/path', query_string=query).get_json()
        assert second['path_colors'] == ['normal', 'normal', 'normal']
        assert second['dash_movement'] == 0
        assert second['reachable'] is True


def test_accumulated_loop_is_preserved_and_metadata_aligns():
    client, _, _, _, _, game = _route_client()
    accumulated = [[0, 0], [1, 0], [0, 0]]
    query = {
        'from[x]': 0,
        'from[y]': 0,
        'to[x]': 1,
        'to[y]': 0,
        'accumulatedPath': str(accumulated).replace("'", '"'),
    }
    with patch('webapp.blueprints.navigation.get_current_game', return_value=game):
        response = client.get('/path', query_string=query)
        assert response.status_code == 200
        data = response.get_json()
        assert data['path'] == [[0, 0], [1, 0]]
        full_path = accumulated + data['path'][1:]
        assert full_path == [[0, 0], [1, 0], [0, 0], [1, 0]]
        assert [(entry['x'], entry['y']) for entry in data['terrain_info']] == [
            tuple(point) for point in full_path
        ]
        assert len(data['path_colors']) == len(full_path) - 1


def test_stack_metadata_uses_adjusted_budget_and_vertical_cost():
    _, battle_map, battle, entity, state = _combat_fixture(speed=30)
    state.update(action=0, bonus_action=0, movement=10)
    stack_plan = {
        'path': [[0, 0], [1, 0]],
        'stack_descent': {
            'base_path': [[0, 0], [1, 0], [2, 0]],
            'vertical_cost_grids': 1,
        },
        # Deliberately stale: metadata must recompute rather than trust the
        # planner's ordinary-turn budget when a reaction step supplies more.
        'cost': {'impediment': 'movement_budget'},
        'placeable': True,
    }
    metadata = navigation._stack_path_preview_metadata(
        battle_map,
        battle_map,
        entity,
        battle,
        stack_plan,
        [],
        available_movement=20,
        dash_movement=0,
        can_move=True,
        exploration=False,
    )
    assert metadata['reachable'] is True
    assert metadata['path_colors'] == ['normal']
    assert metadata['base_path_colors'] == ['normal', 'normal']
    assert stack_plan['cost']['impediment'] is None
    assert stack_plan['cost']['budget'] == 0

    # With only the ordinary two-grid budget, the same route is not executable.
    state.update(movement=10)
    limited_plan = {
        'path': [[0, 0], [1, 0]],
        'stack_descent': {
            'base_path': [[0, 0], [1, 0], [2, 0]],
            'vertical_cost_grids': 1,
        },
        'cost': {'impediment': None},
        'placeable': True,
    }
    limited = navigation._stack_path_preview_metadata(
        battle_map,
        battle_map,
        entity,
        battle,
        limited_plan,
        [],
        available_movement=10,
        dash_movement=0,
        can_move=True,
        exploration=False,
    )
    assert limited['reachable'] is False
    assert limited['base_path_colors'] == ['unreachable', 'unreachable']
    assert limited_plan['cost']['impediment'] == 'movement_budget'


def test_immobile_preview_is_not_colored_as_executable():
    _, battle_map, battle, entity, _ = _combat_fixture(speed=20)
    colors = navigation._path_preview_colors(
        battle_map,
        entity,
        [[0, 0], [1, 0], [2, 0]],
        battle,
        available_movement=0,
        dash_movement=0,
        exploration=True,
        can_move=False,
    )
    assert colors == ['unreachable', 'unreachable']


def test_terrain_metadata_uses_direction_and_cache_namespace():
    class DirectionalMap:
        def __init__(self):
            self.origin = (0, 0)

        def difficult_terrain(self, _entity, _x, _y, _battle, from_pos=None):
            return from_pos == self.origin

    battle_map = DirectionalMap()
    entity = SimpleNamespace(entity_uid='terrain-test')
    navigation._DIFFICULT_TERRAIN_CACHE.clear()
    path = [[0, 0], [1, 0], [2, 0]]
    first = navigation._path_terrain_info(
        battle_map, entity, None, path, cache_namespace='first',
    )
    assert [entry['difficult'] for entry in first] == [False, True, False]

    battle_map.origin = (1, 0)
    second = navigation._path_terrain_info(
        battle_map, entity, None, path, cache_namespace='second',
    )
    assert [entry['difficult'] for entry in second] == [False, False, True]


def test_zero_length_route_is_not_reachable():
    client, _, _, _, _, game = _route_client()
    query = {'from[x]': 0, 'from[y]': 0, 'to[x]': 0, 'to[y]': 0}
    with patch('webapp.blueprints.navigation.get_current_game', return_value=game):
        data = client.get('/path', query_string=query).get_json()
    assert data['reachable'] is False


def test_exploration_blocked_suffix_is_not_colored_normal():
    _, battle_map, battle, entity, _ = _combat_fixture(speed=20)
    path = [[0, 0], [1, 0], [2, 0], [3, 0], [4, 0], [4, 1]]
    colors = navigation._path_preview_colors(
        battle_map,
        entity,
        path,
        battle,
        available_movement=None,
        dash_movement=0,
        exploration=True,
        can_move=True,
    )
    assert colors == ['normal', 'normal', 'normal', 'normal', 'unreachable']


def test_reaction_step_budget_replaces_ordinary_movement_budget():
    client, _, _, entity, _, game = _route_client()
    query = {'from[x]': 0, 'from[y]': 0, 'to[x]': 3, 'to[y]': 0}
    with (
        patch('webapp.blueprints.navigation.get_current_game', return_value=game),
        patch('webapp.blueprints.navigation._step_window_budget', return_value=10),
        patch('webapp.blueprints.navigation._path_dash_movement', return_value=0),
        patch.object(entity, 'available_movement', return_value=30),
    ):
        data = client.get('/path', query_string=query).get_json()
    # Ten feet is two grids. The ordinary 30-ft pool must not make this route
    # reachable when MoveAction uses the reaction window's own budget.
    assert data['cost']['original_budget'] == 2
    assert data['reachable'] is False


def test_zero_reaction_step_budget_does_not_fall_back_to_ordinary_movement():
    client, _, _, entity, _, game = _route_client()
    query = {'from[x]': 0, 'from[y]': 0, 'to[x]': 3, 'to[y]': 0}
    with (
        patch('webapp.blueprints.navigation.get_current_game', return_value=game),
        patch('webapp.blueprints.navigation._step_window_budget', return_value=0),
        patch('webapp.blueprints.navigation._path_dash_movement', return_value=0),
        patch.object(entity, 'available_movement', return_value=30),
    ):
        data = client.get('/path', query_string=query).get_json()
    assert data['can_move'] is False
    assert data['cost']['original_budget'] == 0
    assert data['reachable'] is False
    assert data['path_colors'] == ['unreachable'] * 3


def test_failed_budget_step_is_not_charged():
    _, battle_map, battle, entity, _ = _combat_fixture(speed=20)
    result = navigation.compute_actual_moves(
        entity,
        [[0, 0], [1, 0], [2, 0]],
        battle_map,
        battle,
        1,
        test_placement=False,
    )
    assert result.impediment == 'movement_budget'
    assert result.movement == [[0, 0], [1, 0]]
    assert result.budget == 0
    assert result.cost == 1
