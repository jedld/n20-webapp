import os
from unittest.mock import MagicMock, patch

os.environ.setdefault('TEMPLATE_DIR', os.path.abspath('templates'))

from natural20.actions.move_action import MoveAction
from natural20.map import Map
from natural20.npc import Npc
from natural20.player_character import PlayerCharacter
from natural20.session import Session
from natural20.utils.mounted_combat import mount
from webapp.app import app


def test_mount_action_and_movement_route():
    game_session = Session(root_path='tests/fixtures')
    battle_map = Map(game_session, None, name='mount_test', properties={
        'name': 'mount_test', 'map': {'base': ['..........'] * 6},
    })
    rider = PlayerCharacter.load(game_session, 'high_elf_fighter.yml')
    horse = Npc(game_session, 'riding_horse')
    battle_map.add(rider, 1, 1, 'a')
    battle_map.add(horse, 2, 1, 'a')
    game = MagicMock()
    game.get_current_battle.return_value = None
    game.get_entity_by_uid.side_effect = game_session.entity_by_uid
    game.canonical_map_entity.side_effect = lambda entity: entity
    game.get_map_for_entity.return_value = battle_map

    def commit(username, action, pov_entities):
        action.resolve(game_session, battle_map)
        if action.result:
            type(action).apply(None, action.result[0], game_session)
        return {'status': 'ok'}

    game.commit_and_update.side_effect = commit
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['username'] = 'alice'

    with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
            patch('webapp.blueprints.battle.get_game_session', return_value=game_session), \
            patch('webapp.blueprints.battle.entities_controlled_by', return_value=[rider]), \
            patch('webapp.blueprints.battle.controller_of', return_value=True):
        first = client.post('/action', json={'id': rider.entity_uid, 'action': 'MountAction'})
        assert first.get_json()['type'] == 'select_choice'
        second = client.post('/action', json={
            'id': rider.entity_uid, 'action': 'MountAction', 'opts': {'choice': 'controlled'},
            'target': horse.entity_uid,
        })
        assert second.get_json()['status'] == 'ok'
        assert rider.properties['mount_uid'] == horse.entity_uid

        response = client.post('/action', json={
            'id': rider.entity_uid, 'action': 'MoveAction', 'path': [[2, 1], [3, 1]],
        })
        assert response.status_code == 200
        executed = game.commit_and_update.call_args.args[1]
        assert isinstance(executed, MoveAction)
        assert executed.source is horse
        assert battle_map.position_of(rider) == battle_map.position_of(horse)

        response = client.post('/action', json={
            'id': rider.entity_uid, 'action': 'DismountAction',
            'mode': 'point_target', 'target': {'x': 2, 'y': 1},
        })
        assert response.get_json()['status'] == 'ok'
        assert not rider.properties.get('mount_uid')


def test_other_player_cannot_move_a_controlled_mount():
    game_session = Session(root_path='tests/fixtures')
    battle_map = Map(game_session, None, name='mount_test', properties={
        'name': 'mount_test', 'map': {'base': ['..........'] * 6},
    })
    rider = PlayerCharacter.load(game_session, 'high_elf_fighter.yml')
    horse = Npc(game_session, 'riding_horse')
    battle_map.add(rider, 1, 1, 'a')
    battle_map.add(horse, 2, 1, 'a')
    mount(battle_map, rider, horse)
    game = MagicMock()
    game.get_current_battle.return_value = None
    game.get_entity_by_uid.return_value = rider
    game.canonical_map_entity.return_value = rider
    game.get_map_for_entity.return_value = battle_map
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['username'] = 'bob'

    with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
            patch('webapp.blueprints.battle.entities_controlled_by', return_value=[]), \
            patch('webapp.blueprints.battle.controller_of', return_value=False), \
            patch('webapp.blueprints.battle.user_role', return_value=['player']):
        response = client.post('/action', json={
            'id': rider.entity_uid, 'action': 'MoveAction', 'path': [[2, 1], [3, 1]],
        })
    assert response.status_code == 403
    game.commit_and_update.assert_not_called()


def test_other_player_cannot_submit_mount_actions():
    game_session = Session(root_path='tests/fixtures')
    rider = PlayerCharacter.load(game_session, 'high_elf_fighter.yml')
    game = MagicMock()
    game.get_current_battle.return_value = None
    game.get_entity_by_uid.return_value = rider
    game.canonical_map_entity.return_value = rider
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['username'] = 'bob'

    with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
            patch('webapp.blueprints.battle.controller_of', return_value=False), \
            patch('webapp.blueprints.battle.user_role', return_value=['player']):
        for action in ('MountAction', 'DismountAction', 'MountCommandAction'):
            response = client.post('/action', json={'id': rider.entity_uid, 'action': action})
            assert response.status_code == 403
    game.commit_and_update.assert_not_called()


def test_targeting_shared_square_offers_mount_and_rider():
    game_session = Session(root_path='tests/fixtures')
    battle_map = Map(game_session, None, name='mount_test', properties={
        'name': 'mount_test', 'map': {'base': ['..........'] * 6},
    })
    rider = PlayerCharacter.load(game_session, 'high_elf_fighter.yml')
    horse = Npc(game_session, 'riding_horse')
    attacker = Npc(game_session, 'goblin')
    battle_map.add(rider, 1, 1, 'a')
    battle_map.add(horse, 2, 1, 'a')
    battle_map.add(attacker, 4, 1, 'b')
    mount(battle_map, rider, horse)
    game = MagicMock()
    game.get_current_battle.return_value = None
    game.get_entity_by_uid.return_value = attacker
    game.canonical_map_entity.return_value = attacker
    game.get_map_for_entity.return_value = battle_map
    client = app.test_client()
    with client.session_transaction() as sess:
        sess['username'] = 'dm'

    with patch('webapp.blueprints.battle.get_current_game', return_value=game), \
            patch('webapp.blueprints.battle.entities_controlled_by', return_value=[attacker]), \
            patch.object(battle_map, 'can_see', return_value=True):
        response = client.post('/action', json={
            'id': attacker.entity_uid, 'action': 'AttackAction', 'target': {'x': 2, 'y': 1},
        })
    result = response.get_json()
    assert result['status'] == 'multiple_targets'
    assert {uid for _, uid in result['entities']} == {rider.entity_uid, horse.entity_uid}


def test_mcp_mount_and_move_controlled_mount():
    from webapp.mcp import MCPContext, build_default_registry
    from webapp.blueprints.helpers.action_utils import action_type_to_class

    game_session = Session(root_path='tests/fixtures')
    battle_map = Map(game_session, None, name='mount_test', properties={
        'name': 'mount_test', 'map': {'base': ['..........'] * 6},
    })
    rider = PlayerCharacter.load(game_session, 'high_elf_fighter.yml')
    horse = Npc(game_session, 'riding_horse')
    battle_map.add(rider, 1, 1, 'a')
    battle_map.add(horse, 2, 1, 'a')
    game = MagicMock()
    game.get_current_battle.return_value = None
    game.get_entity_by_uid.side_effect = game_session.entity_by_uid
    game.get_map_for_entity.return_value = battle_map

    def commit(username, action, pov_entities):
        action.resolve(game_session, battle_map)
        if action.result:
            type(action).apply(None, action.result[0], game_session)
        return {'status': 'ok'}

    game.commit_and_update.side_effect = commit
    context = MCPContext(game_session_getter=lambda: game_session,
                         current_game_getter=lambda: game,
                         action_class_resolver=action_type_to_class)
    registry = build_default_registry()
    response = registry.call('actions.execute', {
        'entity_uid': rider.entity_uid, 'action_type': 'MountAction',
        'target': horse.entity_uid, 'opts': {'choice': 'controlled'},
    }, context=context)
    assert response['isError'] is False
    response = registry.call('actions.move', {
        'entity_uid': rider.entity_uid, 'path': [[2, 1], [3, 1]],
    }, context=context)
    assert response['isError'] is False
    assert game.commit_and_update.call_args.args[1].source is horse
    assert battle_map.position_of(rider) == battle_map.position_of(horse)


def test_mount_target_preview_in_combat():
    from natural20.battle import Battle
    from webapp.blueprints.battle import _entity_target_preview

    game_session = Session(root_path='tests/fixtures')
    battle_map = Map(game_session, None, name='mount_test', properties={
        'name': 'mount_test', 'map': {'base': ['..........'] * 6},
    })
    rider = PlayerCharacter.load(game_session, 'high_elf_fighter.yml')
    horse = Npc(game_session, 'riding_horse')
    battle_map.add(rider, 1, 1, 'a')
    battle_map.add(horse, 2, 1, 'a')
    battle = Battle(game_session, battle_map)
    battle.add(rider, 'a')
    battle.add(horse, 'a')
    battle.entity_state_for(rider)['movement'] = rider.speed()
    with patch('webapp.blueprints.battle.get_game_session', return_value=game_session):
        preview = _entity_target_preview(rider, horse, 'MountAction',
                                         {'choice': 'controlled'}, battle_map, battle)
    assert preview['valid_target'] is True


def test_app_mcp_context_resolves_mount_actions():
    import webapp.app as app_module
    from natural20.actions.mount_action import MountAction, DismountAction, MountCommandAction

    assert app_module._mcp_context.resolve_action_class('MountAction') is MountAction
    assert app_module._mcp_context.resolve_action_class('DismountAction') is DismountAction
    assert app_module._mcp_context.resolve_action_class('MountCommandAction') is MountCommandAction