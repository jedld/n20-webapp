"""POST /action round-trips for Wall of Force and its counters.

Wall of Force asks for the shape (select_choice), then a size in feet
(select_slider), then the anchor square (select_square); the cast commits a
zone whose squares are centered on the clicked point. Disintegrate accepts a
coordinate click on the invisible wall (``allow_effects`` machinery, like
Dispel Magic) and destroys it.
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
from natural20.actions.spell_action import SpellAction  # noqa: E402
from natural20.battle import Battle  # noqa: E402
from natural20.event_manager import EventManager  # noqa: E402
from natural20.map import Map  # noqa: E402
from natural20.player_character import PlayerCharacter  # noqa: E402
from natural20.session import Session  # noqa: E402


class TestWallOfForceRoute(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.session = Session(root_path='tests/fixtures', event_manager=EventManager())

    def setUp(self):
        self.battle_map = Map(self.session, 'battle_sim')
        self.battle = Battle(self.session, self.battle_map)
        self.wizard = PlayerCharacter(self.session, {
            'name': 'Crysania', 'entity_uid': 'crysania', 'race': 'human',
            'classes': {'wizard': 11}, 'level': 11,
            'max_hp': 60, 'hp': 60, 'hit_die': 'inherit',
            'ability': {'str': 8, 'dex': 14, 'con': 12, 'int': 18, 'wis': 12, 'cha': 10},
            'saving_throw_proficiencies': ['int', 'wis'],
            'prepared_spells': ['wall_of_force', 'disintegrate'],
            'spellbook': ['wall_of_force', 'disintegrate'],
            'equipped': ['dagger'], 'inventory': [{'type': 'dagger', 'qty': 1}],
            'token': ['W'], 'group': 'a',
        })
        self.session.register_entity(self.wizard)
        self.battle_map.add(self.wizard, 1, 1)
        self.battle.add(self.wizard, 'a', add_to_initiative=True)
        self.battle.start()
        self.wizard.reset_turn(self.battle)
        self.wizard.spell_slots.setdefault('wizard', {})[5] = 1
        self.wizard.spell_slots['wizard'][6] = 1
        self.wizard.properties.setdefault('casted_level_spells', {})

        self.current_game = Mock()
        self.current_game.get_current_battle.return_value = self.battle
        self.current_game.get_entity_by_uid = lambda uid: (
            self.wizard if uid == self.wizard.entity_uid else None)
        self.current_game.get_map_for_entity.return_value = self.battle_map
        self.current_game.game_session = self.session
        self.current_game.canonical_map_entity.side_effect = lambda entity: entity
        self.committed = []

        def commit(_username, action, _pov):
            self.committed.append(action)
            return {'status': 'ok'}

        self.current_game.commit_and_update.side_effect = commit

    def _post(self, opts, target=None):
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by',
                   return_value=[self.wizard.entity_uid]):
            payload = {'id': self.wizard.entity_uid, 'action': 'SpellAction', 'opts': opts}
            if target is not None:
                payload['target'] = target
            response = client.post('/action', json=payload)
        return response.get_json()

    def test_route_asks_for_shape_then_size_then_anchor(self):
        payload = self._post({'spell': 'wall_of_force', 'at_level': 5,
                              'action_type': 'cast'})
        self.assertEqual(payload.get('type'), 'select_choice', payload)
        self.assertEqual(self.committed, [])

        payload = self._post({'spell': 'wall_of_force', 'at_level': 5,
                              'action_type': 'cast', 'choice': 'wall'})
        self.assertEqual(payload.get('type'), 'select_slider', payload)
        slider = (payload.get('param') or [{}])[0]
        self.assertEqual(slider.get('type'), 'select_slider')
        self.assertEqual(slider.get('field'), 'size')
        self.assertEqual(slider.get('max'), 100)
        self.assertEqual(self.committed, [])

        payload = self._post({'spell': 'wall_of_force', 'at_level': 5,
                              'action_type': 'cast', 'choice': 'wall', 'size': 25})
        self.assertEqual(payload.get('type'), 'select_square', payload)
        self.assertEqual(self.committed, [])

        payload = self._post({'spell': 'wall_of_force', 'at_level': 5,
                              'action_type': 'cast', 'choice': 'wall', 'size': 25},
                             target={'x': 3, 'y': 3})
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(len(self.committed), 1)
        action = self.committed[0]
        self.assertIsInstance(action, SpellAction)
        # The route defers resolve() to the real commit (mocked here), so
        # resolve once more to inspect the emitted zone item.
        action.resolve(self.session, self.battle_map, {'battle': self.battle})
        result = next(item for item in action.result
                      if isinstance(item, dict) and item.get('type') == 'wall_of_force')
        self.assertEqual(result['size_ft'], 25.0)
        # Centered on the clicked square: 25 ft -> 5 squares.
        squares = {tuple(s) for s in result['squares']}
        self.assertEqual(squares, {(x, 3) for x in range(1, 6)})

    def test_route_accepts_cube_shape(self):
        payload = self._post({'spell': 'wall_of_force', 'at_level': 5,
                              'action_type': 'cast', 'choice': 'cube', 'size': 20},
                             target={'x': 3, 'y': 3})
        self.assertEqual(payload.get('status'), 'ok', payload)
        action = self.committed[0]
        action.resolve(self.session, self.battle_map, {'battle': self.battle})
        result = next(item for item in action.result
                      if isinstance(item, dict) and item.get('type') == 'wall_of_force')
        self.assertEqual(result['shape'], 'cube')
        squares = {tuple(s) for s in result['squares']}
        self.assertEqual(len(squares), 12)   # 4x4 hollow ring
        self.assertNotIn((3, 3), squares)    # interior open

    def test_target_preview_centers_shape(self):
        import json as _json
        client = app.test_client()
        with client.session_transaction() as sess:
            sess['username'] = 'dm'
        with patch('webapp.blueprints.battle.get_current_game', return_value=self.current_game), \
             patch('webapp.blueprints.battle.get_game_session', return_value=self.session), \
             patch('webapp.blueprints.battle.entities_controlled_by',
                   return_value=[self.wizard.entity_uid]):
            payload = _json.dumps({
                'id': self.wizard.entity_uid,
                'x': 3, 'y': 3,
                'action_info': 'SpellAction',
                'opts': {'spell': 'wall_of_force', 'at_level': 5,
                         'action_type': 'cast', 'choice': 'sphere'},
            })
            response = client.get('/target', query_string={'payload': payload})
        data = response.get_json()
        self.assertTrue(data.get('valid_target'), data)
        squares = {tuple(s) for s in data.get('target_squares') or []}
        # The generic centered preview shows the 4x4 bounding box of the
        # 10-ft-radius dome (20 ft across) around the clicked square.
        self.assertEqual(squares, {(x, y) for x in range(1, 5) for y in range(1, 5)})

    def _raise_wall_at(self, squares):
        """Place a live Wall of Force zone + tiles (commit is mocked, so the
        route never applies the cast itself)."""
        from natural20.spell.objects.wall_of_force import (
            WallOfForceTile, WallOfForceZone,
        )
        zone = WallOfForceZone(self.wizard, self.battle, self.battle_map,
                               squares, None, shape='wall', center=(3, 3))
        self.battle.register_zone(zone)
        for pos in squares:
            tile = WallOfForceTile(self.session, self.battle_map, self.wizard, zone)
            self.battle_map.place_object(tile, pos[0], pos[1])
            zone._tile_objects.append(tile)
        return zone

    def test_disintegrate_can_click_the_invisible_wall(self):
        zone = self._raise_wall_at([(x, 3) for x in range(0, 6)])

        # A coordinate click on a wall square is accepted (allow_effects):
        # the route resolves it to the covering zone.
        payload = self._post({'spell': 'disintegrate', 'at_level': 6,
                              'action_type': 'cast'},
                             target={'x': 3, 'y': 3})
        self.assertEqual(payload.get('status'), 'ok', payload)
        self.assertEqual(len(self.committed), 1)
        action = self.committed[0]
        self.assertTrue(getattr(action, 'effect_id', None),
                        'the route should carry the picked effect_id')
        action.resolve(self.session, self.battle_map, {'battle': self.battle})
        result = next(item for item in action.result
                      if isinstance(item, dict) and item.get('type') == 'disintegrate_wall')
        self.assertTrue(result['destroyed'])
        self.assertIs(result['zone'], zone)


if __name__ == '__main__':
    unittest.main()
