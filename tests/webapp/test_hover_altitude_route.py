"""POST /action support for hover altitude (docs/ELEVATION.md).

``FlyAltitudeAction`` rises/descends a flying token (1 ft of movement per ft,
clamped to the movement left), and ``MoveAction`` accepts ``altitude_ft`` to
hover at after the move. Grounded creatures are refused.
"""

import os
import sys
import unittest
from unittest.mock import Mock, patch

WEBAPP_DIR = os.path.join(os.path.dirname(__file__), '..', '..', 'webapp')
if WEBAPP_DIR not in sys.path:
    sys.path.insert(0, WEBAPP_DIR)

template_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', 'templates'))
os.environ.setdefault('TEMPLATE_DIR', template_root)

from webapp.app import app  # noqa: E402
from natural20.actions.fly_altitude_action import FlyAltitudeAction  # noqa: E402
from natural20.actions.move_action import MoveAction  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402
from natural20.spell.fly_spell import FlySpell  # noqa: E402


class TestHoverAltitudeRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = Session(root_path='tests/fixtures', event_manager=EventManager())

    def setUp(self):
        self.battle_map = Map(self.session, 'battle_sim')
        self.battle = Battle(self.session, self.battle_map)
        self.fighter = PlayerCharacter(self.session, {
            'name': 'Sky', 'entity_uid': 'hoverfly', 'race': 'human',
            'classes': {'fighter': 5}, 'level': 5,
            'max_hp': 50, 'hp': 50, 'hit_die': 'inherit',
            'ability': {'str': 16, 'dex': 14, 'con': 14, 'int': 10, 'wis': 12, 'cha': 10},
            'equipped': ['longsword'], 'inventory': [{'type': 'longsword', 'qty': 1}],
            'token': ['F'], 'group': 'a',
        })
        self.session.register_entity(self.fighter)
        self.battle.add(self.fighter, 'a', position=[2, 5], add_to_initiative=True)
        self.battle.start()
        self.fighter.reset_turn(self.battle)
        # Grant real flight (Fly spell effect) and pin the movement budget.
        spell_props = self.session.load_spell('fly')
        spell = FlySpell(self.session, self.fighter, 'FlySpell', spell_props)
        FlySpell.apply(self.battle, {
            'type': 'fly_spell', 'source': self.fighter, 'target': self.fighter,
            'effect': spell, 'spell': spell_props,
        }, self.session)
        self.state = self.battle.entity_state_for(self.fighter)
        self.state['movement'] = 30

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_entity_by_uid = lambda uid: {
            self.fighter.entity_uid: self.fighter,
        }.get(uid)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity

        def commit(_username, action, _pov):
            # Real engine path: resolve against the battle and commit.
            action.resolve(self.session, self.battle_map, {'battle': self.battle})
            self.battle.commit(action)
            return {'status': 'ok'}

        self.current_game.commit_and_update.side_effect = commit

    def _post(self, body):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by',
                   return_value=[self.fighter.entity_uid]):
            return client.post('/action', json=body)

    def test_fly_altitude_changes_hover_and_spends_movement(self):
        response = self._post({
            'id': self.fighter.entity_uid,
            'action': 'FlyAltitudeAction',
            'opts': {'action_type': 'fly_altitude', 'altitude_ft': 15},
        })
        payload = response.get_json()
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(float(self.fighter.altitude_ft), 15.0)
        self.assertEqual(self.state['movement'], 15)

    def test_fly_altitude_clamps_to_movement_left(self):
        self._post({
            'id': self.fighter.entity_uid,
            'action': 'FlyAltitudeAction',
            'opts': {'action_type': 'fly_altitude', 'altitude_ft': 100},
        })
        self.assertEqual(float(self.fighter.altitude_ft), 30.0)
        self.assertEqual(self.state['movement'], 0)

    def test_fly_altitude_rejects_missing_altitude_and_groundlings(self):
        response = self._post({
            'id': self.fighter.entity_uid,
            'action': 'FlyAltitudeAction',
            'opts': {},
        })
        self.assertEqual(response.status_code, 400)
        self.fighter.land()
        response = self._post({
            'id': self.fighter.entity_uid,
            'action': 'FlyAltitudeAction',
            'opts': {'action_type': 'fly_altitude', 'altitude_ft': 10},
        })
        self.assertEqual(response.status_code, 400)

    def test_move_with_altitude_hovers_at_end_of_path(self):
        response = self._post({
            'id': self.fighter.entity_uid,
            'action': 'MoveAction',
            'opts': {'action_type': 'move', 'altitude_ft': 10},
            'path': [[2, 5], [3, 5], [4, 5]],
        })
        payload = response.get_json()
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(self.battle_map.position_of(self.fighter), [4, 5])
        self.assertEqual(float(self.fighter.altitude_ft), 10.0)
        # 2 grids (10 ft) horizontal + 10 ft vertical out of 30 ft.
        self.assertEqual(self.state['movement'], 10)

    def test_action_classes_are_engine_side(self):
        """Keep the mutation engine-side: the webapp only builds + commits."""
        self.assertTrue(hasattr(FlyAltitudeAction, 'apply'))
        self.assertTrue(hasattr(MoveAction, 'apply'))


if __name__ == '__main__':
    unittest.main()
